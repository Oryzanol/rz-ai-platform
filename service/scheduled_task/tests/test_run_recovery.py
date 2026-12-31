"""陈旧 run 自动补跑自检（纯 assert、不连库/Redis）：白名单、期号解析、窗口还原、去重口径。"""

from datetime import date, time, timedelta
from types import SimpleNamespace

from service.scheduled_task.run_recovery import (
  INTERRUPTED_ERROR,
  parse_period_anchor,
  parse_shift_key,
  supports_auto_recovery,
)


def _task(template_id):
  return SimpleNamespace(template_id=template_id)


def test_supports_auto_recovery_whitelist():
  yes = [
    'incident__all__shift',
    'compliance__alarm_shift',
    'change_notice__all__daily',
    'changenotice__nationwide__weekly',
    'event__nationwide__weekly',
    'breakdown__廊坊__monthly',
    'threshold__nationwide__yearly',
  ]
  no = [
    '',
    'change_forecast__all__daily',
    'change_forecast__all__hourly',
    'training__weekly',
    'doc_update__monthly',
    'kb_ops_tree__monthly',
    'drill_audit__weekly',
    'personnel__weekly',
    'supplier_compliance__quarterly',
    'user_custom_whatever',
  ]
  for tid in yes:
    assert supports_auto_recovery(_task(tid)) is True, tid
  for tid in no:
    assert supports_auto_recovery(_task(tid)) is False, tid


def test_parse_shift_key():
  assert parse_shift_key('2026-12-22-d') == ('day', date(2026, 12, 22))
  assert parse_shift_key('2026-12-22-n') == ('night', date(2026, 12, 22))
  assert parse_shift_key(' 2026-12-22-d ') == ('day', date(2026, 12, 22))
  for bad in ('', None, '2026-12-22', '2026-12-22-x', '2026-13-01-d', '2026-W41'):
    assert parse_shift_key(bad) is None, bad


def test_parse_period_anchor_week():
  parsed = parse_period_anchor('2026-W41')
  assert parsed is not None
  assert parsed[0] == 'weekly'
  # ISO 周 2026-W41 周一起 + 7 天 = 下一周周一 0 点
  expected_day = date.fromisocalendar(2026, 41, 1)
  anchor = parsed[1]
  assert anchor.date() == expected_day + timedelta(days=7)
  assert anchor.timetz().replace(tzinfo=None) == time(0, 0)
  assert anchor.tzinfo is not None
  # 小写 w 也认
  assert parse_period_anchor('2026-w41')[0] == 'weekly'
  # 非法周次
  assert parse_period_anchor('2026-W99') is None


def test_parse_period_anchor_month_year():
  month = parse_period_anchor('2026-10')
  assert month is not None and month[0] == 'monthly'
  assert month[1].year == 2026 and month[1].month == 11 and month[1].day == 1
  # 12 月跨年
  dec = parse_period_anchor('2026-12')
  assert dec[0] == 'monthly'
  assert dec[1].year == 2027 and dec[1].month == 1 and dec[1].day == 1

  year = parse_period_anchor('2026')
  assert year is not None and year[0] == 'yearly'
  assert year[1].year == 2027 and year[1].month == 1 and year[1].day == 1

  for bad in ('', None, '2026-13', '2026-0', '26', 'abc', '2026-12-22-d'):
    assert parse_period_anchor(bad) is None, bad


def test_window_from_key_round_trip():
  from service.scheduled_task.compliance import checks
  from service.scheduled_task.incident_stats.workflow import window_from_key

  for kind in ('day', 'night'):
    w = checks.shift_window_for(kind, date(2026, 12, 22))
    got = window_from_key(w['key'])
    assert got is not None, kind
    assert len(got) == 5
    start_s, end_s, period_key, period_label, window_desc = got
    assert period_key == w['key']
    assert start_s == w['start_s'] and end_s == w['end_s']
    assert period_label == w['label']
    assert '2026-12-22' in window_desc
  # 非法期号
  assert window_from_key('2026-12-22') is None
  assert window_from_key('bogus') is None


def test_parse_period_anchor_naive_uses_task_tz():
  parsed = parse_period_anchor('2026-12')
  assert parsed is not None
  assert parsed[1].utcoffset().total_seconds() == 8 * 3600


def test_interrupted_error_constant():
  assert INTERRUPTED_ERROR.startswith('运行被中断未完成')


if __name__ == '__main__':
  for name, fn in sorted(globals().items()):
    if name.startswith('test_') and callable(fn):
      fn()
  print('陈旧 run 自动补跑自检通过')
