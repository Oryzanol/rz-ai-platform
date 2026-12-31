"""从 rz-backend 日志解析平台调用 / 网关调用的成功与失败。"""
from __future__ import annotations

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

# 失败优先于成功；Agent stream error 必须先于网关 stream error
_PLATFORM_FAIL: tuple[tuple[re.Pattern[str], str, str], ...] = (
  (re.compile(r'首 token 超时'), '首token超时', 'error'),
  (re.compile(r'LLM 流停滞'), '流停滞', 'error'),
  (re.compile(r'Agent 事件流静默超时'), '事件流超时', 'error'),
  (re.compile(r'Agent 流被取消'), '断连', 'warning'),
  (re.compile(r'Agent stream error'), '流错误', 'error'),
)
_GATEWAY_FAIL: tuple[tuple[re.Pattern[str], str, str], ...] = (
  (re.compile(r'chat timeout after'), 'chat超时', 'error'),
  (re.compile(r'chat error:'), 'chat错误', 'error'),
  (re.compile(r'(?<!Agent )stream error:'), 'stream错误', 'error'),
  (re.compile(r'vision timeout after'), 'vision超时', 'error'),
  (re.compile(r'vision error:'), 'vision错误', 'error'),
  (re.compile(r'embedding error:'), 'embedding错误', 'error'),
)
_AGENT_OK = re.compile(
  r'agent 轮结束 thread=(?P<thread>\S+) tools=(?P<tools>\d+) '
  r'duration=(?P<duration>\d+)ms stop=(?P<stop>\S+)'
)
_GW_CHAT = re.compile(
  r'model=(?P<model>\S+) elapsed=(?P<elapsed>[\d.]+)s '
  r'tokens_in=(?P<tin>\S+) tokens_out=(?P<tout>\S+)'
)
_GW_STREAM = re.compile(
  r'model=(?P<model>\S+) stream elapsed=(?P<elapsed>[\d.]+)s '
  r'tokens_in=(?P<tin>\S+) tokens_out=(?P<tout>\S+)'
)
_GW_VISION = re.compile(
  r'model=(?P<model>\S+) vision elapsed=(?P<elapsed>[\d.]+)s '
  r'images=(?P<images>\d+) tokens_in=(?P<tin>\S+)'
)
_GW_EMBED = re.compile(
  r'model=(?P<model>\S+) embedding elapsed=(?P<elapsed>[\d.]+)s count=(?P<count>\d+)'
)

LOG_FILTER = (
  r'agent 轮结束|首 token 超时|LLM 流停滞|Agent 事件流静默超时|'
  r'Agent 流被取消|Agent stream error|chat error:|chat timeout after|'
  r'stream error:|vision error:|vision timeout after|embedding error:|'
  r'model=.*elapsed='
)


def parse_qwen_logs(text: str, service: ServiceConfig, defaults: Defaults) -> dict[str, Any]:
  stream_platform: list[dict[str, Any]] = []
  stream_gateway: list[dict[str, Any]] = []
  errors: list[dict[str, Any]] = []
  text_max = defaults.error_text_max_chars

  for raw in text.splitlines():
    line = raw.rstrip('\n')
    if not line:
      continue
    item = _parse_line(line, service, defaults, text_max)
    if item is None:
      continue
    if item['channel'] == 'platform':
      stream_platform.append(item)
    else:
      stream_gateway.append(item)
    if item['outcome'] == 'fail':
      errors.append({
        'time': item['time'],
        'service': service.id,
        'thread': item.get('thread') or '',
        'park': '',
        'level': item.get('level') or 'error',
        'type': item.get('type') or '其它错误',
        'text': item.get('text') or '',
        'channel': item['channel'],
      })

  stream_platform.sort(key=lambda x: x.get('time') or '', reverse=True)
  stream_gateway.sort(key=lambda x: x.get('time') or '', reverse=True)
  errors.sort(key=lambda x: x.get('time') or '', reverse=True)
  fail_n = len(errors)
  status = 'warn' if fail_n else 'ok'
  return {
    'status': status,
    'stream_platform': stream_platform,
    'stream_gateway': stream_gateway,
    'errors': errors,
    'summary': {
      'platform_calls': len(stream_platform),
      'gateway_calls': len(stream_gateway),
      'error_count': fail_n,
    },
    'log_lines': len([ln for ln in text.splitlines() if ln.strip()]),
  }


def parse_qwen(text: str, service: ServiceConfig, defaults: Defaults) -> dict[str, Any]:
  """兼容 parser 入口：只解析日志文本。完整快照由 qwen collector 组装。"""
  parsed = parse_qwen_logs(text, service, defaults)
  return {
    'status': parsed['status'],
    'cards': [],
    'tables': [],
    'charts': [],
    'lists': [
      {'key': 'stream_platform', 'title': '平台调用', 'items': parsed['stream_platform']},
      {'key': 'stream_gateway', 'title': '网关调用', 'items': parsed['stream_gateway']},
      {'key': 'errors', 'title': '日志统计', 'items': parsed['errors']},
    ],
    'summary': parsed['summary'],
    'log_lines': parsed['log_lines'],
  }


def _parse_line(
  line: str, service: ServiceConfig, defaults: Defaults, text_max: int,
) -> dict[str, Any] | None:
  ts = _parse_ts(line, defaults.log_timezone)
  time_s = _fmt_beijing(ts)
  text = _clip(_message_tail(line), text_max)
  thread = _thread_of(line)

  for pat, fail_type, level in _PLATFORM_FAIL:
    if pat.search(line):
      return _item(
        time_s, 'platform', 'fail', fail_type, level, thread, text,
      )
  for pat, fail_type, level in _GATEWAY_FAIL:
    if pat.search(line):
      return _item(
        time_s, 'gateway', 'fail', fail_type, level, thread, text,
      )

  m = _AGENT_OK.search(line)
  if m and m.group('stop') == 'normal':
    duration_ms = int(m.group('duration'))
    detail = f"耗时 {duration_ms}ms · 工具 {m.group('tools')} 次"
    return _item(
      time_s, 'platform', 'ok', '成功', 'info', m.group('thread'), detail,
      duration_ms=duration_ms, tools=int(m.group('tools')),
    )

  for kind, pat in (
    ('stream', _GW_STREAM),
    ('vision', _GW_VISION),
    ('embedding', _GW_EMBED),
    ('chat', _GW_CHAT),
  ):
    m = pat.search(line)
    if not m:
      continue
    elapsed = m.group('elapsed')
    parts = [f'{kind}', f'耗时 {elapsed}s']
    extra: dict[str, Any] = {'call_kind': kind, 'elapsed_s': float(elapsed), 'model': m.group('model')}
    if 'tin' in m.groupdict() and m.groupdict().get('tin') is not None:
      parts.append(f"token {m.group('tin')}/{m.groupdict().get('tout') or '—'}")
      extra['tokens_in'] = m.group('tin')
      extra['tokens_out'] = m.groupdict().get('tout')
    if m.groupdict().get('images') is not None:
      parts.append(f"图片 {m.group('images')}")
      extra['images'] = int(m.group('images'))
    if m.groupdict().get('count') is not None:
      parts.append(f"条数 {m.group('count')}")
      extra['count'] = int(m.group('count'))
    parts.append(m.group('model'))
    return _item(
      time_s, 'gateway', 'ok', '成功', 'info', thread, ' · '.join(parts), **extra,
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
