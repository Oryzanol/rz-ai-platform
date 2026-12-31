"""定时任务运行心跳租约：run 执行期间持有 Redis 键，进程崩溃/被杀后自然过期。

调度器据此区分「还有活进程在跑」与「进程已死残留的 pending/running run」：
键在 = 不动它；键不在且已超宽限 = 清扫标 failed，确定性预设按原期号补跑一次
（见 scheduler._cleanup_stale_runs / run_recovery）。Redis 异常一律 fail-open。
"""

import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from config.redis_conn import redis_manager
from config.settings import settings

logger = logging.getLogger(__name__)

# 只删自己的 token：防旧协程退出时把同名键（新一次运行）删掉
_RELEASE_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('del', KEYS[1])
end
return 0
"""


def alive_key(task_id: str) -> str:
  return redis_manager.key(f'scheduled:run:alive:{task_id}')


def _as_utc(dt: datetime) -> datetime:
  return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def is_stale(triggered_at: datetime, now: datetime, grace_seconds: int) -> bool:
  """triggered_at 早于 now - grace 才算陈旧（未超宽限 / 刚好等于都不算）。"""
  return (_as_utc(now) - _as_utc(triggered_at)).total_seconds() > grace_seconds


@asynccontextmanager
async def hold_run_lease(task_id: str):
  """执行 run 期间持有心跳租约：SET token EX TTL，后台每 TTL/3 续期，退出按 token 删键。"""
  key = alive_key(task_id)
  token = uuid.uuid4().hex
  ttl = max(10, int(settings.SCHEDULED_TASK_RUN_LEASE_SECONDS))
  client = redis_manager.client

  async def _renew_loop():
    # 用 SET 而非 EXPIRE：Redis 抖动导致首次 set 失败时，下一轮自动补上
    while True:
      await asyncio.sleep(ttl / 3)
      try:
        await asyncio.to_thread(client.set, key, token, ex=ttl)
      except Exception as e:
        logger.warning('续期运行心跳失败 task_id=%s: %s', task_id, e)

  try:
    await asyncio.to_thread(client.set, key, token, ex=ttl)
  except Exception as e:
    logger.warning('写运行心跳失败（照常执行，由续期轮次补写）task_id=%s: %s', task_id, e)

  renew_task = asyncio.create_task(_renew_loop())
  try:
    yield
  finally:
    renew_task.cancel()
    try:
      await renew_task
    except asyncio.CancelledError:
      pass
    try:
      await asyncio.to_thread(client.eval, _RELEASE_LUA, 1, key, token)
    except Exception as e:
      logger.warning('删除运行心跳失败（靠 TTL 自愈）task_id=%s: %s', task_id, e)
