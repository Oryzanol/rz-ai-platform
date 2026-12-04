"""飞书 WebSocket 长连接（无公网 IP）+ API client 单例 + 多 worker 选主。

lark-oapi 在导入时捕获模块级 event loop，uvicorn 用 uvloop 时该 loop 已在运行，
导致 ws.Client.start() 里 loop.run_until_complete() 抛 RuntimeError。处理方式与
DeerFlow 一致：在独立线程里新建普通 asyncio loop 并替换 SDK 模块级 loop 引用。

所有异步业务（DB 查询、Agent 流式）统一提交回主 loop（uvicorn loop）执行，
与 MongoDB/AgentService 的既有生命周期一致。

多 worker：`WORKERS>1` 时每个 worker 的 lifespan 都会调 start()，若各自起 WS
连接会触发飞书连接数限制、消息重复投递。这里用 Redis 锁（`set nx ex`）选主，
只有抢到锁的 worker 建 WS 线程，其余 worker 周期重试以便 leader 崩溃后接管。
抢锁/续期用「get 对比 + set nx / expire」两步，续期窗口极小，机器人场景可接受；
若坚持单进程最简，也可 `WORKERS=1` 部署（此时选主退化为恒为 leader）。
"""

import asyncio
import inspect
import logging
import re
import ssl
import threading
import time
from typing import Optional

import certifi

from config.redis_conn import redis_manager
from config.settings import settings
from service.channels import lark_ws_guard
from service.channels.leader import LeaderLock

logger = logging.getLogger(__name__)

# 本进程 WS 槽位持有者名（与「隐患识别机器人」共用一份进程内哨兵）
_BOT = 'agent'

_main_loop: Optional[asyncio.AbstractEventLoop] = None
_thread: Optional[threading.Thread] = None
_api_client = None
_running = False
_leader_task: Optional[asyncio.Task] = None
_leader_lock: Optional[LeaderLock] = None

# WS 线程自建的 loop / 客户端：失去 leader 时要能主动断开（SDK 无公开 stop）
_ws_loop: Optional[asyncio.AbstractEventLoop] = None
_ws_client = None
_ws_stop = threading.Event()

_LAST_EVENT_KEY = 'lark:last_event_at'
_last_event_at: float = 0.0


def get_api_client():
  return _api_client


def submit_async(coro):
  """把协程提交到主 loop 执行（WS 线程内调用），返回 concurrent.futures.Future。"""
  if _main_loop is None:
    logger.warning('[Feishu] 主 loop 未就绪，丢弃事件处理')
    return None
  return asyncio.run_coroutine_threadsafe(coro, _main_loop)


def note_event() -> None:
  """收到任意 WS 事件时打点（进程内 + Redis 集群级，7 天 TTL）。绝不抛。"""
  global _last_event_at
  _last_event_at = time.time()
  try:
    redis_manager.client.set(
      redis_manager.key(_LAST_EVENT_KEY), int(_last_event_at), ex=7 * 86400,
    )
  except Exception:
    pass


def health_snapshot() -> dict:
  """飞书通道状态（`/health` 用）。

  `leader_present` 取 Redis 键是否存在：集群级口径，不随 `/health` 落到哪个 worker
  而抖动；为 False 才是真故障（没有任何 worker 在收飞书事件）。
  `ws_thread_alive` 是进程级存活（SDK 断线重连期间线程仍在，属正常）。
  """
  leader_present = False
  leader_here = False
  last = _last_event_at
  try:
    leader_present = bool(redis_manager.client.exists(redis_manager.key('lark:leader')))
    raw = redis_manager.client.get(redis_manager.key(_LAST_EVENT_KEY))
    if raw:
      last = max(last, float(raw))
  except Exception:
    pass
  if _leader_lock is not None:
    try:
      leader_here = _leader_lock.is_leader()
    except Exception:
      pass
  return {
    'leader_present': leader_present,
    'leader_here': leader_here,
    'ws_thread_alive': bool(_thread is not None and _thread.is_alive()),
    'last_event_at': (
      time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(last)) if last else None
    ),
    'last_event_age_s': int(time.time() - last) if last else None,
  }


def _ensure_ws(channel) -> bool:
  """确保 WS 线程在跑（成为 leader 时启动，线程异常退出后顺带自愈重连）。

  返回 False 表示**本进程 WS 槽位已被另一个飞书机器人占用**（无法建 WS）——
  调用方应让出本机器人的 leader 锁，交给别的 worker。
  """
  global _thread
  if _thread is not None and _thread.is_alive():
    return True
  if not lark_ws_guard.claim(_BOT):
    return False
  _ws_stop.clear()
  _thread = threading.Thread(
    target=_run_ws, args=(channel.build_event_handler,), daemon=True, name='feishu-ws',
  )
  _thread.start()
  return True


