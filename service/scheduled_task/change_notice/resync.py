"""变更群消息「原地编辑」后台回查（多 worker Redis 选主，只读+刷新库内正文）。

飞书群消息可被**原地编辑**（如把日期 typo「6日」改成「7日」），但起飞书无 message-updated
事件、我们只在 WS 发送那一刻入库过一次 → 库里仍是旧正文，提醒/统计都会按旧文本判。

回查只做一件事：把最近 `CHANGE_NOTICE_RESYNC_HOURS`（默认 6h）的群消息按**当前正文**重拉
入库（`workflow.sync_window` → `_UPSERT_SQL` 冲突即更新 text），配合内容指纹 `fp` 让统计
缓存/快照失效重算。**只用于后台保鲜**；发送/出表/导出等操作前还会**主动刷新一次**
（`workflow.resync_recent`），那才是防误报的关键。

压力：变更群是「每日变更通知」，量本就低（每天几十条级），6h 窗口通常个位数到几十条、
1~2 页 `message.list`；每 30 分钟一轮，远低于限流。
"""

from __future__ import annotations

import asyncio
import json
import logging

from config.settings import settings
from service.scheduled_task.change_notice.workflow import resync_recent

logger = logging.getLogger(__name__)


async def run_once(hours: int | None = None) -> dict:
  """回查一轮（窗口默认 `CHANGE_NOTICE_RESYNC_HOURS`=6h）。异常不外抛。"""
  try:
    return await resync_recent(hours)
  except Exception as e:      # noqa: BLE001 — 回查失败不拖垮后台循环
    logger.warning('[ChangeResync] 回查失败: %s', e)
    return {'error': f'{type(e).__name__}: {str(e)[:200]}'}


# ---------------- 后台循环 ----------------

_background: asyncio.Task | None = None


async def _loop() -> None:
  from service.channels.leader import LeaderLock

  interval = max(60, int(settings.CHANGE_NOTICE_RESYNC_INTERVAL_SECONDS or 1800))
  lock = LeaderLock('change_resync:scan', ttl=interval * 2)
  while True:
    leader = True
    try:
      leader = lock.is_leader() or lock.try_acquire()
      if leader:
        lock.renew()
    except Exception as e:
      logger.warning('[ChangeResync] 选主失败: %s', e)
    if leader:
      summary = await run_once()
      if summary.get('saved') or summary.get('recalled') or summary.get('error'):
        logger.info('[ChangeResync] 回查完成 %s', summary)
    await asyncio.sleep(interval)


async def start_background() -> None:
  global _background
  if _background is not None:
    return
  if not getattr(settings, 'CHANGE_NOTICE_RESYNC_ENABLED', True):
    return
  _background = asyncio.create_task(_loop())


async def stop_background() -> None:
  global _background
  if _background is not None:
    _background.cancel()
    _background = None


def _main(argv=None) -> int:
  import argparse

  parser = argparse.ArgumentParser(description='变更群消息原地编辑回查（手动补一次）')
  parser.add_argument('--once', action='store_true', help='回查一轮')
  parser.add_argument('--hours', type=int, default=None,
                      help='回查窗口小时数（默认 CHANGE_NOTICE_RESYNC_HOURS）')
  args = parser.parse_args(argv)
  if not args.once:
    parser.print_help()
    return 0
  summary = asyncio.run(run_once(args.hours))
  print('summary:', json.dumps(summary, ensure_ascii=False))
  return 0


if __name__ == '__main__':
  raise SystemExit(_main())
