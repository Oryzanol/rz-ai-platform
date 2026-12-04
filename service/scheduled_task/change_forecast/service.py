"""变更预报取数：查综合管理平台变更单，筛出「未来 N 天有交集」的实施期/等待期变更，按园区→数据中心分组。

数据源是 mgmt 变更工单列表（`mgmt.query_change_ticket`），与 `change_notice`（读群消息）**不同**。
口径：
- 阶段 ∈ {实施期(2), 等待期(7)}；
- 计划实施窗口 `scheduledStartTime ~ scheduledEndTime` 与**预报窗口（今天起 N 个自然日，默认 7）**
  有交集（窗口内开始 / 跨过窗口持续中 / 窗口内结束都算；结束空时回退「开始落在窗口内」）；
- 服务端按 `start_time/end_time` 粗筛（窗口交集），本地再精确校验。

页面看未来 N 天；飞书每日推送仍只取「明天」子集（`filter_window`）。
时间字段一律按 `Asia/Shanghai` 渲染成可读串，不把毫秒时间戳丢给下游。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from config.settings import settings
from service.query.mgmt.ticket_codes import RISK_LEVEL, SPECIALTY, STAGE
from tools.analysis_tools import fetch_all_pages

logger = logging.getLogger(__name__)

_TZ = ZoneInfo('Asia/Shanghai')
_TARGET_STAGES = {2, 7}                     # 实施期 / 等待期
_LOOKBACK_DAYS = 7                          # 粗筛起点往前多留，防时区/差一天漏单
_MAX_ROWS = 20000
_STAGE_LABEL = STAGE.get('change', {})
_CHANGE_TYPE_LABEL = {1: '计划型变更', 2: '非计划型变更', 3: '紧急变更'}
_DC_NUM = re.compile(r'(\d+)')


def _dc_key(name: str):
  """数据中心自然序：A1 < A2 < A10 < A18（数字段按数值比较，不按字符串）。"""
  parts = []
  for seg in _DC_NUM.split(str(name)):
    parts.append((0, int(seg)) if seg.isdigit() else (1, seg))
  return parts


def _days(days: int | None) -> int:
  if isinstance(days, int) and days > 0:
    return days
  try:
    return max(1, int(getattr(settings, 'CHANGE_FORECAST_DAYS', 7)))
  except (TypeError, ValueError):
    return 7


def tomorrow_window(now: datetime | None = None) -> dict:
  """明天 [00:00:00, 23:59:59]（Asia/Shanghai）。推送过滤仍用它。"""
  current = (now or datetime.now(_TZ)).astimezone(_TZ)
  day = (current + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
  end = day + timedelta(days=1) - timedelta(seconds=1)
  return {
    'date': day.strftime('%Y-%m-%d'),
    'start': day, 'end': end,
    'start_iso': day.strftime('%Y-%m-%d %H:%M:%S'),
    'end_iso': end.strftime('%Y-%m-%d %H:%M:%S'),
  }


def forecast_window(now: datetime | None = None, days: int | None = None) -> dict:
  """预报窗口：今天 00:00 ~ 今天+N-1 23:59:59（Asia/Shanghai，含今天，默认 7 天）。"""
  span = _days(days)
  current = (now or datetime.now(_TZ)).astimezone(_TZ)
  start = current.replace(hour=0, minute=0, second=0, microsecond=0)
  end = start + timedelta(days=span) - timedelta(seconds=1)
  start_date = start.strftime('%Y-%m-%d')
  end_date = end.strftime('%Y-%m-%d')
  return {
    'date': start_date, 'start': start, 'end': end,
    'start_date': start_date, 'end_date': end_date,
    'label': f'{start_date} ~ {end_date}', 'days': span,
    'start_iso': start.strftime('%Y-%m-%d %H:%M:%S'),
    'end_iso': end.strftime('%Y-%m-%d %H:%M:%S'),
  }


def anchor_now(day: str | None) -> datetime | None:
  """`YYYY-MM-DD` → 该日 12:00 的 aware datetime（作 collect 的 now 锚定窗口起点）。

  空串返回 None（表示「此刻」）；非空但解析失败也返回 None（调用方判非法）。
  """
  text = (day or '').strip()
  if not text:
    return None
  try:
    return datetime.strptime(text, '%Y-%m-%d').replace(hour=12, tzinfo=_TZ)
  except ValueError:
    return None


def _parse_fmt(value: str) -> datetime | None:
  """`YYYY-MM-DD HH:MM` → aware datetime；解析不到返回 None。"""
  text = (value or '').strip()
  if not text:
    return None
  try:
    return datetime.strptime(text, '%Y-%m-%d %H:%M').replace(tzinfo=_TZ)
  except ValueError:
    return None


def _to_dt(value) -> datetime | None:
  """毫秒/秒 epoch → Asia/Shanghai aware datetime；解析不到返回 None。"""
  try:
    ts = float(value)
  except (TypeError, ValueError):
    return None
  if ts <= 0:
    return None
  if ts > 1e12:                    # 毫秒
    ts /= 1000.0
  try:
    return datetime.fromtimestamp(ts, _TZ)
  except (OverflowError, OSError, ValueError):
    return None


def _fmt(value) -> str:
  dt = _to_dt(value)
  return dt.strftime('%Y-%m-%d %H:%M') if dt else ''


def _label(table: dict, value) -> str:
  try:
    return table.get(int(value), '未标注')
  except (TypeError, ValueError):
    text = str(value).strip() if value not in (None, '') else ''
    return text or '未标注'


def _change_type(rec: dict) -> str:
  for key in ('modifyTypeV2', 'modifyType'):
    value = rec.get(key)
    if value in (None, ''):
      continue
    try:
      return _CHANGE_TYPE_LABEL.get(int(value), str(value))
    except (TypeError, ValueError):
      text = str(value).strip()
      if text:
        return text
  return '未标注'


def _overlaps(start: datetime | None, end: datetime | None, window: dict) -> bool:
  """计划窗口是否与给定窗口有交集。结束缺失时回退「开始落在窗口内」。"""
  if start is None:
    return False
  if end is None:
    return window['start'] <= start <= window['end']
  return start <= window['end'] and end >= window['start']


async def collect(now: datetime | None = None, days: int | None = None) -> dict:
  """拉取并分组「与未来 N 天有交集」的计划变更（0 条返回空结构，不报错）。"""
  window = forecast_window(now, days)
  query_start = (window['start'] - timedelta(days=_LOOKBACK_DAYS)).strftime('%Y-%m-%d %H:%M:%S')
  query_end = (window['end'] + timedelta(days=1)).strftime('%Y-%m-%d %H:%M:%S')
  params = {'all_companies': 'true', 'start_time': query_start, 'end_time': query_end}
  records, truncated = await fetch_all_pages(
    'mgmt.query_change_ticket', params, user_id=None, max_rows=_MAX_ROWS)
  if truncated:
    logger.warning('[ChangeForecast] 达到行上限 %d，结果可能不完整', _MAX_ROWS)

  from service.scheduled_task.report.alarm_link import _company_parks
  try:
    parks_map = await _company_parks()
  except Exception as e:          # noqa: BLE001 — 档案取不到只降级用 companyName
    logger.warning('[ChangeForecast] 公司档案不可用，园区退化用 companyName: %s', e)
    parks_map = None
  parks_map = parks_map or {}

  grouped: dict[str, dict[str, list]] = {}
  for rec in records:
    if not isinstance(rec, dict):
      continue
    stage_raw = rec.get('stage')
    try:
      if int(stage_raw) not in _TARGET_STAGES:
        continue
    except (TypeError, ValueError):
      continue
    start = _to_dt(rec.get('scheduledStartTime'))
    end = _to_dt(rec.get('scheduledEndTime'))
    if not _overlaps(start, end, window):
      continue
    company = str(rec.get('companyName') or '').strip()
    park = parks_map.get(company) or company or '未标注'
    dc = str(rec.get('dcName') or rec.get('dc') or '').strip() or '未标注'
    grouped.setdefault(park, {}).setdefault(dc, []).append({
      'ticketNo': str(rec.get('ticketNo') or '').strip(),
      'projectName': str(rec.get('projectName') or '').strip(),
      'modifyType': _change_type(rec),
      'level': _label(RISK_LEVEL, rec.get('ticketType')),
      'stage': _label(_STAGE_LABEL, stage_raw),
      'specialty': _label(SPECIALTY, rec.get('specialty')),
      'scheduledStart': _fmt(rec.get('scheduledStartTime')),
      'scheduledEnd': _fmt(rec.get('scheduledEndTime')),
    })

  parks: list[dict] = []
  total = 0
  for park, dcs in grouped.items():
    dc_list = [{'dc': dc, 'total': len(items), 'items': items}
               for dc, items in dcs.items()]
    for block in dc_list:
      block['items'].sort(key=lambda it: it['scheduledStart'] or '9999')
    dc_list.sort(key=lambda d: _dc_key(d['dc']))
    park_total = sum(d['total'] for d in dc_list)
    parks.append({'park': park, 'total': park_total, 'dcs': dc_list})
    total += park_total
  parks.sort(key=lambda p: (-p['total'], p['park']))

  return {
    'date': window['date'],
    'start_date': window['start_date'],
    'end_date': window['end_date'],
    'label': window['label'],
    'days': window['days'],
    'generated_at': datetime.now(_TZ).strftime('%Y-%m-%d %H:%M:%S'),
    'total': total,
    'truncated': truncated,
    'parks': parks,
  }


def filter_window(payload: dict, window: dict) -> dict:
  """从快照里筛出「计划窗口与给定 window 重叠」的子集（供推送取「明天」）。

  返回与 `collect()` 同结构的子 payload：重算 dc/park/total，丢弃空 dc/空 park，
  按原排序规则重排；`date` 取 `window['date']`。窗口字段沿用原 payload。
  """
  parks: list[dict] = []
  total = 0
  for park_block in payload.get('parks') or []:
    dc_list: list[dict] = []
    for dc_block in park_block.get('dcs') or []:
      items = [
        it for it in (dc_block.get('items') or [])
        if _overlaps(_parse_fmt(it.get('scheduledStart', '')),
                    _parse_fmt(it.get('scheduledEnd', '')), window)
      ]
      if not items:
        continue
      items.sort(key=lambda it: it.get('scheduledStart') or '9999')
      dc_list.append({'dc': dc_block.get('dc', '未标注'),
                      'total': len(items), 'items': items})
    if not dc_list:
      continue
    dc_list.sort(key=lambda d: _dc_key(d['dc']))
    park_total = sum(d['total'] for d in dc_list)
    parks.append({'park': park_block.get('park', '未标注'),
                  'total': park_total, 'dcs': dc_list})
    total += park_total
  parks.sort(key=lambda p: (-p['total'], p['park']))

  out = {
    'date': window['date'],
    'start_date': payload.get('start_date', ''),
    'end_date': payload.get('end_date', ''),
    'label': payload.get('label', ''),
    'days': payload.get('days'),
    'generated_at': payload.get('generated_at', ''),
    'total': total,
    'truncated': payload.get('truncated', False),
    'parks': parks,
  }
  return out


def day_window(day: str) -> dict:
  """`YYYY-MM-DD` → 当天 [00:00:00, 23:59:59]（Asia/Shanghai）。解析失败抛 ValueError。"""
  dt = datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=_TZ)
  end = dt + timedelta(days=1) - timedelta(seconds=1)
  return {'date': day, 'start': dt, 'end': end,
          'start_iso': dt.strftime('%Y-%m-%d %H:%M:%S'),
          'end_iso': end.strftime('%Y-%m-%d %H:%M:%S')}


def filter_day(payload: dict, day: str) -> dict:
  """从快照里筛出「计划窗口覆盖该天」的子集（页面与导出统一按天口径）。

  单日窗口下 `filter_window` 的窗口重叠 == 计划窗口覆盖当天（跨天进行中亦算）。
  返回与 `collect()` 同结构子 payload，另带 `day`。
  """
  out = filter_window(payload, day_window(day))
  out['day'] = day
  return out