def _stop_ws() -> None:
  """主动断开 WS 并结束线程（**失锁时必须做**，否则新旧两条连接并存）。

  SDK 没有公开的 stop：`start()` 阻塞在 `_select()` 的 `while True: sleep(3600)`，
  只能先置 `_auto_reconnect=False` 优雅断开，再停它自建的 loop。调用方用
  `asyncio.to_thread` 包一层，别阻塞主 loop。
  """
  global _thread, _ws_client, _ws_loop
  _ws_stop.set()
  loop = _ws_loop
  if loop is not None:
    async def _shutdown():
      try:
        if _ws_client is not None:
          _ws_client._auto_reconnect = False     # 防止断开后 SDK 自己重连
          await _ws_client._disconnect()
      except Exception:
        pass
      finally:
        loop.stop()

    try:
      asyncio.run_coroutine_threadsafe(_shutdown(), loop)
    except Exception as e:
      logger.debug('[Feishu] 提交断连任务失败: %s', e)

  thread = _thread
  if thread is not None:
    thread.join(timeout=8)
    if thread.is_alive():
      # 保留引用：_ensure_ws 会因线程仍活着而不再起第二条连接（宁可等重启，
      # 也不要出现双连接）
      logger.warning('[Feishu] WS 线程未在 8s 内退出（daemon，随进程结束）')
      return
  _thread = None
  _ws_client = None
  _ws_loop = None
  lark_ws_guard.release(_BOT)


async def start() -> None:
  global _main_loop, _api_client, _running, _leader_task, _leader_lock
  if _running:
    return
  if not settings.LARK_APP_ID or not settings.LARK_APP_SECRET:
    logger.warning('[Feishu] 缺少 LARK_APP_ID/LARK_APP_SECRET，跳过启动')
    return
  try:
    import lark_oapi as lark
  except ImportError:
    logger.error('[Feishu] 未安装 lark-oapi，请 pip install lark-oapi')
    return

  _api_client = (
    lark.Client.builder()
    .app_id(settings.LARK_APP_ID)
    .app_secret(settings.LARK_APP_SECRET)
    .build()
  )
  _main_loop = asyncio.get_running_loop()
  _running = True
  _leader_lock = LeaderLock('lark:leader', settings.LARK_LEADER_TTL)

  _leader_task = asyncio.create_task(_leader_loop())
  logger.info('[Feishu] 飞书机器人选主循环已启动')


async def _leader_loop() -> None:
  from service.feishu import channel

  interval = settings.LARK_LEADER_TTL / 2
  while True:
    try:
      # 本进程已在跑另一个飞书机器人（隐患识别）：不参与本机器人的选主，并让出
      # 可能持有的 leader 锁，交给其它 worker —— 始终保持「一进程一 WS」。
      if lark_ws_guard.held_by_other(_BOT):
        if await asyncio.to_thread(_leader_lock.is_leader):
          logger.warning('[Feishu] 本进程 WS 槽位被另一飞书机器人占用，让出 leader 锁')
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
        # 锁被抢走/过期（进程假死 >TTL）时必须断开：否则两条 WS 同时在线，
        # 飞书把事件随机分派给其中一条，对话可能落到"已经不是 leader"的 worker
        if _thread is not None and _thread.is_alive():
          logger.warning('[Feishu] 失去 leader，主动断开 WS 避免双连接')
          await asyncio.to_thread(_stop_ws)
        acquired = await asyncio.to_thread(_leader_lock.try_acquire)
        if acquired:
          logger.info('[Feishu] 本 worker 成为飞书 leader，建立 WS 连接')
          if not _ensure_ws(channel):
            await asyncio.to_thread(_leader_lock.release)
    except asyncio.CancelledError:
      raise
    except Exception as e:
      logger.warning('[Feishu] leader 循环异常: %s', e)
    await asyncio.sleep(interval)


