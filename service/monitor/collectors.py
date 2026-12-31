"""按 collector 类型取原始数据。新服务加类型即可，不必复制页面逻辑。"""
from __future__ import annotations

import shlex
import time
from typing import Any
from urllib.parse import urlparse

import httpx

from service.monitor.executor import CollectError, resolve_collect_mode, run_collect
from service.monitor.parsers import parse_payload
from service.monitor.parsers.qwen import LOG_FILTER, parse_qwen_logs
from service.monitor.parsers.rag_deps import LOG_FILTER as RAG_LOG_FILTER
from service.monitor.parsers.rag_deps import parse_rag_logs
from service.monitor.prometheus import (
  CHARTS, INSTANT_QUERIES, RANGE_QUERIES, build_cards, parse_instant, parse_range,
)
from service.monitor.settings import MonitorConfig, ServiceConfig

# 远端先滤掉 httpx 访问日志，只留 real 指标行和 WARNING/ERROR/失败原文
_DOCKER_LOG_FILTER = (
  r'/real#|WARNING|ERROR|Traceback|写 TDengine 失败|写库失败|消费中断|'
  r'连续失败|消费错误|提交位移失败|写入失败|合并写入失败|整包解析失败|'
  r'解析失败已入 DLQ|接近 TDengine|异常退出|建表失败|timed out'
)


def collect_service(
  cfg: MonitorConfig, service: ServiceConfig, *, kpi_only: bool = False,
) -> dict[str, Any]:
  mode = resolve_collect_mode(cfg, service)
  try:
    if service.collector == 'docker_logs':
      payload = _collect_docker_logs(cfg, service)
    elif service.collector == 'qwen':
      payload = _collect_qwen_kpi(cfg, service) if kpi_only else _collect_qwen(cfg, service)
    elif service.collector == 'http_health':
      payload = _collect_http_health(service)
    elif service.collector == 'docker_inspect':
      payload = _collect_docker_inspect(cfg, service)
    elif service.collector == 'rag_deps':
      payload = _collect_rag_deps(cfg, service)
    else:
      raise CollectError(f'未登记的 collector: {service.collector}')
  except CollectError as e:
    return _error_snapshot(service, mode, str(e), kpi_only=kpi_only)
  except Exception as e:  # noqa: BLE001 —— 采集失败要回到页面，不能把接口打成 500
    return _error_snapshot(service, mode, f'{type(e).__name__}: {e}', kpi_only=kpi_only)

  payload['collect_mode'] = mode
  payload['service'] = {'id': service.id, 'name': service.name, 'collector': service.collector}
  payload['error'] = None
  return payload


def _collect_docker_logs(cfg: MonitorConfig, service: ServiceConfig) -> dict[str, Any]:
  if not service.container:
    raise CollectError(f'{service.id} 未配置 container')
  window = cfg.defaults.window_seconds
  argv = ['docker', 'logs', service.container, '--since', f'{window}s', '--timestamps']
  text = run_collect(
    cfg, service, argv,
    merge_stderr=service.docker_logs_stderr,
    remote_filter=_DOCKER_LOG_FILTER,
  )
  parsed = parse_payload(text, service, cfg.defaults)
  parsed['window_seconds'] = window
  parsed['log_lines'] = len([ln for ln in text.splitlines() if ln.strip()])
  return parsed


