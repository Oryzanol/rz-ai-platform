"""定时任务调度器：asyncio 后台轮询 + Redis 分布式锁防多 worker 重复触发

多进程（WORKERS>1）/多节点下每个 worker 都在轮询同一批到期任务，靠 Redis 锁
（set nx）保证每个任务只有抢到锁的 worker 真正推进并执行。锁内重新读任务
（fresh）关闭「读旧快照后重复推进」的竞态。
"""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from config.redis_conn import redis_manager
from config.settings import settings
from service.scheduled_task.repository import get_due_tasks, get_task, set_next_run
from service.scheduled_task.runner import run_task

logger = logging.getLogger(__name__)

_task: asyncio.Task | None = None
_stop = False
# 在飞的任务协程（轮询派发 + 自动补跑）：优雅停机时等它们跑完，别让部署直接杀掉
_inflight: set[asyncio.Task] = set()


class _RunGate:
  """定时任务并发闸：优先**跨进程**（Redis 计数，生产 4 worker 才限得住），Redis 不可用降级进程内。

  为什么需要：调度器是"到点就 `asyncio.create_task(run_task)`"，**原本没有任何上限** ——
  多份重任务撞在一起（36 份报告 + 用户自建任务）会同时打上游，而上游对长流式生成本就不稳
  （实测并发越高越容易 `StreamChunkTimeoutError`）。上限只为保护，不为提速。
  """

  def __init__(self, limit: int, dist=None, redis_client=None, key: str = ''):
    self._limit = max(1, limit)
    self._dist = dist
    self._redis = redis_client
    self._key = key
    self._local = asyncio.Semaphore(self._limit)

  async def acquire(self, task_id: str) -> str:
    """返回占用方式（'redis' / 'local' / 'failopen'），release 时按它归还。"""
    if self._dist is None:
      await self._local.acquire()
      return 'local'
    # DistributedSemaphore 只有非阻塞 try_acquire → 轮询等待（最多约 10 分钟）
    for _ in range(300):
      try:
        if await self._dist.try_acquire():
          await self._renew_lease()
          return 'redis'
      except Exception as e:            # Redis 抖动：直接放行，别把定时任务全堵死
        logger.warning('定时任务并发闸不可用，放行: %s', e)
        return 'failopen'
      await asyncio.sleep(2)
    logger.warning('等并发槽位超时，放行 task_id=%s', task_id)
    return 'failopen'

  async def release(self, mode: str) -> None:
    if mode == 'redis':
      try:
        await self._dist.release()
      except Exception as e:
        logger.warning('释放并发槽位失败（计数可能偏高，靠 TTL 自愈）: %s', e)
    elif mode == 'local':
      self._local.release()

  async def _renew_lease(self) -> None:
    """给计数键续 TTL：DistributedSemaphore 无过期，worker 被 kill 会永久漏槽位。"""
    if self._redis is None or not self._key:
      return
    try:
      await self._redis.expire(self._key, settings.SCHEDULED_TASK_SLOT_LEASE_TTL)
    except Exception:
      pass


_gate: _RunGate | None = None


def _get_gate() -> _RunGate:
  """惰性构建并发闸（首次用到时连一次 Redis；失败降级进程内）。"""
  global _gate
  if _gate is not None:
    return _gate
  limit = settings.SCHEDULED_TASK_MAX_CONCURRENCY
  try:
    import redis.asyncio as aioredis
    client = aioredis.Redis(
      host=settings.REDIS_HOST, port=settings.REDIS_PORT,
      password=settings.REDIS_PASSWORD or None, db=settings.REDIS_DB,
      decode_responses=True, socket_timeout=5,
    )
    key = redis_manager.key('scheduled:run:slots')
    from core.scheduler.semaphore import DistributedSemaphore
    _gate = _RunGate(limit, dist=DistributedSemaphore(client, key, limit), redis_client=client, key=key)
    logger.info('定时任务并发闸就绪：跨进程 Redis 限 %d', limit)
  except Exception as e:
    logger.warning('定时任务并发闸降级为进程内限 %d: %s', limit, e)
    _gate = _RunGate(limit)
  return _gate


async def _run_with_gate(task, recovery_period_key: str | None = None) -> None:
  """占槽 → 跑任务 → 归还（并发上限之外的行为与直接 run_task 完全一致）。"""
  mode = await _get_gate().acquire(task.task_id)
  try:
    await run_task(task, recovery_period_key=recovery_period_key)
  finally:
    await _get_gate().release(mode)


def _track(coro) -> asyncio.Task:
  """启动任务并登记进 `_inflight`（完成自动移除），供 shutdown 等待。"""
  t = asyncio.create_task(coro)
  _inflight.add(t)
  t.add_done_callback(_inflight.discard)
  return t


def spawn_recovery_run(task, period_key: str) -> None:
  """供 run_recovery.plan_for 调用：补跑同样走并发闸 + 心跳租约，并纳入停机等待。"""
  _track(_run_with_gate(task, recovery_period_key=period_key))


