"""隐患识别机器人 WebSocket 长连接（第二个飞书应用）+ API client 单例 + 多 worker 选主。

与 `service/feishu/client.py`（主机器人）同构，差异：
- 用 `settings.LARK_RISK_*`（另一个飞书组织下的新应用）；
- 选主键 `lark:risk:leader`（与主机器人 `lark:leader` 独立）；
- 进程内 WS 哨兵名 `'risk'`：与主机器人 `'agent'` 共用同一份 `lark_ws_guard`，
  保证「一进程一 WS」——两把锁若同落一个 worker，本 bot 让位并把锁交给别的 worker。

lark-oapi 的模块级 loop 约束、SSL certifi、SDK 版本间 `_ws_connect_kwargs` 签名差异
等处理与主机器人完全一致（见那里的注释）。
"""

import asyncio
import logging
import ssl
import threading
import time
from typing import Optional

import certifi

from config.settings import settings
from service.channels import lark_ws_guard
from service.channels.leader import LeaderLock

logger = logging.getLogger(__name__)

_BOT = 'risk'

_main_loop: Optional[asyncio.AbstractEventLoop] = None
_thread: Optional[threading.Thread] = None
_api_client = None
_running = False
_leader_task: Optional[asyncio.Task] = None
_leader_lock: Optional[LeaderLock] = None

_ws_loop: Optional[asyncio.AbstractEventLoop] = None
_ws_client = None
_ws_stop = threading.Event()

_last_event_at: float = 0.0


def get_api_client():
  return _api_client


def submit_async(coro):
  """把协程提交到主 loop 执行（WS 线程内调用），返回 concurrent.futures.Future。"""
  if _main_loop is None:
    logger.warning('[FeishuRisk] 主 loop 未就绪，丢弃事件处理')
    return None
  return asyncio.run_coroutine_threadsafe(coro, _main_loop)


def note_event() -> None:
  """收到任意 WS 事件时打点（进程内时间戳，绝不抛）。"""
  global _last_event_at
  _last_event_at = time.time()


def _ensure_ws(channel) -> bool:
  """确保 WS 线程在跑。返回 False 表示本进程 WS 槽位已被主机器人占用（无法建 WS）。"""
  global _thread
  if _thread is not None and _thread.is_alive():
    return True
  if not lark_ws_guard.claim(_BOT):
    return False
  _ws_stop.clear()
  _thread = threading.Thread(
    target=_run_ws, args=(channel.build_event_handler,), daemon=True, name='feishu-risk-ws',
  )
  _thread.start()
  return True


def _stop_ws() -> None:
  """主动断开 WS 并结束线程（失锁时必做，否则新旧连接并存）。"""
  global _thread, _ws_client, _ws_loop
  _ws_stop.set()
  loop = _ws_loop
  if loop is not None:
    async def _shutdown():
      try:
        if _ws_client is not None:
          _ws_client._auto_reconnect = False
          await _ws_client._disconnect()
      except Exception:
        pass
      finally:
        loop.stop()

    try:
      asyncio.run_coroutine_threadsafe(_shutdown(), loop)
    except Exception as e:
      logger.debug('[FeishuRisk] 提交断连任务失败: %s', e)

  thread = _thread
  if thread is not None:
    thread.join(timeout=8)
    if thread.is_alive():
      logger.warning('[FeishuRisk] WS 线程未在 8s 内退出（daemon，随进程结束）')
      return
  _thread = None
  _ws_client = None
  _ws_loop = None
  lark_ws_guard.release(_BOT)


async def start() -> None:
  global _main_loop, _api_client, _running, _leader_task, _leader_lock
  if _running:
    return
  if not settings.LARK_RISK_APP_ID or not settings.LARK_RISK_APP_SECRET:
    logger.warning('[FeishuRisk] 缺少 LARK_RISK_APP_ID/LARK_RISK_APP_SECRET，跳过启动')
    return
  try:
    import lark_oapi as lark
  except ImportError:
    logger.error('[FeishuRisk] 未安装 lark-oapi，请 pip install lark-oapi')
    return

  _api_client = (
    lark.Client.builder()
    .app_id(settings.LARK_RISK_APP_ID)
    .app_secret(settings.LARK_RISK_APP_SECRET)
    .build()
  )
  _main_loop = asyncio.get_running_loop()
  _running = True
  _leader_lock = LeaderLock('lark:risk:leader', settings.LARK_RISK_LEADER_TTL)

  _leader_task = asyncio.create_task(_leader_loop())
  logger.info('[FeishuRisk] 隐患识别机器人选主循环已启动')


