"""进程内 lark WS 哨兵：保证每个后端进程**最多只有一个**飞书 WebSocket 机器人在跑。

原因（读 SDK 源码确认）：`lark_oapi.ws.client` 的 event loop 是**模块级全局**
（`client.loop`，import 时设一次、`_run_ws` 每次覆盖）。同一进程里两个 `ws.Client`
会互相覆盖这个全局、互相 `loop.create_task`，跨 loop 抛 RuntimeError。

多 worker 部署下，两个机器人各用一把 Redis `LeaderLock`（agent=`lark:leader`、
risk=`lark:risk:leader`）选主。两把锁互相独立，**有可能被同一个 worker 同时抢到**；
一旦同进程被选成两个机器人，本模块让后到者主动让位（不建 WS、并让出它那把锁），
由其它 worker 接手，从而始终「一进程一 WS」。
"""

import logging

logger = logging.getLogger(__name__)

# 本进程当前占用 WS 槽位的机器人名（'agent' / 'risk' / None）
_owner: str | None = None


def claim(bot: str) -> bool:
  """占用本进程 WS 槽位。空 → 占用并返回 True；已被同 bot 占用 → True；被别的 bot 占用 → False。"""
  global _owner
  if _owner is None:
    _owner = bot
    logger.info('[LarkWSGuard] 进程 WS 槽位由 %s 占用', bot)
    return True
  if _owner == bot:
    return True
  logger.warning('[LarkWSGuard] 进程 WS 槽位已被 %s 占用，%s 让位', _owner, bot)
  return False


def release(bot: str) -> None:
  """释放本进程 WS 槽位（仅当持有者是 bot 时；幂等）。"""
  global _owner
  if _owner == bot:
    logger.info('[LarkWSGuard] 进程 WS 槽位由 %s 释放', bot)
    _owner = None


def held_by_other(bot: str) -> bool:
  """本进程 WS 槽位是否已被「另一个」机器人占用（用于让本 bot 的选主循环主动避让）。"""
  return _owner is not None and _owner != bot
