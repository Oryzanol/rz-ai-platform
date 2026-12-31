"""从 rz-dcim-ingest 的 docker logs 解析 TD 实时链路指标与失败原文。"""
from __future__ import annotations

import re
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from service.monitor.settings import Defaults, ServiceConfig

_BEIJING = timezone(timedelta(hours=8))

_DOCKER_TS = re.compile(
  r'^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+'
)
_PY_TS = re.compile(
  r'(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})'
)
_REAL_LABEL = re.compile(
  r'\[(?P<park>[^\]/#]+)/real#(?P<idx>\d+)\]'
)
_THREAD_LABEL = re.compile(
  r'\[(?P<thread>[^\]/#]+(?:/[^\]/#]+)?)\]'
)
_LEVEL = re.compile(r'\|\s*(?P<level>WARNING|ERROR)\s*\|')
_LAG = re.compile(r'lag=(?P<lag>\d+|-)')
_FLUSH_ROWS = re.compile(
  r'落库 (?P<rows>\d+) 行（设备×时刻）'
)
_FLUSH_SECS = re.compile(r'用时 (?P<sec>[\d.]+)s')
_MISSING = re.compile(r'档案缺失=(?P<n>\d+)')
_MERGE_FAIL = re.compile(r'合并失败=(?P<n>\d+)')
_REMAP = re.compile(r'子表换名=(?P<n>\d+)')
_FAIL_DEV = re.compile(r'写失败设备=(?P<n>\d+)')

# 失败原文：WARNING/ERROR 行，或这些明确失败句子。进度行里的累计计数不算错误。
_FAIL_TYPES: tuple[tuple[re.Pattern[str], str], ...] = (
  (re.compile(r'写 TDengine 失败'), '写库失败'),
  (re.compile(r'写库失败'), '写库失败'),
  (re.compile(r'消费中断'), '消费中断'),
  (re.compile(r'连续失败 \d+ 次'), '消费重连'),
  (re.compile(r'消费错误'), '消费错误'),
  (re.compile(r'提交位移失败'), '提交位移失败'),
  (re.compile(r'写入失败（跳过该设备'), '设备写入失败'),
  (re.compile(r'合并写入失败'), '合并写入失败'),
  (re.compile(r'整包解析失败'), '解析失败'),
  (re.compile(r'解析失败已入 DLQ'), '解析失败'),
  (re.compile(r'接近 TDengine 单表上限'), '列数接近上限'),
  (re.compile(r'子进程 \d+ 异常退出'), '进程异常'),
  (re.compile(r'建表失败|建库建表失败'), '建表失败'),
  (re.compile(r'Traceback'), '异常堆栈'),
  (re.compile(r'timed out|Timeout|超时'), '超时'),
)

# 行速 / flush / lag 趋势 / 错误 的健康阈值（与页面口径一致）
_ROW_RATE_OK = 35000
_ROW_RATE_WATCH = 30000
_FLUSH_MEDIAN_OK = 20.0
_FLUSH_MEDIAN_WATCH = 40.0
_FLUSH_MAX_OK = 100.0