async def _poll_once() -> None:
  now = datetime.now(timezone.utc)
  due = await get_due_tasks(now=now)
  for task in due:
    lock_key = redis_manager.key(f'scheduled:{task.task_id}:lock')
    # 同步 redis 客户端，放线程池避免阻塞事件循环
    acquired = await asyncio.to_thread(
      redis_manager.client.set,
      lock_key, uuid.uuid4().hex,
      nx=True, ex=settings.SCHEDULED_TASK_LOCK_TTL,
    )
    if not acquired:
      continue
    try:
      # 锁内重新读最新任务：等锁期间可能已被别的 worker 推进，读到已过期则跳过
      fresh = await get_task(task.task_id)
      if fresh is None or not fresh.enabled:
        continue
      if fresh.next_run_at and fresh.next_run_at > datetime.now(timezone.utc):
        continue
      await set_next_run(fresh)
      _track(_run_with_gate(fresh))   # 经并发闸（限 SCHEDULED_TASK_MAX_CONCURRENCY）
    finally:
      await asyncio.to_thread(redis_manager.client.delete, lock_key)


async def _cleanup_supplier() -> None:
  """供应商检查中断自愈：崩溃重启时运行锁可能还没过期，启动清理会跳过；
  锁过期后由这里补一刀，把仍是 running 的批次标记失败（锁在则直接返回，开销一次 exists）。

  独立 try 且在 `_poll_once` 之后：供应商模块出任何问题都不能拖住通用定时任务调度。
  """
  try:
    from service.supplier_compliance.service import cleanup_interrupted

    await cleanup_interrupted()
  except Exception as e:
    logger.warning('供应商检查中断清理失败: %s', e)


async def _cleanup_stale_runs() -> None:
  """清扫「无心跳且超宽限」的 pending/running run：标 failed，确定性预设按原期号补跑一次。

  进程被杀/崩溃时 run 不会走到 `finish_run`：先看心跳键（在 = 还有活进程在跑，跳过；
  查询异常本轮整体跳过，fail-open），键不在且超 `SCHEDULED_TASK_STALE_GRACE_SECONDS` →
  `fail_run_if_unfinished` 条件更新（多 worker 单赢家）。单赢家才进补跑判定
  （`has_success_run` / 已补过一次 / Redis 锁 均在 `run_recovery.plan_for`）。
  """
  from service.scheduled_task import run_recovery
  from service.scheduled_task.repository import fail_run_if_unfinished, list_unfinished_runs
  from service.scheduled_task.run_lease import alive_key

  now = datetime.now(timezone.utc)
  grace = settings.SCHEDULED_TASK_STALE_GRACE_SECONDS
  try:
    runs = await list_unfinished_runs(now - timedelta(seconds=grace))
  except Exception as e:
    logger.warning('陈旧定时任务 run 查询失败: %s', e)
    return
  for run in runs:
    try:
      alive = await asyncio.to_thread(redis_manager.client.exists, alive_key(run.task_id))
    except Exception as e:
      logger.warning('运行心跳查询失败，本轮跳过陈旧 run 清扫: %s', e)
      return
    if alive:
      continue
    try:
      interrupted = await fail_run_if_unfinished(run.run_id, error=run_recovery.INTERRUPTED_ERROR)
    except Exception as e:
      logger.warning('标记陈旧 run 失败出异常 run_id=%s: %s', run.run_id, e)
      continue
    if not interrupted:
      continue
    logger.warning('陈旧 run 标记失败 task_id=%s run_id=%s period=%s',
                   run.task_id, run.run_id, getattr(run, 'period_key', ''))
    try:
      task = await get_task(run.task_id)
      if task is not None:
        await run_recovery.plan_for(task, run)
    except Exception as e:
      logger.warning('自动补跑判定异常 task_id=%s: %s', run.task_id, e)


async def _loop() -> None:
  while not _stop:
    try:
      await _poll_once()
    except Exception as e:
      logger.warning('定时任务轮询异常: %s', e)
    await _cleanup_supplier()
    try:
      await _cleanup_stale_runs()
    except Exception as e:
      logger.warning('陈旧 run 清扫异常: %s', e)
    await asyncio.sleep(settings.SCHEDULED_TASK_POLL_INTERVAL)


async def start() -> None:
  """启动后台轮询（幂等；main.py lifespan 调用）"""
  global _task, _stop
  if _task is not None:
    return
  _stop = False
  _task = asyncio.create_task(_loop())
  logger.info('定时任务调度器已启动，轮询间隔 %ss', settings.SCHEDULED_TASK_POLL_INTERVAL)


async def shutdown() -> None:
  """停止后台轮询并等在飞任务跑完（main.py lifespan 关闭时调用）。

  等待期内任务协程继续续心跳、不会过期；超 `SCHEDULED_TASK_SHUTDOWN_WAIT_SECONDS`
  仍未完成的取消掉——没走到 `finish_run` 的 run 由下次启动清扫 + 自动补跑兜底。
  """
  global _task, _stop
  _stop = True
  if _task is not None:
    _task.cancel()
    try:
      await _task
    except asyncio.CancelledError:
      pass
    _task = None
  pending = set(_inflight)
  if not pending:
    return
  logger.info('优雅停机：等待 %d 个在飞的定时任务（最多 %ss）',
              len(pending), settings.SCHEDULED_TASK_SHUTDOWN_WAIT_SECONDS)
  _done, still = await asyncio.wait(
    pending, timeout=settings.SCHEDULED_TASK_SHUTDOWN_WAIT_SECONDS)
  if still:
    logger.warning('优雅停机等待超时，取消 %d 个在飞任务（下次启动清扫并补跑）', len(still))
    for t in still:
      t.cancel()
    await asyncio.gather(*still, return_exceptions=True)
