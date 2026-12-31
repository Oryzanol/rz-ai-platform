"""DCIM ingest 日志解析自检（纯 assert，不连 SSH / Docker）。

    python -m service.monitor.tests.test_dcim_ingest_parse
"""
from __future__ import annotations

from service.monitor.parsers.dcim_ingest import parse_dcim_ingest
from service.monitor.settings import Defaults, ServiceConfig

_SVC = ServiceConfig(
  id='dcim-ingest', name='DCIM 实时落库', enabled=True,
  collector='docker_logs', parser='dcim_ingest', container='rz-dcim-ingest',
)
_DEF = Defaults(window_seconds=120, refresh_seconds=30, log_timezone='UTC')

_SAMPLE = '''
2026-12-25T02:34:00.000000000Z 2026-12-25 02:34:00,000 | INFO  | 9 | dcim-廊坊A-real-5 | service.dcim_ingest.consumers | [廊坊A/real#5] lag=100 累计=1 DLQ=0 空包=0 档案缺失=1 语句=1 缓冲=0 等待=0s
2026-12-25T02:34:10.000000000Z 2026-12-25 02:34:10,000 | INFO  | 9 | dcim-廊坊A-real-6 | service.dcim_ingest.consumers | [廊坊A/real#6] lag=50 累计=1 DLQ=0
2026-12-25T02:34:20.000000000Z 2026-12-25 02:34:20,000 | INFO  | 8 | dcim-平湖A-real-0 | service.dcim_ingest.consumers | [平湖A/real#0] lag=- 累计=1 DLQ=0
2026-12-25T02:34:30.000000000Z 2026-12-25 02:34:30,000 | INFO  | 9 | dcim-廊坊A-real-5 | service.dcim_ingest.consumers | [廊坊A/real#5] 落库 31785 行（设备×时刻）语句=134 行/语句=237.2 触发=rows 用时 40.38s（累计 557866026）
2026-12-25T02:34:40.000000000Z 2026-12-25 02:34:40,000 | INFO  | 9 | dcim-廊坊A-real-6 | service.dcim_ingest.consumers | [廊坊A/real#6] 落库 10000 行（设备×时刻）+ PUE 2 行 语句=10 用时 10.00s（累计 1）
2026-12-25T02:34:41.000000000Z 2026-12-25 02:34:41,000 | INFO  | 9 | dcim-廊坊A-alarm | service.dcim_ingest.consumers | [廊坊A/alarm] 落库 5 条 用时 0.01s（累计 1148510）
2026-12-25T02:35:00.000000000Z 2026-12-25 02:35:00,000 | INFO  | 9 | dcim-廊坊A-real-5 | service.dcim_ingest.consumers | [廊坊A/real#5] lag=80 累计=2 DLQ=0 档案缺失=12 合并失败=1 子表换名=2
2026-12-25T02:35:10.000000000Z 2026-12-25 02:35:10,000 | INFO  | 9 | dcim-廊坊A-real-6 | service.dcim_ingest.consumers | [廊坊A/real#6] lag=40 累计=2 DLQ=0 档案缺失=3
2026-12-25T02:35:20.000000000Z 2026-12-25 02:35:20,000 | WARNING | 82 | dcim-重庆-real-2 | service.dcim_ingest.consumers | [重庆/real#2] 写 TDengine 失败(4/5): TDengine 报错: SQL statement too long
2026-12-25T02:35:21.000000000Z 2026-12-25 02:35:21,000 | INFO  | 1 | x | httpx | HTTP Request: POST http://10.100.17.101:6041/rest/sql/dcim "HTTP/1.1 200 OK"
2026-12-25T02:35:22.000000000Z 2026-12-25 02:35:22,000 | WARNING | 7 | dcim-廊坊A-real-1 | service.dcim_ingest.wide_writer | [廊坊A] 设备 abc 写入失败（跳过该设备，不影响同批其它）: Too many columns
2026-12-25T02:35:23.000000000Z 2026-12-25 02:35:23,000 | INFO  | 7 | dcim-廊坊A-real-1 | service.dcim_ingest.wide_writer | [廊坊A] 设备档案暂缺 2 台（配置类 topic 未到？300s 后会重查，可靠保留期重放补）
'''