def _patch_ws_card_frames(ws_mod) -> None:
  """修补 lark-oapi WS 客户端：让 `MessageType.CARD` 帧走事件分发并回写响应。

  1.7.3 的 `Client._handle_data_frame` 对 CARD 帧直接 `return`（丢弃），
  卡片按钮回调（card.action.trigger）永远到不了 `channel._on_card_action`，
  飞书侧表现为「点了没反应」。这里按源码特征判定后，替换成等价实现，
  只把分支改成「EVENT 和 CARD 都走 `_do_without_validation`」。
  新版 SDK 已自行处理 CARD 时（源码里没有丢弃分支）跳过。
  """
  client_cls = getattr(ws_mod, 'Client', None)
  method = getattr(client_cls, '_handle_data_frame', None)
  if client_cls is None or method is None or getattr(client_cls, '_rz_card_patched', False):
    return
  try:
    params = list(inspect.signature(method).parameters)
  except (TypeError, ValueError):
    params = []
  if params != ['self', 'frame']:
    logger.warning('[Feishu] 不认识的 lark-oapi _handle_data_frame 签名(%s)，跳过卡片回调修补', params)
    return
  try:
    src = inspect.getsource(method)
  except (OSError, TypeError):
    src = ''
  if src and not re.search(r'MessageType\.CARD[^\n]*\n\s*return\b', src):
    return                          # 新版已处理 CARD 帧

  async def _handle_data_frame(self, frame):
    hs = frame.headers
    msg_id = ws_mod._get_by_key(hs, ws_mod.HEADER_MESSAGE_ID)
    sum_ = ws_mod._get_by_key(hs, ws_mod.HEADER_SUM)
    seq = ws_mod._get_by_key(hs, ws_mod.HEADER_SEQ)
    type_ = ws_mod._get_by_key(hs, ws_mod.HEADER_TYPE)

    pl = frame.payload
    if int(sum_) > 1:               # 合包
      pl = self._combine(msg_id, int(sum_), int(seq), pl)
      if pl is None:
        return

    message_type = ws_mod.MessageType(type_)
    resp = ws_mod.Response(code=ws_mod.http.HTTPStatus.OK)
    try:
      start = int(round(ws_mod.time.time() * 1000))
      if message_type in (ws_mod.MessageType.EVENT, ws_mod.MessageType.CARD):
        result = self._event_handler._do_without_validation(pl)
      else:
        return
      end = int(round(ws_mod.time.time() * 1000))
      header = hs.add()
      header.key = ws_mod.HEADER_BIZ_RT
      header.value = str(end - start)
      if result is not None:
        resp.data = ws_mod.base64.b64encode(
          ws_mod.JSON.marshal(result).encode(ws_mod.UTF_8))
    except Exception as e:
      logger.error('[Feishu] WS 处理帧失败 type=%s id=%s: %s',
                   message_type.value, msg_id, e)
      resp = ws_mod.Response(code=ws_mod.http.HTTPStatus.INTERNAL_SERVER_ERROR)

    frame.payload = ws_mod.JSON.marshal(resp).encode(ws_mod.UTF_8)
    await self._write_message(frame.SerializeToString())

  client_cls._handle_data_frame = _handle_data_frame
  client_cls._rz_card_patched = True
  logger.info('[Feishu] 已修补 lark-oapi WS 卡片回调（CARD 帧）')


def _run_ws(event_handler_factory) -> None:
  global _ws_client, _ws_loop
  loop = asyncio.new_event_loop()
  asyncio.set_event_loop(loop)
  _ws_loop = loop
  try:
    import lark_oapi as lark
    import lark_oapi.ws.client as _ws_client_mod

    # 替换 SDK 模块级 loop，规避主线程 uvloop 冲突
    _ws_client_mod.loop = loop
    # 1.7.3 丢弃 CARD 帧 → 卡片按钮回调静默失效，原地修补成走事件分发
    _patch_ws_card_frames(_ws_client_mod)

    # python.org 版 Python 在 macOS 上自带 cert.pem 缺失，websockets 默认 SSL 上下文
    # 无信任锚，连 wss://open.feishu.cn 报 self-signed certificate in certificate chain。
    # 改用 certifi 的 CA bundle（与 requests 同源），让 websockets.connect 能校验飞书证书。
    _ssl_context = ssl.create_default_context(cafile=certifi.where())
    _orig_ws_connect_kwargs = _ws_client_mod._ws_connect_kwargs

    # 签名在 SDK 版本间变过：1.7.3 是 `_ws_connect_kwargs()`，1.7.5 起是
    # `_ws_connect_kwargs(connection_headers)`。写成固定无参会 TypeError，
    # 症状是 WS **根本连不上**（日志只有一行 connect failed）。这里一律透传。
    def _ws_connect_kwargs(*args, **kwargs):
      merged = _orig_ws_connect_kwargs(*args, **kwargs)
      merged['ssl'] = _ssl_context
      return merged

    _ws_client_mod._ws_connect_kwargs = _ws_connect_kwargs

    event_handler = event_handler_factory(lark)
    ws_client = lark.ws.Client(
      app_id=settings.LARK_APP_ID,
      app_secret=settings.LARK_APP_SECRET,
      event_handler=event_handler,
      log_level=lark.LogLevel.INFO,
    )
    _ws_client = ws_client
    ws_client.start()
  except Exception:
    # 主动断连时 loop.stop() 会让 run_until_complete 抛 RuntimeError，属预期
    if not _ws_stop.is_set():
      logger.exception('[Feishu] WebSocket 异常退出')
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
  # 先断开、再释放锁：新 leader 接上时本进程已不在收事件（优雅交接）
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
  logger.info('[Feishu] 飞书机器人已停止')
