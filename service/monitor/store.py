"""监控快照与错误日志落 Mongo。页面读这里，不在请求路径上 SSH。"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any

from config.mongodb_conn import mongodb_manager

SNAPSHOTS = 'monitor_snapshots'
ERRORS = 'monitor_errors'
_BEIJING = timezone(timedelta(hours=8))
# 开发机 SSH 采集才会出现；部署到服务器 local 模式后不会再有
_SSH_COLLECT_RE = r'^(SSH |本机找不到 ssh 命令|当前需要 SSH 采集)'


def _now() -> datetime:
  return datetime.now(timezone.utc)


def error_id(service_id: str, item: dict[str, Any]) -> str:
  raw = '|'.join([
    service_id,
    str(item.get('time') or ''),
    str(item.get('thread') or ''),
    str(item.get('text') or ''),
  ])
  return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def collect_error_id(service_id: str, text: str) -> str:
  raw = f'collect|{service_id}|{text}'
  return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def is_ssh_collect_error(text: str) -> bool:
  raw = (text or '').strip()
  return (
    raw.startswith('SSH ')
    or raw.startswith('本机找不到 ssh 命令')
    or raw.startswith('当前需要 SSH 采集')
  )


def ssh_collect_error_clause() -> dict[str, Any]:
  return {'type': '采集失败', 'text': {'$regex': _SSH_COLLECT_RE}}


async def save_snapshot(service_id: str, payload: dict[str, Any]) -> None:
  now = _now()
  collected_at = payload.get('collected_at') or datetime.now(_BEIJING).strftime('%Y-%m-%d %H:%M:%S')
  coll = mongodb_manager.db[SNAPSHOTS]
  await coll.update_one(
    {'_id': service_id},
    {
      '$set': {
        'service_id': service_id,
        'collected_at': collected_at,
        'updated_at': now,
        'payload': payload,
      },
      '$setOnInsert': {'first_collected_at': collected_at},
    },
    upsert=True,
  )
  # 旧快照没有 first_collected_at：用已有错误里最早一天，没有错误再用本次采集时间
  existing = await coll.find_one({'_id': service_id}, {'first_collected_at': 1})
  if existing and not existing.get('first_collected_at'):
    start = await _earliest_error_time(service_id) or collected_at
    await coll.update_one(
      {'_id': service_id, 'first_collected_at': {'$exists': False}},
      {'$set': {'first_collected_at': start}},
    )


async def merge_failed_snapshot(service_id: str, payload: dict[str, Any]) -> None:
  """采集失败时保留上次成功快照，只把状态标成采集失败。"""
  existing = await load_snapshot(service_id)
  if existing is None:
    await save_snapshot(service_id, payload)
    return
  merged = dict(existing)
  merged['collect_mode'] = payload.get('collect_mode') or existing.get('collect_mode')
  merged['status'] = 'error'
  merged['error'] = payload.get('error')
  merged['kpi_only'] = False
  await save_snapshot(service_id, merged)


async def merge_kpi_snapshot(service_id: str, payload: dict[str, Any]) -> None:
  """只更新 KPI 卡片和状态，保留上次全量采集的日志与折线。"""
  existing = await load_snapshot(service_id)
  if existing is None:
    await save_snapshot(service_id, payload)
    return
  if payload.get('error'):
    await merge_failed_snapshot(service_id, payload)
    return
  merged = dict(existing)
  merged['collect_mode'] = payload.get('collect_mode') or existing.get('collect_mode')
  merged['collected_at'] = payload.get('collected_at') or existing.get('collected_at')
  merged['kpi_collected_at'] = payload.get('collected_at') or existing.get('kpi_collected_at')
  merged['kpi_only'] = False
  merged['cards'] = payload.get('cards') or existing.get('cards') or []
  merged['error'] = None
  summary = dict(existing.get('summary') or {})
  summary.update(payload.get('summary') or {})
  merged['summary'] = summary
  status = payload.get('status') or existing.get('status') or 'ok'
  has_log_errors = any(
    (block.get('items') or [])
    for block in (existing.get('lists') or [])
    if block.get('key') == 'errors'
  )
  if has_log_errors and status == 'ok':
    status = 'warn'
  merged['status'] = status
  await save_snapshot(service_id, merged)


async def load_snapshot(service_id: str) -> dict[str, Any] | None:
  doc = await mongodb_manager.db[SNAPSHOTS].find_one({'_id': service_id})
  if not doc:
    return None
  payload = dict(doc.get('payload') or {})
  payload['collected_at'] = doc.get('collected_at') or payload.get('collected_at')
  return payload


async def save_errors(
  service_id: str,
  items: list[dict[str, Any]],
  *,
  retain_days: int,
) -> int:
  if not items:
    return 0
  expire_at = _now() + timedelta(days=retain_days)
  written = 0
  coll = mongodb_manager.db[ERRORS]
  for item in items:
    eid = error_id(service_id, item)
    doc = {
      '_id': eid,
      'service_id': service_id,
      'time': item.get('time') or '',
      'thread': item.get('thread') or '',
      'park': item.get('park') or '',
      'level': item.get('level') or 'warning',
      'type': item.get('type') or '其它错误',
      'text': item.get('text') or '',
      'channel': item.get('channel') or '',
      'expire_at': expire_at,
    }
    result = await coll.update_one(
      {'_id': eid},
      {'$setOnInsert': doc},
      upsert=True,
    )
    if result.upserted_id:
      written += 1
  return written


async def save_collect_error(
  service_id: str,
  text: str,
  *,
  retain_days: int,
  text_max: int,
) -> None:
  now = datetime.now(_BEIJING)
  clipped = (text or '').strip()
  if is_ssh_collect_error(clipped):
    return
  if len(clipped) > text_max:
    clipped = clipped[: max(0, text_max - 1)] + '…'
  eid = collect_error_id(service_id, clipped)
  expire_at = _now() + timedelta(days=retain_days)
  await mongodb_manager.db[ERRORS].update_one(
    {'_id': eid},
    {
      '$set': {
        'service_id': service_id,
        'time': now.strftime('%Y-%m-%d %H:%M:%S'),
        'thread': '',
        'park': '',
        'level': 'error',
        'type': '采集失败',
        'text': clipped,
        'channel': '',
        'expire_at': expire_at,
      },
      '$setOnInsert': {'_id': eid},
    },
    upsert=True,
  )


async def list_errors(service_id: str, *, hours: int, limit: int = 200) -> list[dict[str, Any]]:
  since = (datetime.now(_BEIJING) - timedelta(hours=hours)).strftime('%Y-%m-%d %H:%M:%S')
  cursor = mongodb_manager.db[ERRORS].find(
    {'service_id': service_id, 'time': {'$gte': since}},
    {'_id': 0, 'expire_at': 0, 'service_id': 0},
  ).sort('time', -1).limit(limit)
  return [doc async for doc in cursor]


def beijing_today() -> str:
  return datetime.now(_BEIJING).strftime('%Y-%m-%d')


def parse_day(day: str) -> datetime:
  try:
    return datetime.strptime(day, '%Y-%m-%d')
  except ValueError as e:
    raise ValueError('日期格式须为 YYYY-MM-DD') from e


def day_window(retain_days: int, start_day: str | None, today: str | None = None) -> list[str]:
  """近 retain_days 个北京自然日，倒序。采集开始前的日期不补空文件。"""
  end = parse_day(today or beijing_today()).date()
  earliest = end - timedelta(days=max(retain_days, 1) - 1)
  if start_day:
    start = parse_day(start_day[:10]).date()
    if start > earliest:
      earliest = start
  if earliest > end:
    earliest = end
  days: list[str] = []
  cur = end
  while cur >= earliest:
    days.append(cur.strftime('%Y-%m-%d'))
    cur -= timedelta(days=1)
  return days


def next_day(day: str) -> str:
  return (parse_day(day).date() + timedelta(days=1)).strftime('%Y-%m-%d')


async def _earliest_error_time(service_id: str) -> str | None:
  doc = await mongodb_manager.db[ERRORS].find_one(
    {'service_id': service_id, 'time': {'$gt': ''}},
    {'time': 1},
    sort=[('time', 1)],
  )
  time = (doc or {}).get('time') or ''
  return str(time) if time else None


async def collection_start_day(service_id: str) -> str | None:
  snap = await mongodb_manager.db[SNAPSHOTS].find_one(
    {'_id': service_id},
    {'first_collected_at': 1, 'collected_at': 1},
  )
  first = (snap or {}).get('first_collected_at') or (snap or {}).get('collected_at')
  earliest_err = await _earliest_error_time(service_id)
  candidates = [str(x)[:10] for x in (first, earliest_err) if x]
  if not candidates:
    return None
  return min(candidates)


def _channel_clause(channel: str | None) -> dict[str, Any]:
  hide_ssh = {'$nor': [ssh_collect_error_clause()]}
  if not channel:
    return hide_ssh
  return {
    '$and': [
      hide_ssh,
      {'$or': [{'channel': channel}, {'type': '采集失败'}]},
    ],
  }


async def list_error_days(
  service_id: str, *, retain_days: int, channel: str | None = None,
) -> list[dict[str, Any]]:
  today = beijing_today()
  start = await collection_start_day(service_id)
  days = day_window(retain_days, start, today)
  if not days:
    return []
  since = f'{days[-1]} 00:00:00'
  until = f'{next_day(today)} 00:00:00'
  match: dict[str, Any] = {'service_id': service_id, 'time': {'$gte': since, '$lt': until}}
  match.update(_channel_clause(channel))
  pipeline = [
    {'$match': match},
    {'$group': {
      '_id': {'$substrBytes': ['$time', 0, 10]},
      'count': {'$sum': 1},
      'collect_fail': {
        '$sum': {'$cond': [{'$eq': ['$type', '采集失败']}, 1, 0]},
      },
    }},
  ]
  counts: dict[str, dict[str, int]] = {}
  async for row in mongodb_manager.db[ERRORS].aggregate(pipeline):
    key = str(row.get('_id') or '')
    counts[key] = {
      'count': int(row.get('count') or 0),
      'collect_fail': int(row.get('collect_fail') or 0),
    }
  out = []
  for day in days:
    slot = counts.get(day) or {'count': 0, 'collect_fail': 0}
    out.append({
      'date': day,
      'count': slot['count'],
      'collect_fail': slot['collect_fail'],
      'today': day == today,
    })
  return out


async def list_errors_by_day(
  service_id: str, day: str, *, channel: str | None = None,
) -> list[dict[str, Any]]:
  parse_day(day)
  query: dict[str, Any] = {
    'service_id': service_id,
    'time': {'$gte': f'{day} 00:00:00', '$lt': f'{next_day(day)} 00:00:00'},
  }
  query.update(_channel_clause(channel))
  cursor = mongodb_manager.db[ERRORS].find(
    query,
    {'_id': 0, 'expire_at': 0, 'service_id': 0},
  ).sort('time', -1)
  return [doc async for doc in cursor]


async def purge_expired() -> int:
  result = await mongodb_manager.db[ERRORS].delete_many({'expire_at': {'$lt': _now()}})
  return int(result.deleted_count or 0)


async def purge_ssh_collect_errors() -> int:
  result = await mongodb_manager.db[ERRORS].delete_many(ssh_collect_error_clause())
  return int(result.deleted_count or 0)