def test_lag_sum_and_ignore_dash():
  out = parse_dcim_ingest(_SAMPLE, _SVC, _DEF)
  rows = {r['park']: r for r in out['tables'][0]['rows']}
  assert rows['廊坊A']['lag'] == 120  # 80+40，取各线程最新
  assert rows['廊坊A']['threads'] == 2
  assert '平湖A' not in rows  # lag=- 丢弃
  print('ok lag sum')


def test_row_rate_excludes_alarm_and_counts_pue_device_rows():
  out = parse_dcim_ingest(_SAMPLE, _SVC, _DEF)
  # 31785 + 10000 = 41785；告警「5 条」不计；PUE 行不加进设备行
  assert out['summary']['row_sum'] == 41785
  assert out['summary']['row_rate'] == round(41785 / 120, 1)
  print('ok row rate')


def test_flush_median_max():
  out = parse_dcim_ingest(_SAMPLE, _SVC, _DEF)
  assert out['summary']['flush_median'] == 25.19  # median(40.38, 10.00)
  assert out['summary']['flush_max'] == 40.38
  print('ok flush')


def test_lag_trend_down_is_negative():
  out = parse_dcim_ingest(_SAMPLE, _SVC, _DEF)
  # real#5: 80-100=-20；real#6: 40-50=-10；合计 -30
  assert out['summary']['lag_trend'] == -30
  print('ok lag trend')


def test_error_match_and_beijing_time():
  out = parse_dcim_ingest(_SAMPLE, _SVC, _DEF)
  assert out['summary']['error_count'] == 2
  texts = [e['text'] for e in out['lists'][1]['items']]
  assert any('写 TDengine 失败' in t for t in texts)
  assert any('写入失败（跳过该设备' in t for t in texts)
  assert all('档案缺失=' not in t for t in texts)
  assert all('设备档案暂缺' not in t for t in texts)
  err = next(e for e in out['lists'][1]['items'] if '写 TDengine 失败' in e['text'])
  assert err['time'] == '2026-12-25 10:35:20'  # UTC 02:35:20 → 北京 10:35:20
  assert err['type'] == '写库失败'
  assert err['level'] == 'warning'
  print('ok error + tz')


def test_park_counters_from_lag_lines():
  out = parse_dcim_ingest(_SAMPLE, _SVC, _DEF)
  rows = {r['park']: r for r in out['tables'][0]['rows']}
  assert rows['廊坊A']['missing'] == 15  # 12+3
  assert rows['廊坊A']['merge_fail'] == 1
  assert rows['廊坊A']['remap'] == 2
  print('ok park counters')


def test_multiprocess_pid_prefix_still_parses():
  line = (
    '2026-12-25T02:35:00.695640566Z 2026-12-25 02:35:00,695 | INFO  | 9 | '
    'dcim-廊坊A-real-11 | service.dcim_ingest.consumers | '
    '[廊坊A/real#11] 落库 31110 行（设备×时刻）语句=136 行/语句=228.8 触发=rows 用时 6.90s（累计 4010687）'
  )
  out = parse_dcim_ingest(line, _SVC, _DEF)
  assert out['summary']['row_sum'] == 31110
  print('ok pid prefix')


def main() -> None:
  test_lag_sum_and_ignore_dash()
  test_row_rate_excludes_alarm_and_counts_pue_device_rows()
  test_flush_median_max()
  test_lag_trend_down_is_negative()
  test_error_match_and_beijing_time()
  test_park_counters_from_lag_lines()
  test_multiprocess_pid_prefix_still_parses()
  print('all passed')


if __name__ == '__main__':
  main()
