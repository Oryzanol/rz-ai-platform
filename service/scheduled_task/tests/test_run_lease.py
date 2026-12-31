"""运行心跳租约自检（纯 assert、不连 Redis）：is_stale 边界、alive_key 形态、清扫过滤条件。"""

from datetime import datetime, timedelta, timezone

from config.settings import settings
from service.scheduled_task.run_lease import alive_key, is_stale
from service.scheduled_task.repository import UNFINISHED_FILTER


def test_is_stale_boundaries():
  now = datetime(2026, 12, 22, 18, 10, 0, tzinfo=timezone.utc)
  assert is_stale(now - timedelta(seconds=179), now, 180) is False
  assert is_stale(now - timedelta(seconds=180), now, 180) is False   # 刚好等于不算陈旧
  assert is_stale(now - timedelta(seconds=181), now, 180) is True
  assert is_stale(now + timedelta(seconds=5), now, 180) is False     # 晚于 now 不陈旧


def test_is_stale_naive_triggered_treated_as_utc():
  now = datetime(2026, 12, 22, 18, 10, 0, tzinfo=timezone.utc)
  naive = datetime(2026, 12, 22, 18, 0, 0)   # 无时区，按 UTC 处理
  assert is_stale(naive, now, 180) is True
  assert is_stale(naive, now, 3600) is False


def test_alive_key_shape():
  k1 = alive_key('abc123')
  k2 = alive_key('def456')
  assert k1.startswith(settings.REDIS_PREFIX)
  assert 'scheduled:run:alive:abc123' in k1
  assert k1 != k2


def test_unfinished_filter():
  assert UNFINISHED_FILTER == {'status': {'$in': ['pending', 'running']}}


def test_stale_grace_exceeds_lease():
  # 宽限必须大于租约 TTL：否则进程还在续期、心跳未过期时 run 就被判陈旧
  assert settings.SCHEDULED_TASK_STALE_GRACE_SECONDS > settings.SCHEDULED_TASK_RUN_LEASE_SECONDS


if __name__ == '__main__':
  for name, fn in sorted(globals().items()):
    if name.startswith('test_') and callable(fn):
      fn()
  print('运行心跳租约自检通过')
