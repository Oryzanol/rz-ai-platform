"""陈旧 run 自动补跑：确定性预设按原 run 的 period_key 还原窗口，最多补跑一次。

调度器清扫出「无心跳且超宽限」的 pending/running run 并标 failed 后，若该 run 属
白名单里的确定性预设族，则按原期号补跑一次（不产生新期次、不混乱）：
  1. 窗口/锚点严格从旧 run.period_key 还原，绝不按当前时刻重算；
  2. 该期已有 success run → 跳过；
  3. 该期「中断失败」次数 ≥ 2 → 跳过（即最多自动补跑一次）；
  4. Redis 锁 scheduled:recovery:{task_id}:{period_key} 防多 worker 重复派发。

**不自动补跑**（只标 failed）：用户自建/通用 agent 任务（有副作用）、change_forecast
（推飞书群会重复）、training、doc_update、kb_ops_tree、drill_audit、personnel、
supplier_compliance。
"""

import asyncio
import logging
import re
import uuid
from datetime import date, datetime, time, timedelta

from config.redis_conn import redis_manager

logger = logging.getLogger(__name__)

INTERRUPTED_ERROR = '运行被中断未完成（服务进程重启或异常退出），请重新触发该任务'

_SHIFT_KEY_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})-([dn])$')
_MONTH_ARG_RE = re.compile(r'^(\d{4})-(0[1-9]|1[0-2])$')
_WEEK_ARG_RE = re.compile(r'^(\d{4})-w(\d{2})$', re.IGNORECASE)
_YEAR_ARG_RE = re.compile(r'^(\d{4})$')

_RECOVERABLE_PREFIXES = ('incident__', 'compliance__', 'change_notice__', 'changenotice__')
_NON_RECOVERABLE_PREFIXES = (
  'change_forecast__', 'training__', 'doc_update__', 'kb_ops_tree__',
  'drill_audit__', 'personnel__', 'supplier_compliance__',
)

_RECOVERY_LOCK_TTL = 3600


def supports_auto_recovery(task) -> bool:
  """是否属「可自动补跑」的确定性预设族（且不是有副作用的族）。"""
  tid = getattr(task, 'template_id', '') or ''
  if not tid or tid.startswith(_NON_RECOVERABLE_PREFIXES):
    return False
  if tid.startswith(_RECOVERABLE_PREFIXES):
    return True
  from service.scheduled_task.report.spec import get_report_spec
  return get_report_spec(tid) is not None


def parse_shift_key(period_key: str) -> tuple[str, date] | None:
  """`2026-12-22-d` → ('day', date(2026,12,22))；`-n` → ('night', ...)；非法 None。"""
  m = _SHIFT_KEY_RE.match((period_key or '').strip())
  if not m:
    return None
  try:
    day = date.fromisoformat(m.group(1))
  except ValueError:
    return None
  return ('day' if m.group(2) == 'd' else 'night'), day


def parse_period_anchor(period_key: str) -> tuple[str, datetime] | None:
  """期号 → (周期类型, 锚点)。锚点＝该期结束后次日 0 点（与 replay_presets._parse_period 同口径）。"""
  if not period_key:
    return None
  from service.scheduled_task.repository import _get_task_tz
  tz = _get_task_tz()
  value = period_key.strip()
  year = _YEAR_ARG_RE.match(value)
  if year:
    return 'yearly', datetime(int(year.group(1)) + 1, 1, 1, tzinfo=tz)
  month = _MONTH_ARG_RE.match(value)
  if month:
    y, mon = int(month.group(1)), int(month.group(2))
    anchor = datetime(y + 1, 1, 1) if mon == 12 else datetime(y, mon + 1, 1)
    return 'monthly', anchor.replace(tzinfo=tz)
  week = _WEEK_ARG_RE.match(value)
  if week:
    try:
      monday = date.fromisocalendar(int(week.group(1)), int(week.group(2)), 1)
    except ValueError:
      return None
    return 'weekly', datetime.combine(monday + timedelta(days=7), time.min, tzinfo=tz)
  return None


async def plan_for(task, run) -> bool:
  """陈旧 run 已被标 failed 且为单赢家后调用：判断该期是否应补跑并派发。

  返回 True 表示已派发补跑（或已在跑/已成功而跳过），False 表示跳过。Redis 异常按
  现有约定 fail-open（记 warning 后跳过本轮，等下一轮清扫重判——单赢家条件已过去，
  故这里只在任务仍 pending/running 判定时被调一次，锁只防多 worker 派发）。
  """
  from service.scheduled_task.repository import (
    count_interrupted_failures, get_task, has_success_run,
  )
  from service.scheduled_task.scheduler import spawn_recovery_run

  period_key = getattr(run, 'period_key', '') or ''
  if not period_key:
    return False
  if not supports_auto_recovery(task):
    return False
  if await has_success_run(task.task_id, period_key):
    return False
  if await count_interrupted_failures(task.task_id, period_key, INTERRUPTED_ERROR) >= 2:
    logger.info('该期已自动补跑过一次，不再补跑 task_id=%s period=%s', task.task_id, period_key)
    return False

  lock_key = redis_manager.key(f'scheduled:recovery:{task.task_id}:{period_key}')
  try:
    acquired = await asyncio.to_thread(
      redis_manager.client.set, lock_key, uuid.uuid4().hex,
      nx=True, ex=_RECOVERY_LOCK_TTL,
    )
  except Exception as e:
    logger.warning('补跑锁不可用，跳过本轮 task_id=%s period=%s: %s', task.task_id, period_key, e)
    return False
  if not acquired:
    return False

  fresh = await get_task(task.task_id)
  if fresh is None or not fresh.enabled:
    return False
  logger.warning('自动补跑中断的确定性预设 task_id=%s period=%s run_id=%s',
                 task.task_id, period_key, getattr(run, 'run_id', ''))
  spawn_recovery_run(fresh, period_key)
  return True
