"""解析 Prometheus HTTP API 的即时值与区间序列。"""
from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from typing import Any

_BEIJING = timezone(timedelta(hours=8))

INSTANT_QUERIES = {
  'up': 'up{job="vllm"}',
  'waiting': 'vllm:num_requests_waiting',
  'running': 'vllm:num_requests_running',
  'kv': 'vllm:kv_cache_usage_perc',
  'ttft_p95': 'histogram_quantile(0.95, sum by (le) (rate(vllm:time_to_first_token_seconds_bucket[15m])))',
  'e2e_p95': 'histogram_quantile(0.95, sum by (le) (rate(vllm:e2e_request_latency_seconds_bucket[15m])))',
}

RANGE_QUERIES = dict(INSTANT_QUERIES)

CHARTS = (
  {'key': 'up', 'label': '可用性', 'unit': '', 'color': '#2563eb'},
  {'key': 'waiting', 'label': '排队中', 'unit': '', 'color': '#d97706'},
  {'key': 'running', 'label': '运行中', 'unit': '', 'color': '#059669'},
  {'key': 'kv', 'label': 'KV Cache', 'unit': '%', 'color': '#7c3aed'},
  {'key': 'ttft_p95', 'label': 'TTFT P95', 'unit': 's', 'color': '#dc2626'},
  {'key': 'e2e_p95', 'label': '端到端 P95', 'unit': 's', 'color': '#0891b2'},
)


def parse_instant(text: str) -> float | None:
  payload = _loads(text)
  result = ((payload.get('data') or {}).get('result')) or []
  if not result:
    return None
  raw = ((result[0] or {}).get('value') or [None, None])[1]
  return _to_float(raw)


def parse_range(text: str, *, as_percent: bool = False) -> list[dict[str, Any]]:
  payload = _loads(text)
  result = ((payload.get('data') or {}).get('result')) or []
  if not result:
    return []
  points = []
  for pair in (result[0] or {}).get('values') or []:
    if not isinstance(pair, (list, tuple)) or len(pair) < 2:
      continue
    value = _to_float(pair[1])
    if value is None:
      continue
    if as_percent:
      value = value * 100
    ts = datetime.fromtimestamp(float(pair[0]), tz=timezone.utc).astimezone(_BEIJING)
    points.append({
      't': ts.strftime('%m-%d %H:%M'),
      'ts': ts.strftime('%Y-%m-%d %H:%M:%S'),
      'v': round(value, 4),
    })
  return points


def build_cards(values: dict[str, float | None]) -> tuple[list[dict[str, Any]], str]:
  up = values.get('up')
  waiting = values.get('waiting')
  running = values.get('running')
  kv = values.get('kv')
  ttft = values.get('ttft_p95')
  e2e = values.get('e2e_p95')
  kv_pct = None if kv is None else kv * 100

  cards = [
    _card('up', '可用性', '正常' if up == 1 else ('不可用' if up == 0 else '—'), '',
          'ok' if up == 1 else ('error' if up == 0 else 'unknown'),
          'Prometheus 能否抓到 vLLM /metrics'),
    _card('waiting', '排队中', _num(waiting, 0), '',
          'watch' if (waiting or 0) > 0 else ('ok' if waiting is not None else 'unknown'),
          '等待中的请求数，大于 0 即开始排队'),
    _card('running', '运行中', _num(running, 0), '',
          'ok' if running is not None else 'unknown',
          '正在生成的请求数'),
    _card('kv', 'KV Cache', _num(kv_pct, 1), '%',
          _kv_status(kv_pct),
          '上下文缓存占用'),
    _card('ttft_p95', 'TTFT P95', _num(ttft, 2), 's',
          _latency_status(ttft, 5, 10),
          '首 token 延迟 P95'),
    _card('e2e_p95', '端到端 P95', _num(e2e, 2), 's',
          _latency_status(e2e, 30, 60),
          '整次请求结束延迟 P95'),
  ]
  return cards, _worst(c['status'] for c in cards)


def _loads(text: str) -> dict[str, Any]:
  raw = (text or '').strip()
  if not raw:
    raise ValueError('Prometheus 返回空')
  data = json.loads(raw)
  if not isinstance(data, dict) or data.get('status') != 'success':
    raise ValueError(f'Prometheus 查询失败: {raw[:200]}')
  return data


def _to_float(raw: Any) -> float | None:
  if raw is None:
    return None
  try:
    value = float(raw)
  except (TypeError, ValueError):
    return None
  if math.isnan(value) or math.isinf(value):
    return None
  return value


def _num(value: float | None, digits: int) -> str | float | int:
  if value is None:
    return '—'
  if digits <= 0:
    return int(round(value))
  return round(value, digits)


def _kv_status(pct: float | None) -> str:
  if pct is None:
    return 'unknown'
  if pct >= 95:
    return 'warn'
  if pct >= 80:
    return 'watch'
  return 'ok'


def _latency_status(value: float | None, watch: float, warn: float) -> str:
  if value is None:
    return 'unknown'
  if value >= warn:
    return 'warn'
  if value >= watch:
    return 'watch'
  return 'ok'


def _card(key: str, label: str, value: Any, unit: str, status: str, hint: str) -> dict[str, Any]:
  return {
    'key': key, 'label': label, 'value': value, 'unit': unit,
    'status': status, 'hint': hint,
  }


def _worst(statuses) -> str:
  order = {'ok': 0, 'unknown': 1, 'watch': 2, 'warn': 3, 'error': 4}
  worst = 'ok'
  for status in statuses:
    if order.get(status, 0) > order.get(worst, 0):
      worst = status
  return worst
