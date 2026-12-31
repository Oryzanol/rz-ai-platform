"""从 rz-backend 日志解析 Embedding / Reranker / MinerU 的通断相关记录。"""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from service.monitor.settings import Defaults, ServiceConfig

_BEIJING = timezone(timedelta(hours=8))

_DOCKER_TS = re.compile(
  r'^(?P<ts>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+'
)
_PY_TS = re.compile(
  r'(?P<ts>\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2})'
)
_THREAD = re.compile(r'thread(?:_id)?=(?P<thread>\S+)')
_LOG_THREAD = re.compile(
  r'\|\s*(?:INFO|WARNING|ERROR)\s*\|\s*(?P<thread>[^|]+?)\s*\|'
)

_EMBED_OK = re.compile(
  r'model=(?P<model>\S+) embedding elapsed=(?P<elapsed>[\d.]+)s count=(?P<count>\d+)'
)
_EMBED_FAIL = re.compile(r'embedding error:')
_RERANK_FAIL = re.compile(r'Reranker 调用失败，降级为原排序')
_RERANK_SKIP = re.compile(r'RERANKER_BASE_URL 未配置，跳过精排')
_MINERU_START = re.compile(
  r'MinerU (?:Gradio|本地 API) 开始解析: (?P<name>\S+)'
)
_MINERU_OK = re.compile(
  r'MinerU (?:Gradio|本地 API) 解析完成: (?P<name>\S+)'
)
_MINERU_DEGRADE: tuple[tuple[re.Pattern[str], str], ...] = (
  (re.compile(r'MinerU 本地 Gradio 解析失败'), 'Gradio降级'),
  (re.compile(r'MinerU 本地 API 解析失败'), '本地API降级'),
  (re.compile(r'MinerU 云端 API 解析失败'), '云端降级'),
  (re.compile(r'MinerU 解析失败，降级到 pypdf'), '降级pypdf'),
)
_MINERU_FAIL: tuple[tuple[re.Pattern[str], str], ...] = (
  (re.compile(r'MinerU Gradio 并发闸不可用'), '并发闸不可用'),
  (re.compile(r'MinerU Gradio 槽位获取失败'), '槽位获取失败'),
  (re.compile(r'MinerU Gradio 槽位释放失败'), '槽位释放失败'),
)

LOG_FILTER = (
  r'embedding error:|model=.*embedding elapsed=|'
  r'Reranker 调用失败|RERANKER_BASE_URL 未配置|'
  r'MinerU Gradio 开始解析|MinerU Gradio 解析完成|'
  r'MinerU 本地 API 开始解析|MinerU 本地 API 解析完成|'
  r'MinerU 本地 Gradio 解析失败|MinerU 本地 API 解析失败|'
  r'MinerU 云端 API 解析失败|MinerU 解析失败，降级到 pypdf|'
  r'MinerU Gradio 并发闸不可用|MinerU Gradio 槽位'
)


def parse_rag_logs(text: str, service: ServiceConfig, defaults: Defaults) -> dict[str, Any]:
  streams: dict[str, list[dict[str, Any]]] = {
    'embedding': [], 'reranker': [], 'mineru': [],
  }
  errors: list[dict[str, Any]] = []
  elapsed: list[float] = []
  text_max = defaults.error_text_max_chars

  for raw in text.splitlines():
    line = raw.rstrip('\n')
    if not line:
      continue
    item = _parse_line(line, defaults, text_max)
    if item is None:
      continue
    channel = item['channel']
    streams[channel].append(item)
    if item.get('elapsed_s') is not None:
      elapsed.append(float(item['elapsed_s']))
    if item['outcome'] == 'fail':
      errors.append({
        'time': item['time'],
        'service': service.id,
        'thread': item.get('thread') or '',
        'park': '',
        'level': item.get('level') or 'error',
        'type': item.get('type') or '其它错误',
        'text': item.get('text') or '',
        'channel': channel,
      })

  for rows in streams.values():
    rows.sort(key=lambda x: x.get('time') or '', reverse=True)
  errors.sort(key=lambda x: x.get('time') or '', reverse=True)

  embed_fail = sum(1 for e in errors if e['channel'] == 'embedding')
  rerank_fail = sum(1 for e in errors if e['channel'] == 'reranker')
  mineru_fail = sum(
    1 for e in errors
    if e['channel'] == 'mineru' and e['type'] in (
      '并发闸不可用', '槽位获取失败', '槽位释放失败',
    )
  )
  mineru_degrade = sum(
    1 for e in errors
    if e['channel'] == 'mineru' and e['type'] not in (
      '并发闸不可用', '槽位获取失败', '槽位释放失败',
    )
  )
  mineru_ok = sum(1 for i in streams['mineru'] if i['outcome'] == 'ok' and i['type'] == '成功')
  return {
    'status': 'warn' if errors else 'ok',
    'stream_embedding': streams['embedding'],
    'stream_reranker': streams['reranker'],
    'stream_mineru': streams['mineru'],
    'errors': errors,
    'summary': {
      'embedding_calls': len(streams['embedding']),
      'embedding_fail': embed_fail,
      'embedding_avg_s': _avg(elapsed),
      'embedding_p95_s': _p95(elapsed),
      'reranker_fail': rerank_fail,
      'mineru_ok': mineru_ok,
      'mineru_fail': mineru_fail,
      'mineru_degrade': mineru_degrade,
      'error_count': len(errors),
    },
    'log_lines': len([ln for ln in text.splitlines() if ln.strip()]),
  }