def parse_dcim_ingest(text: str, service: ServiceConfig, defaults: Defaults) -> dict[str, Any]:
  window = defaults.window_seconds
  lag_samples: dict[tuple[str, int], list[tuple[datetime, int]]] = {}
  counters: dict[tuple[str, int], dict[str, int]] = {}
  flushes: list[dict[str, Any]] = []
  errors: list[dict[str, Any]] = []
  row_sum = 0
  text_max = defaults.error_text_max_chars

  for raw_line in text.splitlines():
    line = raw_line.rstrip('\n')
    if not line:
      continue
    ts = _parse_ts(line, defaults.log_timezone)
    label = _REAL_LABEL.search(line)
    fail = _classify_failure(line)
    if fail:
      thread = _thread_name(label) or _generic_thread(line)
      park = label.group('park') if label else (thread.split('/')[0] if thread else '')
      errors.append({
        'time': _fmt_beijing(ts),
        'service': service.id,
        'thread': thread,
        'park': park,
        'level': fail['level'],
        'type': fail['type'],
        'text': _clip(_message_tail(line), text_max),
      })

    if not label:
      continue

    park = label.group('park')
    idx = int(label.group('idx'))
    rest = line[label.end():]

    lag_m = _LAG.search(rest)
    if lag_m and '落库' not in rest:
      lag_s = lag_m.group('lag')
      if ts is not None:
        counters[(park, idx)] = {
          'missing': _counter(rest, _MISSING),
          'merge_fail': _counter(rest, _MERGE_FAIL),
          'remap': _counter(rest, _REMAP),
          'fail_dev': _counter(rest, _FAIL_DEV),
        }
      if lag_s != '-' and ts is not None:
        lag_samples.setdefault((park, idx), []).append((ts, int(lag_s)))
      continue

    rows_m = _FLUSH_ROWS.search(rest)
    if rows_m:
      rows = int(rows_m.group('rows'))
      row_sum += rows
      sec_m = _FLUSH_SECS.search(rest)
      duration = float(sec_m.group('sec')) if sec_m else None
      flushes.append({
        'time': _fmt_beijing(ts),
        'park': park,
        'thread': f'{park}/real#{idx}',
        'rows': rows,
        'duration_s': duration,
      })

  park_rows = _park_lag_table(lag_samples, counters)
  durations = [f['duration_s'] for f in flushes if f['duration_s'] is not None]
  row_rate = round(row_sum / window, 1) if window else 0.0
  flush_median = round(statistics.median(durations), 2) if durations else None
  flush_max = round(max(durations), 2) if durations else None
  lag_trend = sum(r['trend'] for r in park_rows)
  error_count = len(errors)

  cards = [
    _card('row_rate', '行速', row_rate, '行/秒', _status_row_rate(row_rate),
          f'窗口 {window}s 内 real 落库行合计 ÷ 窗口秒数'),
    _card('flush_median', 'flush 中位数', flush_median, '秒',
          _status_flush_median(flush_median), 'real 落库「用时」中位数'),
    _card('flush_max', 'flush 最大值', flush_max, '秒',
          _status_flush_max(flush_max), 'real 落库「用时」最大值'),
    _card('lag_trend', 'lag 趋势', lag_trend, '',
          'ok' if lag_trend <= 0 else 'warn',
          '各 real 线程窗口末 lag − 窗口初 lag 后求和，≤0 为消化中'),
    _card('error_count', '错误数', error_count, '',
          'ok' if error_count == 0 else 'warn',
          '窗口内失败原文条数；页面日志统计另读近 30 天按日入库记录'),
  ]

  status = _worst(c['status'] for c in cards)
  if not lag_samples and not flushes:
    status = 'error'

  flushes_sorted = sorted(flushes, key=lambda x: x['time'] or '', reverse=True)
  errors_sorted = sorted(errors, key=lambda x: x['time'] or '', reverse=True)

  return {
    'status': status,
    'cards': cards,
    'tables': [
      {
        'key': 'park_lag',
        'title': '各园区 real lag',
        'columns': [
          {'key': 'park', 'label': '园区'},
          {'key': 'lag', 'label': 'lag 合计'},
          {'key': 'threads', 'label': '线程数'},
          {'key': 'trend', 'label': '趋势'},
          {'key': 'missing', 'label': '档案缺失'},
          {'key': 'merge_fail', 'label': '合并失败'},
          {'key': 'remap', 'label': '子表换名'},
        ],
        'rows': park_rows,
      },
    ],
    'lists': [
      {
        'key': 'flushes',
        'title': '最近 flush 用时',
        'items': flushes_sorted[:40],
      },
      {
        'key': 'errors',
        'title': '错误列表',
        'items': errors_sorted[:50],
      },
    ],
    'summary': {
      'row_sum': row_sum,
      'row_rate': row_rate,
      'flush_median': flush_median,
      'flush_max': flush_max,
      'flush_count': len(flushes),
      'lag_trend': lag_trend,
      'lag_total': sum(r['lag'] for r in park_rows),
      'error_count': error_count,
      'parks': len(park_rows),
      'missing_total': sum(int(r.get('missing') or 0) for r in park_rows),
      'merge_fail_total': sum(int(r.get('merge_fail') or 0) for r in park_rows),
      'remap_total': sum(int(r.get('remap') or 0) for r in park_rows),
    },
  }


def _classify_failure(line: str) -> dict[str, str] | None:
  # 进度行带累计计数，不是失败原文
  if _REAL_LABEL.search(line) and 'lag=' in line and '落库' not in line:
    return None
  if '设备档案暂缺' in line:
    return None
  level_m = _LEVEL.search(line)
  fail_type = ''
  for pat, name in _FAIL_TYPES:
    if pat.search(line):
      fail_type = name
      break
  if not fail_type and not level_m and 'Traceback' not in line:
    return None
  if not fail_type:
    fail_type = '其它告警' if (level_m and level_m.group('level') == 'WARNING') else '其它错误'
  if 'Traceback' in line:
    level = 'error'
  elif level_m:
    level = 'error' if level_m.group('level') == 'ERROR' else 'warning'
  else:
    level = 'warning'
  return {'level': level, 'type': fail_type}


