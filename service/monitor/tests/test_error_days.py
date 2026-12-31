"""监控错误按日窗口自检（纯 assert，不连 Mongo）。

    python -m service.monitor.tests.test_error_days
"""
from __future__ import annotations

from service.monitor.store import day_window, is_ssh_collect_error, next_day, parse_day


def test_full_retain_window_without_start():
  days = day_window(30, None, '2026-12-26')
  assert len(days) == 30
  assert days[0] == '2026-12-26'
  assert days[-1] == '2026-11-27'
  print('ok full window')


def test_start_after_window_skips_earlier_days():
  days = day_window(30, '2026-12-26', '2026-12-26')
  assert days == ['2026-12-26']
  print('ok start today')


def test_start_inside_window_keeps_zero_days_after_start():
  days = day_window(30, '2026-12-24', '2026-12-26')
  assert days == ['2026-12-26', '2026-12-25', '2026-12-24']
  print('ok start inside window')


def test_start_before_window_clipped_to_retain_days():
  days = day_window(30, '2026-10-01', '2026-12-26')
  assert len(days) == 30
  assert days[0] == '2026-12-26'
  assert days[-1] == '2026-11-27'
  print('ok clip retain')


def test_ssh_collect_error_detect():
  assert is_ssh_collect_error(
    'SSH range@10.100.17.151 采集失败（exit 255）: Connection timed out'
  )
  assert is_ssh_collect_error('SSH 采集超时（90s）')
  assert is_ssh_collect_error('SSH 密钥不存在: /tmp/id_ed25519')
  assert is_ssh_collect_error('本机找不到 ssh 命令')
  assert is_ssh_collect_error('当前需要 SSH 采集，但配置里没有 ssh 段')
  assert not is_ssh_collect_error('Prometheus 返回不完整: instant_waiting')
  assert not is_ssh_collect_error('未登记的 collector: qwen')
  assert not is_ssh_collect_error('本机采集超时（90s）')
  assert not is_ssh_collect_error('Agent stream error thread=rz-agent-aaa')
  print('ok ssh collect error detect')


def test_next_day_and_parse():
  assert next_day('2026-12-26') == '2026-12-27'
  assert next_day('2026-12-31') == '2027-01-01'
  parse_day('2026-12-26')
  try:
    parse_day('2026/12/26')
  except ValueError:
    print('ok parse reject')
    return
  raise AssertionError('非法日期应报错')


if __name__ == '__main__':
  test_full_retain_window_without_start()
  test_start_after_window_skips_earlier_days()
  test_start_inside_window_keeps_zero_days_after_start()
  test_start_before_window_clipped_to_retain_days()
  test_ssh_collect_error_detect()
  test_next_day_and_parse()
  print('6 项通过')