def _collect_qwen(cfg: MonitorConfig, service: ServiceConfig) -> dict[str, Any]:
  if not service.container:
    raise CollectError(f'{service.id} 未配置 container')
  prom_url = resolve_prometheus_url(cfg, service)
  stream_hours = int(service.extra.get('stream_hours') or 24)
  chart_days = int(service.extra.get('chart_days') or 3)
  chart_step = int(service.extra.get('chart_step_seconds') or 300)
  if stream_hours < 1 or stream_hours > 72:
    raise CollectError('stream_hours 需在 1~72')
  if chart_days < 1 or chart_days > 7:
    raise CollectError('chart_days 需在 1~7')
  if chart_step < 60 or chart_step > 3600:
    raise CollectError('chart_step_seconds 需在 60~3600')

  script = _qwen_bundle_script(
    container=service.container,
    stream_hours=stream_hours,
    prometheus_url=prom_url,
    chart_days=chart_days,
    chart_step=chart_step,
    merge_stderr=service.docker_logs_stderr,
  )
  text = run_collect(cfg, service, ['bash', '-lc', script], merge_stderr=False)
  sections = _split_qwen_bundle(text)
  parsed = parse_qwen_logs(sections.get('logs') or '', service, cfg.defaults)

  values: dict[str, float | None] = {}
  charts: list[dict[str, Any]] = []
  for key, query in INSTANT_QUERIES.items():
    values[key] = parse_instant(sections.get(f'instant_{key}') or '')
  cards, card_status = build_cards(values)
  for spec in CHARTS:
    key = spec['key']
    points = parse_range(
      sections.get(f'range_{key}') or '',
      as_percent=(key == 'kv'),
    )
    charts.append({**spec, 'points': points})

  status = card_status
  if parsed['errors'] and status == 'ok':
    status = 'warn'
  if values.get('up') == 0:
    status = 'error'

  return {
    'status': status,
    'cards': cards,
    'tables': [],
    'charts': charts,
    'lists': [
      {'key': 'stream_platform', 'title': '平台调用', 'items': parsed['stream_platform']},
      {'key': 'stream_gateway', 'title': '网关调用', 'items': parsed['stream_gateway']},
      {'key': 'errors', 'title': '日志统计', 'items': parsed['errors']},
    ],
    'summary': {
      **parsed['summary'],
      'up': values.get('up'),
      'waiting': values.get('waiting'),
      'running': values.get('running'),
      'stream_hours': stream_hours,
      'chart_days': chart_days,
    },
    'window_seconds': stream_hours * 3600,
    'log_lines': parsed['log_lines'],
    'kpi_only': False,
  }


def _collect_qwen_kpi(cfg: MonitorConfig, service: ServiceConfig) -> dict[str, Any]:
  prom_url = resolve_prometheus_url(cfg, service)
  script = _qwen_kpi_script(prom_url)
  text = run_collect(cfg, service, ['bash', '-lc', script], merge_stderr=False)
  sections = _split_qwen_bundle(text, kpi_only=True)
  values: dict[str, float | None] = {}
  for key in INSTANT_QUERIES:
    values[key] = parse_instant(sections.get(f'instant_{key}') or '')
  cards, card_status = build_cards(values)
  status = 'error' if values.get('up') == 0 else card_status
  return {
    'status': status,
    'cards': cards,
    'summary': {
      'up': values.get('up'),
      'waiting': values.get('waiting'),
      'running': values.get('running'),
    },
    'kpi_only': True,
  }


def resolve_prometheus_url(cfg: MonitorConfig, service: ServiceConfig) -> str:
  mode = resolve_collect_mode(cfg, service)
  if mode == 'local':
    url = str(
      service.extra.get('prometheus_url_local')
      or service.extra.get('prometheus_url')
      or ''
    ).strip().rstrip('/')
  else:
    url = str(service.extra.get('prometheus_url') or '').strip().rstrip('/')
  _assert_prometheus_url(url)
  return url


def _assert_prometheus_url(url: str) -> None:
  parsed = urlparse(url)
  host = (parsed.hostname or '').lower()
  allowed = {'127.0.0.1', 'localhost', 'rz-prometheus', 'prometheus'}
  if parsed.scheme != 'http' or host not in allowed:
    raise CollectError(
      'prometheus_url 只能是 http://127.0.0.1、localhost、rz-prometheus 或 prometheus'
    )


def _qwen_kpi_script(prometheus_url: str) -> str:
  lines = ['set -o pipefail']
  for key, query in INSTANT_QUERIES.items():
    lines.append(f"echo '__QWEN_INSTANT_{key}__'")
    lines.append(_curl_prom(prometheus_url, '/api/v1/query', {'query': query}))
    lines.append('echo')
  return '\n'.join(lines)


def _qwen_bundle_script(
  *,
  container: str,
  stream_hours: int,
  prometheus_url: str,
  chart_days: int,
  chart_step: int,
  merge_stderr: bool,
) -> str:
  logs = f'docker logs {shlex.quote(container)} --since {int(stream_hours)}h --timestamps'
  if merge_stderr:
    logs = f'{logs} 2>&1'
  grep = f'grep -E {shlex.quote(LOG_FILTER)}'
  end = int(time.time())
  start = end - int(chart_days) * 86400
  lines = [
    'set -o pipefail',
    "echo '__QWEN_LOGS__'",
    f'{logs} | {grep}; st=$?; [ $st -eq 0 ] || [ $st -eq 1 ]',
  ]
  for key, query in INSTANT_QUERIES.items():
    lines.append(f"echo '__QWEN_INSTANT_{key}__'")
    lines.append(_curl_prom(prometheus_url, '/api/v1/query', {'query': query}))
    lines.append('echo')
  for key, query in RANGE_QUERIES.items():
    lines.append(f"echo '__QWEN_RANGE_{key}__'")
    lines.append(_curl_prom(prometheus_url, '/api/v1/query_range', {
      'query': query, 'start': str(start), 'end': str(end), 'step': str(chart_step),
    }))
    lines.append('echo')
  return '\n'.join(lines)