async def _leader_loop() -> None:
  from service.feishu_risk import channel

  interval = settings.LARK_RISK_LEADER_TTL / 2
  while True:
    try:
      # 本进程已在跑主机器人：不参与隐患识别的选主，并让出可能持有的 leader 锁。
      if lark_ws_guard.held_by_other(_BOT):
        if await asyncio.to_thread(_leader_lock.is_leader):
          logger.warning('[FeishuRisk] 本进程 WS 槽位被主机器人占用，让出 leader 锁')
          await asyncio.to_thread(_leader_lock.release)
        if _thread is not None and _thread.is_alive():
          await asyncio.to_thread(_stop_ws)
        await asyncio.sleep(interval)
        continue

      is_leader = await asyncio.to_thread(_leader_lock.is_leader)
      if is_leader:
        await asyncio.to_thread(_leader_lock.renew)
        if not _ensure_ws(channel):
          await asyncio.to_thread(_leader_lock.release)
      else:
        if _thread is not None and _thread.is_alive():
          logger.warning('[FeishuRisk] 失去 leader，主动断开 WS 避免双连接')
          await asyncio.to_thread(_stop_ws)
        acquired = await asyncio.to_thread(_leader_lock.try_acquire)
        if acquired:
          logger.info('[FeishuRisk] 本 worker 成为隐患识别机器人 leader，建立 WS 连接')
          if not _ensure_ws(channel):
            await asyncio.to_thread(_leader_lock.release)
    except asyncio.CancelledError:
      raise
    except Exception as e:
      logger.warning('[FeishuRisk] leader 循环异常: %s', e)
    await asyncio.sleep(interval)


def _run_ws(event_handler_factory) -> None:
  global _ws_client, _ws_loop
  loop = asyncio.new_event_loop()
  asyncio.set_event_loop(loop)
  _ws_loop = loop
  try:
    import lark_oapi as lark
    import lark_oapi.ws.client as _ws_client_mod

    _ws_client_mod.loop = loop

    _ssl_context = ssl.create_default_context(cafile=certifi.where())
    _orig_ws_connect_kwargs = _ws_client_mod._ws_connect_kwargs

    def _ws_connect_kwargs(*args, **kwargs):
      merged = _orig_ws_connect_kwargs(*args, **kwargs)
      merged['ssl'] = _ssl_context
      return merged

    _ws_client_mod._ws_connect_kwargs = _ws_connect_kwargs

    event_handler = event_handler_factory(lark)
    ws_client = lark.ws.Client(
      app_id=settings.LARK_RISK_APP_ID,
      app_secret=settings.LARK_RISK_APP_SECRET,
      event_handler=event_handler,
      log_level=lark.LogLevel.INFO,
    )
    _ws_client = ws_client
    ws_client.start()
  except Exception:
    if not _ws_stop.is_set():
      logger.exception('[FeishuRisk] WebSocket 异常退出')
  finally:
    _ws_client = None
    _ws_loop = None
    lark_ws_guard.release(_BOT)
    try:
      loop.close()
    except Exception:
      pass


async def shutdown() -> None:
  global _running, _leader_task, _main_loop, _api_client, _leader_lock
  _running = False
  if _leader_task is not None:
    _leader_task.cancel()
    try:
      await _leader_task
    except asyncio.CancelledError:
      pass
    _leader_task = None
  if _thread is not None or _ws_loop is not None:
    await asyncio.to_thread(_stop_ws)
  if _leader_lock is not None:
    try:
      await asyncio.to_thread(_leader_lock.release)
    except Exception:
      pass
    _leader_lock = None
  _main_loop = None
  _api_client = None
  logger.info('[FeishuRisk] 隐患识别机器人已停止')
