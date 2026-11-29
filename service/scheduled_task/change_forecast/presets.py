"""变更预报的定时任务预设（每小时缓存刷新 + 每日11点变更进度 + 每日19点推送，同族三条）。

`CHANGE_FORECAST_ENABLED=true` 才建：
- `change_forecast__all__hourly`：cron `CHANGE_FORECAST_REFRESH_CRON`（默认 `0 0-18,20-23 * * *`，
  **跳过 19 点**，那一点归每日推送），只刷新快照、不推送。
- `change_forecast__all__progress`：cron `CHANGE_FORECAST_PROGRESS_CRON`（默认 `0 11 * * *`），
  推送「变更进度」（日常变更统计 xlsx）到变更通报测试群。
- `change_forecast__all__daily`：cron `CHANGE_FORECAST_CRON`（默认 `0 19 * * *`），
  推送「明日变更预报」+ 再推一次「变更进展」（统计 xlsx）到变更通报测试群。

与其它族各自的 system 任务族隔离，`disable_stale_system_tasks(prefix=…)` 只清理本族。
"""

import logging

from service.scheduled_task.change_forecast import config

logger = logging.getLogger(__name__)

_FAMILY = 'change_forecast'
PREFIX = f'{_FAMILY}__'
ALL_PARKS = 'all'
HOURLY_KEY = f'{PREFIX}{ALL_PARKS}__hourly'
DAILY_KEY = f'{PREFIX}{ALL_PARKS}__daily'
PROGRESS_KEY = f'{PREFIX}{ALL_PARKS}__progress'

_DAILY_DESC = '变更预报：每日19点汇总明日实施期/等待期计划变更（按园区×数据中心）并推送飞书群'
_HOURLY_DESC = '变更预报：每小时刷新明日计划变更缓存（不推送），页面只读此快照'
_PROGRESS_DESC = '变更预报：每日11点推送「变更进度」（日常变更统计）xlsx 到变更通报测试群'


def enabled() -> bool:
  return config.enabled()


def _prompt(kind: str) -> str:
  if kind == 'hourly':
    return '刷新「明日计划变更」快照缓存（查综合管理平台变更单，实施期/等待期且计划窗口与明天有交集）。不推送。'
  if kind == 'progress':
    return '推送当日「变更进度」（日常变更统计 xlsx）到变更通报测试群。'
  return '推送明日计划变更预报（实施期/等待期，计划窗口与明天有交集）xlsx + 当日变更进展（统计 xlsx）到变更通报测试群。'


async def ensure_change_forecast_presets() -> list[str]:
  """启动时幂等建/同步变更预报预设（多 worker 用 Redis 选主）。"""
  from service.channels.leader import LeaderLock
  from service.scheduled_task import repository as repo

  if not enabled():
    try:
      stale = await repo.disable_stale_system_tasks([], prefix=PREFIX)
      if stale:
        logger.warning('变更预报已关闭，停用旧预设: %s', stale)
    except Exception as e:
      logger.warning('停用旧变更预报预设失败（不影响启动）: %s', e)
    return []

  lock = LeaderLock('sched:change-forecast-preset-ensure', ttl=300)
  try:
    acquired = lock.try_acquire()
  except Exception as e:
    logger.warning('变更预报预设初始化锁获取失败（继续执行）: %s', e)
    acquired = True
  if not acquired:
    logger.info('变更预报预设已由其他 worker 初始化，跳过')
    return []

  try:
    planned = [HOURLY_KEY, DAILY_KEY, PROGRESS_KEY]
    created: list[str] = []
    specs = [
      (HOURLY_KEY, '变更预报 · 全部园区 · 每小时缓存刷新', config.cron_refresh(), _HOURLY_DESC, 'hourly'),
      (PROGRESS_KEY, '变更预报 · 全部园区 · 每日11点推送变更进度', config.cron_progress(), _PROGRESS_DESC, 'progress'),
      (DAILY_KEY, '变更预报 · 全部园区 · 每日19点推送', config.cron_daily(), _DAILY_DESC, 'daily'),
    ]
    for key, name, cron, desc, kind in specs:
      try:
        await repo.ensure_system_task(
          key, name=name, description=desc, cron_expr=cron,
          prompt=_prompt(kind), task_mode='normal', thread_strategy='new',
        )
        created.append(key)
      except Exception as e:
        logger.warning('变更预报预设 %s 初始化失败（跳过）: %s', key, e)

    try:
      stale = await repo.disable_stale_system_tasks(planned, prefix=PREFIX)
      if stale:
        logger.warning('已停用下线的变更预报预设: %s', stale)
    except Exception as e:
      logger.warning('清理下线变更预报预设失败（不影响启动）: %s', e)
    try:
      dup = await repo.disable_duplicate_system_tasks(planned)
      if dup:
        logger.warning('已停用 %d 条重复的变更预报预设: %s', len(dup), dup)
    except Exception as e:
      logger.warning('清理重复变更预报预设失败（不影响启动）: %s', e)
    return created
  finally:
    lock.release()