def _park_lag_table(
  lag_samples: dict[tuple[str, int], list[tuple[datetime, int]]],
  counters: dict[tuple[str, int], dict[str, int]],
) -> list[dict[str, Any]]:
  parks: dict[str, dict[str, Any]] = {}
  keys = set(lag_samples) | set(counters)
  for park, idx in keys:
    samples = sorted(lag_samples.get((park, idx), []), key=lambda x: x[0])
    latest = samples[-1][1] if samples else 0
    trend = samples[-1][1] - samples[0][1] if len(samples) >= 2 else 0
    slot = parks.setdefault(park, {
      'park': park, 'lag': 0, 'threads': 0, 'trend': 0,
      'missing': 0, 'merge_fail': 0, 'remap': 0, 'fail_dev': 0,
    })
    if samples:
      slot['lag'] += latest
      slot['threads'] += 1
      slot['trend'] += trend
    cnt = counters.get((park, idx)) or {}
    slot['missing'] += int(cnt.get('missing') or 0)
    slot['merge_fail'] += int(cnt.get('merge_fail') or 0)
    slot['remap'] += int(cnt.get('remap') or 0)
    slot['fail_dev'] += int(cnt.get('fail_dev') or 0)
  rows = [r for r in parks.values() if r['threads'] or r['missing'] or r['merge_fail'] or r['remap']]
  rows.sort(key=lambda r: (-r['lag'], r['park']))
  return rows


def _counter(text: str, pat: re.Pattern[str]) -> int:
  m = pat.search(text)
  return int(m.group('n')) if m else 0


def _parse_ts(line: str, log_timezone: str) -> datetime | None:
  m = _DOCKER_TS.match(line)
  if m:
    raw = m.group('ts').replace('Z', '+00:00')
    try:
      return datetime.fromisoformat(raw)
    except ValueError:
      return None
  m = _PY_TS.search(line)
  if not m:
    return None
  try:
    dt = datetime.strptime(m.group('ts'), '%Y-%m-%d %H:%M:%S')
  except ValueError:
    return None
  if (log_timezone or 'UTC').upper() == 'UTC':
    return dt.replace(tzinfo=timezone.utc)
  return dt.replace(tzinfo=timezone.utc)


def _fmt_beijing(ts: datetime | None) -> str:
  if ts is None:
    return ''
  if ts.tzinfo is None:
    ts = ts.replace(tzinfo=timezone.utc)
  return ts.astimezone(_BEIJING).strftime('%Y-%m-%d %H:%M:%S')


def _thread_name(label: re.Match[str] | None) -> str:
  if not label:
    return ''
  return f"{label.group('park')}/real#{label.group('idx')}"


def _generic_thread(line: str) -> str:
  m = _THREAD_LABEL.search(line)
  return m.group('thread') if m else ''


def _message_tail(line: str) -> str:
  if 'Traceback' in line:
    return 'Traceback（堆栈已省略，详见同时段失败原文）'
  if ' | ' in line:
    return line.split(' | ')[-1].strip()
  m = _DOCKER_TS.match(line)
  return line[m.end():].strip() if m else line.strip()


def _clip(text: str, limit: int) -> str:
  text = (text or '').strip()
  if len(text) <= limit:
    return text
  return text[: max(0, limit - 1)] + '…'


def _card(key: str, label: str, value: Any, unit: str, status: str, hint: str) -> dict[str, Any]:
  return {
    'key': key, 'label': label, 'value': value, 'unit': unit,
    'status': status, 'hint': hint,
  }


def _status_row_rate(value: float) -> str:
  if value >= _ROW_RATE_OK:
    return 'ok'
  if value >= _ROW_RATE_WATCH:
    return 'watch'
  return 'warn'


def _status_flush_median(value: float | None) -> str:
  if value is None:
    return 'watch'
  if value < _FLUSH_MEDIAN_OK:
    return 'ok'
  if value <= _FLUSH_MEDIAN_WATCH:
    return 'watch'
  return 'warn'


def _status_flush_max(value: float | None) -> str:
  if value is None:
    return 'watch'
  return 'ok' if value < _FLUSH_MAX_OK else 'warn'


def _worst(statuses) -> str:
  order = {'ok': 0, 'watch': 1, 'warn': 2, 'error': 3}
  worst = 'ok'
  for s in statuses:
    if order.get(s, 0) > order.get(worst, 0):
      worst = s
  return worst
