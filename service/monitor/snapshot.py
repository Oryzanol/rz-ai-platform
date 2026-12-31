"""采集结果读取。页面只读库里的快照和近 30 天按日错误日志，不在请求路径上 SSH。"""
from __future__ import annotations

import threading
import time
from typing import Any

from service.monitor.settings import (
  MonitorConfig, MonitorConfigError, ServiceConfig, load_config, service_refresh_seconds,
)
from service.monitor import store

_lock = threading.Lock()
_cfg_cache: tuple[float, MonitorConfig] | None = None
_CFG_TTL = 5.0


def get_config() -> MonitorConfig:
  global _cfg_cache
  now = time.time()
  with _lock:
    if _cfg_cache and now - _cfg_cache[0] < _CFG_TTL:
      return _cfg_cache[1]
  cfg = load_config()
  with _lock:
    _cfg_cache = (now, cfg)
  return cfg


async def list_services() -> dict[str, Any]:
  cfg = get_config()
  items = []
  for svc in cfg.enabled_services():
    snap = await store.load_snapshot(svc.id)
    items.append({
      'id': svc.id,
      'name': svc.name,
      'collector': svc.collector,
      'status': (snap or {}).get('status') or 'unknown',
      'collect_mode': (snap or {}).get('collect_mode'),
      'refresh_seconds': service_refresh_seconds(cfg, svc),
    })
  qwen = next((s for s in cfg.enabled_services() if s.collector == 'qwen'), None)
  return {
    'collect_mode': cfg.collect_mode,
    'refresh_seconds': cfg.defaults.refresh_seconds,
    'kpi_refresh_seconds': service_refresh_seconds(cfg, qwen) if qwen else cfg.defaults.refresh_seconds,
    'window_seconds': cfg.defaults.window_seconds,
    'error_list_hours': cfg.defaults.error_list_hours,
    'error_retain_days': cfg.defaults.error_retain_days,
    'services': items,
  }


async def get_metrics(service_id: str) -> dict[str, Any]:
  cfg = get_config()
  svc = cfg.service_by_id(service_id)
  if svc is None or not svc.enabled:
    raise KeyError(service_id)
  snap = await store.load_snapshot(service_id)
  retain_days = cfg.defaults.error_retain_days
  error_days = await store.list_error_days(service_id, retain_days=retain_days)
  today_count = next((int(d['count']) for d in error_days if d.get('today')), 0)
  retain_count = sum(int(d.get('count') or 0) for d in error_days)
  today_errors = await store.list_errors_by_day(service_id, store.beijing_today())
  error_days_by_channel = await _error_days_by_channel(svc, retain_days)
  if snap is None:
    return {
      'status': 'unknown',
      'collect_mode': cfg.collect_mode,
      'configured_mode': cfg.collect_mode,
      'collected_at': '',
      'refresh_seconds': service_refresh_seconds(cfg, svc),
      'window_seconds': cfg.defaults.window_seconds,
      'error_list_hours': cfg.defaults.error_list_hours,
      'error_retain_days': retain_days,
      'error': None,
      'service': {'id': svc.id, 'name': svc.name, 'collector': svc.collector},
      'cards': [],
      'tables': [],
      'lists': [{'key': 'errors', 'title': '日志统计', 'items': today_errors}],
      'charts': [],
      'error_days': error_days,
      'error_days_by_channel': error_days_by_channel,
      'summary': {'error_count': today_count, 'error_retain_count': retain_count},
      'log_lines': 0,
    }

  payload = dict(snap)
  if store.is_ssh_collect_error(str(payload.get('error') or '')):
    payload['error'] = None
  lists = [block for block in (payload.get('lists') or []) if block.get('key') != 'errors']
  lists.append({'key': 'errors', 'title': '日志统计', 'items': today_errors})
  payload['lists'] = lists
  payload['error_days'] = error_days
  payload['error_days_by_channel'] = error_days_by_channel
  payload['charts'] = payload.get('charts') or []
  summary = dict(payload.get('summary') or {})
  summary['error_count'] = today_count
  summary['error_retain_count'] = retain_count
  payload['summary'] = summary
  payload['refresh_seconds'] = service_refresh_seconds(cfg, svc)
  payload['window_seconds'] = payload.get('window_seconds') or cfg.defaults.window_seconds
  payload['configured_mode'] = cfg.collect_mode
  payload['error_list_hours'] = cfg.defaults.error_list_hours
  payload['error_retain_days'] = retain_days
  if today_count and payload.get('status') == 'ok':
    payload['status'] = 'warn'
  return payload


async def get_day_errors(
  service_id: str, day: str, channel: str | None = None,
) -> dict[str, Any]:
  cfg = get_config()
  svc = cfg.service_by_id(service_id)
  if svc is None or not svc.enabled:
    raise KeyError(service_id)
  try:
    store.parse_day(day)
  except ValueError as e:
    raise ValueError(str(e)) from e
  allowed_channels = _channels_for(svc)
  if channel and channel not in allowed_channels:
    raise ValueError(
      'channel 只能是 ' + ' / '.join(allowed_channels) if allowed_channels
      else '该服务不支持 channel'
    )
  days = await store.list_error_days(
    service_id, retain_days=cfg.defaults.error_retain_days, channel=channel,
  )
  allowed = {item['date'] for item in days}
  if day not in allowed:
    raise ValueError(f'日期不在近 {cfg.defaults.error_retain_days} 天范围内: {day}')
  items = await store.list_errors_by_day(service_id, day, channel=channel)
  return {
    'service_id': service_id,
    'date': day,
    'channel': channel or '',
    'today': day == store.beijing_today(),
    'count': len(items),
    'items': items,
  }


def _channels_for(svc: ServiceConfig) -> tuple[str, ...]:
  if svc.collector == 'qwen':
    return ('platform', 'gateway')
  if svc.collector == 'rag_deps':
    return ('embedding', 'reranker', 'mineru')
  return ()


async def _error_days_by_channel(svc: ServiceConfig, retain_days: int) -> dict[str, Any] | None:
  channels = _channels_for(svc)
  if not channels:
    return None
  return {
    channel: await store.list_error_days(
      svc.id, retain_days=retain_days, channel=channel,
    )
    for channel in channels
  }


async def health_payload() -> dict[str, Any]:
  try:
    cfg = get_config()
  except MonitorConfigError as e:
    return {'ok': False, 'error': str(e)}
  except Exception as e:  # noqa: BLE001
    return {'ok': False, 'error': f'{type(e).__name__}: {e}'}
  services = []
  ok = True
  for svc in cfg.enabled_services():
    snap = await store.load_snapshot(svc.id)
    status = (snap or {}).get('status') or 'unknown'
    if status in ('warn', 'error'):
      ok = False
    services.append({
      'id': svc.id,
      'status': status,
      'collect_mode': (snap or {}).get('collect_mode'),
      'error': (snap or {}).get('error'),
      'collected_at': (snap or {}).get('collected_at'),
    })
  return {
    'ok': ok,
    'collect_mode': cfg.collect_mode,
    'config': cfg.source_path,
    'services': services,
  }