def _curl_prom(base: str, path: str, params: dict[str, str]) -> str:
  parts = [
    'curl', '-sS', '--max-time', '12', '-G', shlex.quote(base + path),
  ]
  for key, value in params.items():
    parts.extend(['--data-urlencode', shlex.quote(f'{key}={value}')])
  return ' '.join(parts)


def _split_qwen_bundle(text: str, *, kpi_only: bool = False) -> dict[str, str]:
  markers: dict[str, str] = {}
  if not kpi_only:
    markers['__QWEN_LOGS__'] = 'logs'
  for key in INSTANT_QUERIES:
    markers[f'__QWEN_INSTANT_{key}__'] = f'instant_{key}'
  if not kpi_only:
    for key in RANGE_QUERIES:
      markers[f'__QWEN_RANGE_{key}__'] = f'range_{key}'
  current = ''
  buckets: dict[str, list[str]] = {name: [] for name in markers.values()}
  for line in (text or '').splitlines():
    name = markers.get(line.strip())
    if name:
      current = name
      continue
    if current:
      buckets[current].append(line)
  missing = [name for name, rows in buckets.items() if name != 'logs' and not ''.join(rows).strip()]
  if missing:
    raise CollectError('Prometheus 返回不完整: ' + ', '.join(missing[:6]))
  return {name: '\n'.join(rows).strip() for name, rows in buckets.items()}


_RAG_PROBES = (
  ('embedding', 'embedding_probe'),
  ('reranker', 'reranker_probe'),
  ('mineru', 'mineru_probe'),
)


def _collect_rag_deps(cfg: MonitorConfig, service: ServiceConfig) -> dict[str, Any]:
  if not service.container:
    raise CollectError(f'{service.id} 未配置 container')
  stream_hours = int(service.extra.get('stream_hours') or 24)
  if stream_hours < 1 or stream_hours > 72:
    raise CollectError('stream_hours 需在 1~72')
  probes = {name: _assert_probe_url(str(service.extra.get(key) or '')) for name, key in _RAG_PROBES}
  slot_key = str(service.extra.get('mineru_slot_key') or '').strip()
  if not slot_key:
    raise CollectError(f'{service.id} 未配置 mineru_slot_key')
  limit = int(service.extra.get('mineru_concurrency') or 3)

  script = _rag_bundle_script(
    container=service.container,
    stream_hours=stream_hours,
    probes=probes,
    slot_key=slot_key,
    merge_stderr=service.docker_logs_stderr,
  )
  text = run_collect(cfg, service, ['bash', '-lc', script], merge_stderr=False)
  sections = _split_rag_bundle(text)
  parsed = parse_rag_logs(sections.get('logs') or '', service, cfg.defaults)

  probe_up = {name: _probe_up(sections.get(f'probe_{name}') or '') for name, _ in _RAG_PROBES}
  slots = _parse_slot(sections.get('slot') or '')
  cards, status = _rag_cards(parsed['summary'], probe_up, slots, limit)
  if parsed['errors'] and status == 'ok':
    status = 'warn'

  return {
    'status': status,
    'cards': cards,
    'tables': [],
    'charts': [],
    'lists': [
      {'key': 'stream_embedding', 'title': 'Embedding', 'items': parsed['stream_embedding']},
      {'key': 'stream_reranker', 'title': 'Reranker', 'items': parsed['stream_reranker']},
      {'key': 'stream_mineru', 'title': 'MinerU', 'items': parsed['stream_mineru']},
      {'key': 'errors', 'title': '日志统计', 'items': parsed['errors']},
    ],
    'summary': {
      **parsed['summary'],
      'embedding_up': probe_up['embedding'],
      'reranker_up': probe_up['reranker'],
      'mineru_up': probe_up['mineru'],
      'mineru_slots': slots,
      'mineru_concurrency': limit,
      'stream_hours': stream_hours,
    },
    'window_seconds': stream_hours * 3600,
    'log_lines': parsed['log_lines'],
  }


