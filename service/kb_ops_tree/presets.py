"""运维管理体系同步的定时任务预设（每天 01:00）。

默认关闭（`KB_OPS_TREE_SYNC_ENABLED=false`）。开启后是独立一族系统任务
（前缀 `kb_ops_tree__`），`report_templates` 的 stale 清理必须排除本前缀。
"""

import logging

from config.settings import settings

logger = logging.getLogger(__name__)

PREFIX = 'kb_ops_tree__'
KEY = f'{PREFIX}daily'
NAME = '数据中心运维管理体系 · 同步到知识库'


def enabled() -> bool:
  return bool(settings.KB_OPS_TREE_SYNC_ENABLED)


def preset_cron() -> str:
  return settings.KB_OPS_TREE_CRON or '0 1 * * *'


def render_prompt() -> str:
  return (
    '拉取综合管理平台「数据中心运维管理体系」整棵目录，'
    '把支持的文件同步进知识库：新增入库，内容变化则覆盖，树上删除的一并删除。'
  )


async def ensure_kb_ops_tree_presets() -> list[str]:
  """启动时幂等建预设，并保证知识库分组存在。"""
  if not enabled():
    return []
  from service.channels.leader import LeaderLock
  from service.kb_ops_tree.sync import ensure_group
  from service.scheduled_task import repository as repo

  try:
    await ensure_group()
  except Exception as exc:
    logger.warning('运维管理体系知识库分组创建失败（继续建预设）: %s', exc)

  lock = LeaderLock('sched:kb-ops-tree-preset-ensure', ttl=300)
  try:
    acquired = lock.try_acquire()
  except Exception as exc:
    logger.warning('运维管理体系预设初始化锁获取失败（继续执行）: %s', exc)
    acquired = True
  if not acquired:
    logger.info('运维管理体系预设已由其他 worker 初始化，跳过')
    return []

  try:
    try:
      await repo.ensure_system_task(
        KEY,
        name=NAME,
        description='每天把数据中心运维管理体系的文件同步到知识库',
        cron_expr=preset_cron(),
        prompt=render_prompt(),
        task_mode='normal',
        thread_strategy='new',
      )
    except Exception as exc:
      logger.warning('运维管理体系预设初始化失败（跳过）: %s', exc)
      return []

    try:
      stale = await repo.disable_stale_system_tasks([KEY], prefix=PREFIX)
      if stale:
        logger.warning('已停用下线的运维管理体系预设: %s', stale)
    except Exception as exc:
      logger.warning('清理下线运维管理体系预设失败（不影响启动）: %s', exc)
    return [KEY]
  finally:
    lock.release()
