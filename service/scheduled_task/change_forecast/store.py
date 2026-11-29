"""变更预报快照持久化（Mongo）：页面只读快照，由每小时预设刷新。

集合 `change_forecast_snapshots`，`_id = 窗口起始日(YYYY-MM-DD)`（快照是「未来 N 天」，
起始日是这一期的标识）。每小时刷新覆盖本期；`latest()` 取 `_id` 最大的一条
（日期串字典序 == 时间序）。Mongo 不可用一律 fail-open。
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from config.mongodb_conn import mongodb_manager

logger = logging.getLogger(__name__)

COLLECTION = 'change_forecast_snapshots'
SCHEMA_VERSION = 2
_OP_TIMEOUT = 3


def _clean(doc: dict | None) -> dict | None:
  if not isinstance(doc, dict) or doc.get('version') != SCHEMA_VERSION:
    return None
  return {
    'date': doc.get('date'),
    'start_date': doc.get('start_date') or doc.get('date'),
    'end_date': doc.get('end_date') or doc.get('date'),
    'label': doc.get('label') or doc.get('date'),
    'days': doc.get('days'),
    'generated_at': doc.get('generated_at'),
    'total': doc.get('total', 0),
    'truncated': bool(doc.get('truncated')),
    'parks': doc.get('parks') or [],
  }


async def save(date: str, payload: dict) -> None:
  """按目标日期覆盖写快照；任何异常只记日志，绝不影响推送。"""
  if not date:
    return
  now = datetime.now(timezone.utc)
  try:
    await asyncio.wait_for(
      mongodb_manager.db[COLLECTION].update_one(
        {'_id': date},
        {'$set': {
            'version': SCHEMA_VERSION, 'date': date,
            'start_date': payload.get('start_date') or date,
            'end_date': payload.get('end_date') or date,
            'label': payload.get('label') or date,
            'days': payload.get('days'),
            'generated_at': payload.get('generated_at'),
            'total': payload.get('total', 0),
            'truncated': bool(payload.get('truncated')),
            'parks': payload.get('parks') or [],
            'updated_at': now,
          },
         '$setOnInsert': {'created_at': now}},
        upsert=True,
      ),
      timeout=_OP_TIMEOUT)
  except Exception as e:
    logger.warning('[ChangeForecast] 写快照失败 date=%s: %s', date, e)


async def get(date: str) -> dict | None:
  if not date:
    return None
  try:
    doc = await asyncio.wait_for(
      mongodb_manager.db[COLLECTION].find_one({'_id': date}), timeout=_OP_TIMEOUT)
  except Exception as e:
    logger.warning('[ChangeForecast] 读快照失败 date=%s: %s', date, e)
    return None
  return _clean(doc)


async def latest() -> dict | None:
  try:
    # 只看当前版本：旧的单日快照 _id 可能比新窗口起始日更大，不加过滤会被它遮蔽成 None
    doc = await asyncio.wait_for(
      mongodb_manager.db[COLLECTION].find_one(
        {'version': SCHEMA_VERSION}, sort=[('_id', -1)]),
      timeout=_OP_TIMEOUT)
  except Exception as e:
    logger.warning('[ChangeForecast] 读最新快照失败: %s', e)
    return None
  return _clean(doc)
