"""后台常驻采集：页面开不开都按间隔拉一次并落库。

全量（DCIM + Qwen 日志/折线 + 检索与解析）跟 defaults.refresh_seconds；
Qwen KPI 另按 kpi_refresh_seconds 只查 Prometheus 当前值；
检索与解析另按该服务 refresh_seconds 采集。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from service.monitor.collectors import collect_service
from service.monitor.settings import MonitorConfigError, service_refresh_seconds
from service.monitor.snapshot import get_config
from service.monitor import store

logger = logging.getLogger(__name__)
_BEIJING = timezone(timedelta(hours=8))
_TASK: asyncio.Task | None = None
_LOCK = None


def collect_and_store_sync(
  service_id: str | None = None, *, kpi_only: bool = False,
) -> list[dict[str, Any]]:
  """同步采集一轮。给 CLI 用；后台循环走 to_thread。"""
  cfg = get_config()
  services = cfg.enabled_services()
  if service_id:
    services = [s for s in services if s.id == service_id]
    if not services:
      raise KeyError(service_id)
  if kpi_only:
    services = [s for s in services if s.collector == 'qwen']
  out = []
  for svc in services:
    payload = collect_service(cfg, svc, kpi_only=kpi_only)
    payload['collected_at'] = datetime.now(_BEIJING).strftime('%Y-%m-%d %H:%M:%S')
    payload['refresh_seconds'] = service_refresh_seconds(cfg, svc)
    payload['window_seconds'] = payload.get('window_seconds') or cfg.defaults.window_seconds
    payload['configured_mode'] = cfg.collect_mode
    payload['error_list_hours'] = cfg.defaults.error_list_hours
    payload['error_retain_days'] = cfg.defaults.error_retain_days
    out.append(payload)
  return out


async def persist_round(payloads: list[dict[str, Any]]) -> None:
  cfg = get_config()
  retain = cfg.defaults.error_retain_days
  text_max = cfg.defaults.error_text_max_chars
  for payload in payloads:
    sid = ((payload.get('service') or {}).get('id')) or ''
    if not sid:
      continue
    if payload.get('error'):
      if payload.get('kpi_only'):
        await store.merge_kpi_snapshot(sid, payload)
      else:
        await store.merge_failed_snapshot(sid, payload)
      await store.save_collect_error(
        sid, str(payload['error']), retain_days=retain, text_max=text_max,
      )
      continue
    if payload.get('kpi_only'):
      await store.merge_kpi_snapshot(sid, payload)
      continue
    await store.save_snapshot(sid, payload)
    items = []
    for block in payload.get('lists') or []:
      if block.get('key') == 'errors':
        items = list(block.get('items') or [])
        break
    await store.save_errors(sid, items, retain_days=retain)
  await store.purge_expired()


async def run_once(service_id: str | None = None, *, kpi_only: bool = False) -> list[dict[str, Any]]:
  payloads = await asyncio.to_thread(collect_and_store_sync, service_id, kpi_only=kpi_only)
  await persist_round(payloads)
  return payloads


async def _loop() -> None:
  from service.channels.leader import LeaderLock

  global _LOCK
  lock = LeaderLock('monitor:collect', ttl=90)
  _LOCK = lock
  last_full = 0.0
  last_kpi = 0.0
  last_rag = 0.0
  while True:
    delay = 1.0
    try:
      cfg = get_config()
    except MonitorConfigError as e:
      logger.warning('系统监控配置不可用: %s', e)
      await asyncio.sleep(delay)
      continue
    except Exception as e:  # noqa: BLE001
      logger.warning('系统监控读取配置失败: %s', e)
      await asyncio.sleep(delay)
      continue

    leader = False
    try:
      leader = lock.is_leader() or lock.try_acquire()
      if leader:
        lock.renew()
    except Exception as e:  # noqa: BLE001 —— Redis 不可用时本机单进程仍采集
      logger.warning('系统监控选主失败，本进程继续采集: %s', e)
      leader = True

    if leader:
      now = asyncio.get_running_loop().time()
      full_every = cfg.defaults.refresh_seconds
      kpi_every = full_every
      rag_every = full_every
      rag_id = ''
      for svc in cfg.enabled_services():
        if svc.collector == 'qwen':
          kpi_every = service_refresh_seconds(cfg, svc)
        elif svc.collector == 'rag_deps':
          rag_every = service_refresh_seconds(cfg, svc)
          rag_id = svc.id
      try:
        if now - last_full >= full_every:
          payloads = await run_once()
          done = asyncio.get_running_loop().time()
          last_full = done
          last_kpi = done
          last_rag = done
          bad = [p for p in payloads if p.get('status') == 'error']
          if bad:
            logger.warning('系统监控本轮有 %d 个服务采集失败', len(bad))
        else:
          if rag_id and now - last_rag >= rag_every:
            payloads = await run_once(rag_id)
            last_rag = asyncio.get_running_loop().time()
            bad = [p for p in payloads if p.get('status') == 'error']
            if bad:
              logger.warning('系统监控检索与解析采集失败')
          if now - last_kpi >= kpi_every:
            payloads = await run_once(kpi_only=True)
            last_kpi = asyncio.get_running_loop().time()
            bad = [p for p in payloads if p.get('status') == 'error']
            if bad:
              logger.warning('系统监控 KPI 采集失败')
      except Exception as e:  # noqa: BLE001
        logger.warning('系统监控采集一轮失败: %s', e)
    await asyncio.sleep(delay)


async def start_background() -> None:
  global _TASK
  if _TASK is not None and not _TASK.done():
    return
  try:
    get_config()
  except Exception as e:  # noqa: BLE001
    logger.warning('系统监控未启动（配置不可用）: %s', e)
    return
  try:
    deleted = await store.purge_ssh_collect_errors()
    if deleted:
      logger.info('系统监控已删除 %d 条 SSH 采集失败记录', deleted)
  except Exception as e:  # noqa: BLE001
    logger.warning('系统监控清理 SSH 采集失败记录失败: %s', e)
  _TASK = asyncio.create_task(_loop())
  logger.info('系统监控后台采集已启动')


async def stop_background() -> None:
  global _TASK
  if _TASK is None:
    return
  _TASK.cancel()
  try:
    await _TASK
  except asyncio.CancelledError:
    pass
  except Exception:
    pass
  _TASK = None
  if _LOCK is not None:
    try:
      _LOCK.release()
    except Exception:
      pass