def _assert_probe_url(url: str) -> str:
  parsed = urlparse(url)
  host = (parsed.hostname or '').strip()
  port = parsed.port
  if parsed.scheme != 'http' or not host or parsed.username or parsed.password:
    raise CollectError('探活地址必须是不含账号的 http URL')
  if port in (18116, 2375):
    raise CollectError('探活地址不能使用 18116 或 2375 端口')
  return url.rstrip() if url.endswith('/') else url


def _rag_bundle_script(
  *,
  container: str,
  stream_hours: int,
  probes: dict[str, str],
  slot_key: str,
  merge_stderr: bool,
) -> str:
  logs = f'docker logs {shlex.quote(container)} --since {int(stream_hours)}h --timestamps'
  if merge_stderr:
    logs = f'{logs} 2>&1'
  grep = f'grep -E {shlex.quote(RAG_LOG_FILTER)}'
  slot_py = (
    'from config.redis_conn import redis_manager; '
    f'v=redis_manager.client.get(redis_manager.key({slot_key!r})); '
    'print(0 if v is None else v)'
  )
  lines = [
    'set -o pipefail',
    "echo '__RAG_LOGS__'",
    f'{logs} | {grep}; st=$?; [ $st -eq 0 ] || [ $st -eq 1 ]',
  ]
  for name, _ in _RAG_PROBES:
    lines.append(f"echo '__RAG_PROBE_{name}__'")
    lines.append(
      "code=$(curl -sS -o /dev/null --max-time 5 -w '%{http_code}' "
      f'{shlex.quote(probes[name])}); echo "${{code:-000}}"'
    )
  lines.append("echo '__RAG_SLOT__'")
  lines.append(
    f'docker exec {shlex.quote(container)} python -c {shlex.quote(slot_py)} || echo unknown'
  )
  return '\n'.join(lines)


def _split_rag_bundle(text: str) -> dict[str, str]:
  markers = {
    '__RAG_LOGS__': 'logs',
    '__RAG_PROBE_embedding__': 'probe_embedding',
    '__RAG_PROBE_reranker__': 'probe_reranker',
    '__RAG_PROBE_mineru__': 'probe_mineru',
    '__RAG_SLOT__': 'slot',
  }
  current = ''
  buckets: dict[str, list[str]] = {name: [] for name in markers.values()}
  for line in (text or '').splitlines():
    name = markers.get(line.strip())
    if name:
      current = name
      continue
    if current:
      buckets[current].append(line)
  missing = [
    name for name in ('probe_embedding', 'probe_reranker', 'probe_mineru')
    if not ''.join(buckets[name]).strip()
  ]
  if missing:
    raise CollectError('探活返回不完整: ' + ', '.join(missing))
  return {name: '\n'.join(rows).strip() for name, rows in buckets.items()}


def _probe_up(text: str) -> bool:
  raw = (text or '').strip().splitlines()
  code = (raw[-1] if raw else '').strip()
  return code.isdigit() and 200 <= int(code) < 400


def _parse_slot(text: str) -> int | None:
  raw = (text or '').strip().splitlines()
  if not raw:
    return None
  value = raw[-1].strip()
  if value.lstrip('-').isdigit():
    return max(0, int(value))
  return None


