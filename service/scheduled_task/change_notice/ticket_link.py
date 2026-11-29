"""工单关联（best-effort）：按 `ticket_no` 从综合管理平台变更单补「专业 / 部门」维度。

群消息里的变更通知多数只有工单号、没有专业/部门；本模块拉本周变更单列表
（`mgmt.query_change_statistics`，全国口径一次取全量），建 `ticketNo → {专业, 部门}` 映射，
只回传与报告事件**有交集**的工单号。任何异常返回 `{}`（fail-soft），报告照常出。

**只补专业/部门**——审批耗时属于「变更工单报告」，本报告不取。
"""

from __future__ import annotations

import logging

from config.settings import settings
from service.query.mgmt.ticket_codes import SPECIALTY
from tools.analysis_tools import fetch_all_pages

logger = logging.getLogger(__name__)

_CAPABILITY = 'mgmt.query_change_statistics'
_MAX_ROWS = 20000


def _specialty_label(value) -> str:
  """专业码 → 中文（`SPECIALTY` 同源）；已是中文或未知码原样/未标注。"""
  try:
    return SPECIALTY.get(int(value), '未标注')
  except (TypeError, ValueError):
    return str(value).strip() or '未标注'


async def fetch_meta(window: dict, ticket_nos: list[str], *,
                     user_id: str | None = None) -> dict:
  """拉本周变更单 → `{ticketNo: {specialty, dept}}`，只留与事件交集的工单号。"""
  if not getattr(settings, 'CHANGE_COMPLIANCE_TICKET_LINK_ENABLED', False):
    return {}
  if not getattr(settings, 'MGMT_ENABLED', False):
    return {}
  wanted = {str(n).strip() for n in ticket_nos if str(n or '').strip()}
  if not wanted:
    return {}

  params = {
    'all_companies': 'true',
    'start_time': window['start'].isoformat(),
    'end_time': window['end'].isoformat(),
  }
  try:
    records, truncated = await fetch_all_pages(
      _CAPABILITY, params, user_id=user_id, max_rows=_MAX_ROWS)
  except Exception as e:                       # noqa: BLE001 — 取数失败只降级
    logger.warning('[ChangeNotice] 工单关联取数失败（忽略）: %s', str(e)[:200])
    return {}
  if truncated:
    logger.warning('[ChangeNotice] 工单关联达到行上限 %d，覆盖率可能偏低', _MAX_ROWS)

  meta: dict[str, dict] = {}
  for rec in records:
    if not isinstance(rec, dict):
      continue
    no = str(rec.get('ticketNo') or '').strip()
    if not no or no not in wanted:
      continue
    dept = str(rec.get('dcName') or rec.get('dc') or '').strip() or '未标注'
    meta[no] = {'specialty': _specialty_label(rec.get('specialty')), 'dept': dept}
  logger.info('[ChangeNotice] 工单关联命中 %d/%d（拉回 %d 单）',
              len(meta), len(wanted), len(records))
  return meta