def parse_rag_deps(text: str, service: ServiceConfig, defaults: Defaults) -> dict[str, Any]:
  """兼容 parser 入口：只解析日志文本。完整快照由 rag_deps collector 组装。"""
  parsed = parse_rag_logs(text, service, defaults)
  return {
    'status': parsed['status'],
    'cards': [],
    'tables': [],
    'charts': [],
    'lists': [
      {'key': 'stream_embedding', 'title': 'Embedding', 'items': parsed['stream_embedding']},
      {'key': 'stream_reranker', 'title': 'Reranker', 'items': parsed['stream_reranker']},
      {'key': 'stream_mineru', 'title': 'MinerU', 'items': parsed['stream_mineru']},
      {'key': 'errors', 'title': '日志统计', 'items': parsed['errors']},
    ],
    'summary': parsed['summary'],
    'log_lines': parsed['log_lines'],
  }


def _parse_line(line: str, defaults: Defaults, text_max: int) -> dict[str, Any] | None:
  ts = _parse_ts(line, defaults.log_timezone)
  time_s = _fmt_beijing(ts)
  text = _clip(_message_tail(line), text_max)
  thread = _thread_of(line)

  if _EMBED_FAIL.search(line):
    return _item(time_s, 'embedding', 'fail', 'embedding错误', 'error', thread, text)
  m = _EMBED_OK.search(line)
  if m:
    elapsed = float(m.group('elapsed'))
    detail = f"embedding · 耗时 {m.group('elapsed')}s · 条数 {m.group('count')} · {m.group('model')}"
    return _item(
      time_s, 'embedding', 'ok', '成功', 'info', thread, detail,
      elapsed_s=elapsed, count=int(m.group('count')), model=m.group('model'),
    )

  if _RERANK_FAIL.search(line):
    return _item(time_s, 'reranker', 'fail', '精排降级', 'warning', thread, text)
  if _RERANK_SKIP.search(line):
    return _item(time_s, 'reranker', 'fail', '跳过精排', 'warning', thread, text)

  for pat, fail_type in _MINERU_DEGRADE:
    if pat.search(line):
      return _item(time_s, 'mineru', 'fail', fail_type, 'warning', thread, text)
  for pat, fail_type in _MINERU_FAIL:
    if pat.search(line):
      return _item(time_s, 'mineru', 'fail', fail_type, 'warning', thread, text)
  m = _MINERU_OK.search(line)
  if m:
    return _item(
      time_s, 'mineru', 'ok', '成功', 'info', thread,
      f"解析完成 · {m.group('name')}",
    )
  m = _MINERU_START.search(line)
  if m:
    return _item(
      time_s, 'mineru', 'ok', '开始', 'info', thread,
      f"开始解析 · {m.group('name')}",
    )
  return None


def _item(
  time_s: str,
  channel: str,
  outcome: str,
  type_s: str,
  level: str,
  thread: str,
  text: str,
  **extra: Any,
) -> dict[str, Any]:
  out = {
    'time': time_s,
    'channel': channel,
    'outcome': outcome,
    'type': type_s,
    'level': level,
    'thread': thread,
    'text': text,
  }
  out.update(extra)
  return out


def _avg(values: list[float]) -> float | None:
  if not values:
    return None
  return round(sum(values) / len(values), 2)


def _p95(values: list[float]) -> float | None:
  if not values:
    return None
  ordered = sorted(values)
  idx = min(len(ordered) - 1, max(0, math.ceil(0.95 * len(ordered)) - 1))
  return round(ordered[idx], 2)


def _thread_of(line: str) -> str:
  m = _THREAD.search(line)
  if m:
    return m.group('thread')
  m = _LOG_THREAD.search(line)
  if not m:
    return ''
  thread = m.group('thread').strip()
  return '' if thread in ('-', '') else thread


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
  raw = m.group('ts').replace('T', ' ')
  try:
    dt = datetime.strptime(raw, '%Y-%m-%d %H:%M:%S')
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


def _message_tail(line: str) -> str:
  if ' | ' in line:
    return line.split(' | ')[-1].strip()
  m = _DOCKER_TS.match(line)
  return line[m.end():].strip() if m else line.strip()


def _clip(text: str, limit: int) -> str:
  text = (text or '').strip()
  if len(text) <= limit:
    return text
  return text[: max(0, limit - 1)] + '…'