def _rag_cards(
  summary: dict[str, Any],
  probe_up: dict[str, bool],
  slots: int | None,
  limit: int,
) -> tuple[list[dict[str, Any]], str]:
  def up_card(key: str, label: str, up: bool) -> dict[str, Any]:
    return {
      'key': key, 'label': label, 'value': '正常' if up else '断开',
      'unit': '', 'status': 'ok' if up else 'error',
      'hint': '目标机探活' if up else '探活失败',
    }

  embed_fail = int(summary.get('embedding_fail') or 0)
  rerank_fail = int(summary.get('reranker_fail') or 0)
  mineru_fail = int(summary.get('mineru_fail') or 0)
  mineru_degrade = int(summary.get('mineru_degrade') or 0)
  avg_s = summary.get('embedding_avg_s')
  p95_s = summary.get('embedding_p95_s')
  slot_status = 'unknown'
  if slots is not None:
    slot_status = 'watch' if slots >= limit else 'ok'
  cards = [
    up_card('embedding_up', 'Embedding 通断', probe_up['embedding']),
    {
      'key': 'embedding_fail', 'label': 'Embedding 失败', 'value': embed_fail,
      'unit': '', 'status': 'warn' if embed_fail else 'ok', 'hint': '近 24 小时',
    },
    {
      'key': 'embedding_avg', 'label': 'Embedding 平均耗时',
      'value': avg_s if avg_s is not None else '—',
      'unit': 's' if avg_s is not None else '',
      'status': 'ok' if avg_s is not None else 'unknown', 'hint': '近 24 小时成功调用',
    },
    {
      'key': 'embedding_p95', 'label': 'Embedding P95 耗时',
      'value': p95_s if p95_s is not None else '—',
      'unit': 's' if p95_s is not None else '',
      'status': 'ok' if p95_s is not None else 'unknown', 'hint': '近 24 小时成功调用',
    },
    up_card('reranker_up', 'Reranker 通断', probe_up['reranker']),
    {
      'key': 'reranker_fail', 'label': 'Reranker 失败/降级', 'value': rerank_fail,
      'unit': '', 'status': 'warn' if rerank_fail else 'ok', 'hint': '近 24 小时',
    },
    up_card('mineru_up', 'MinerU 通断', probe_up['mineru']),
    {
      'key': 'mineru_fail', 'label': 'MinerU 失败', 'value': mineru_fail,
      'unit': '', 'status': 'warn' if mineru_fail else 'ok', 'hint': '近 24 小时并发闸',
    },
    {
      'key': 'mineru_degrade', 'label': 'MinerU 降级', 'value': mineru_degrade,
      'unit': '', 'status': 'warn' if mineru_degrade else 'ok', 'hint': '近 24 小时',
    },
    {
      'key': 'mineru_slots', 'label': 'MinerU 并发',
      'value': f'{slots} / {limit}' if slots is not None else '—',
      'unit': '', 'status': slot_status,
      'hint': '当前占用 / 上限' if slots is not None else '未能读取并发槽位',
    },
  ]
  status = 'ok'
  if not all(probe_up.values()):
    status = 'error'
  elif embed_fail or rerank_fail or mineru_fail or mineru_degrade:
    status = 'warn'
  elif slot_status == 'watch':
    status = 'watch'
  return cards, status


def _collect_http_health(service: ServiceConfig) -> dict[str, Any]:
  if not service.url:
    raise CollectError(f'{service.id} 未配置 url')
  try:
    resp = httpx.get(service.url, timeout=8.0)
  except httpx.HTTPError as e:
    raise CollectError(f'HTTP 健康检查失败: {e}') from e
  ok = 200 <= resp.status_code < 300
  return {
    'status': 'ok' if ok else 'warn',
    'cards': [{
      'key': 'http_status', 'label': 'HTTP 状态', 'value': resp.status_code,
      'unit': '', 'status': 'ok' if ok else 'warn', 'hint': service.url,
    }],
    'tables': [],
    'lists': [],
    'summary': {'status_code': resp.status_code},
    'window_seconds': None,
    'log_lines': 0,
  }


def _collect_docker_inspect(cfg: MonitorConfig, service: ServiceConfig) -> dict[str, Any]:
  if not service.container:
    raise CollectError(f'{service.id} 未配置 container')
  argv = ['docker', 'inspect', '-f', '{{.State.Status}} {{.State.Health.Status}}', service.container]
  text = run_collect(cfg, service, argv, merge_stderr=True).strip()
  running = text.startswith('running')
  return {
    'status': 'ok' if running else 'warn',
    'cards': [{
      'key': 'container_state', 'label': '容器状态', 'value': text or 'unknown',
      'unit': '', 'status': 'ok' if running else 'warn', 'hint': service.container,
    }],
    'tables': [],
    'lists': [],
    'summary': {'inspect': text},
    'window_seconds': None,
    'log_lines': 0,
  }


def _error_snapshot(
  service: ServiceConfig, mode: str, message: str, *, kpi_only: bool = False,
) -> dict[str, Any]:
  return {
    'status': 'error',
    'collect_mode': mode,
    'service': {'id': service.id, 'name': service.name, 'collector': service.collector},
    'error': message,
    'cards': [],
    'tables': [],
    'lists': [],
    'summary': {},
    'window_seconds': None,
    'log_lines': 0,
    'kpi_only': kpi_only,
  }
