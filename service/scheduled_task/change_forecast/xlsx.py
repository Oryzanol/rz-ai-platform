"""变更预报快照 → xlsx（类型一览 + 明细详情）。

第一张「变更预报」：按园区分块，数据中心各占一列并排（A1 / A2 / A3 同行），维护事项在各自
列内向下排列、跨 DC 按行对齐，按变更类型着色。第二张「变更预报详情」：一张明细表，每到某个
园区插一行加粗大标题（含项数），其下每个数据中心插一行小标题（缩进，含项数），再列该数据
中心的变更项明细。样式对齐平台报告色板（表头浅蓝底 + 深蓝字、横向细线、首行冻结），
与 `change_notice/xlsx.py` 同一套色。

导出的是**所选日期的整份快照**（页面上的五维筛选不影响导出），故分组标题的「共 N 项」
是真实的整组数。
"""

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

COLUMNS = ('序号', '工单号', '维护事项', '变更类型', '变更等级', '阶段', '专业',
           '计划开始', '计划结束')

_HEAD_FILL = PatternFill('solid', fgColor='EAF1FA')
_HEAD_FONT = Font(color='134B70', bold=True, size=10)
_TITLE_FONT = Font(color='134B70', bold=True, size=13)
_META_FONT = Font(color='6B7A8D', size=9)
_PARK_FONT = Font(color='134B70', bold=True, size=11)
_PARK_FILL = PatternFill('solid', fgColor='DCE7F3')
_DC_FONT = Font(color='134B70', bold=True, size=10)
_DC_FILL = PatternFill('solid', fgColor='EEF3FA')
_BODY_FONT = Font(size=10)
_THIN = Side(style='thin', color='DBE7F3')
_BORDER = Border(bottom=_THIN)
_WRAP_LEFT = Alignment(vertical='center', horizontal='left', wrap_text=True)
_CENTER = Alignment(horizontal='center', vertical='center')
_LEFT = Alignment(vertical='center', horizontal='left')

_WIDTHS = (6, 18, 40, 12, 12, 10, 10, 18, 18)
_TYPE_COL_WIDTH = 40  # 「类型一览」每列 = 一个数据中心的列宽

_TYPE_FILLS = {
  '计划型变更': PatternFill('solid', fgColor='DCE7F3'),    # 蓝
  '非计划型变更': PatternFill('solid', fgColor='FDE9D9'),   # 橙
  '紧急变更': PatternFill('solid', fgColor='F8D7DA'),       # 红
}
_TYPE_FONT_COLORS = {
  '计划型变更': '134B70', '非计划型变更': 'B4651F', '紧急变更': 'B02A37',
}
_TYPE_DEFAULT_FILL = PatternFill('solid', fgColor='EDEDED')  # 未标注/其它 → 灰


def _apply_widths(ws) -> None:
  for i, width in enumerate(_WIDTHS, 1):
    ws.column_dimensions[get_column_letter(i)].width = width


def _write_banner(ws, row: int, text: str, font, fill=None,
                  height: int = 20, ncols: int | None = None) -> int:
  """合并整行写一段标题（园区 / 数据中心 / 标题）。返回下一行行号。"""
  n = ncols or len(COLUMNS)
  cell = ws.cell(row=row, column=1, value=text)
  cell.font = font
  if fill is not None:
    cell.fill = fill
  cell.alignment = _LEFT
  if n > 1:
    ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=n)
  ws.row_dimensions[row].height = height
  return row + 1


def _write_header(ws, row: int) -> None:
  for i, name in enumerate(COLUMNS, 1):
    cell = ws.cell(row=row, column=i, value=name)
    cell.fill = _HEAD_FILL
    cell.font = _HEAD_FONT
    cell.alignment = _CENTER
    cell.border = _BORDER


def _item_values(index: int, item: dict) -> tuple:
  return (
    index,
    item.get('ticketNo', ''),
    item.get('projectName', ''),
    item.get('modifyType', ''),
    item.get('level', ''),
    item.get('stage', ''),
    item.get('specialty', ''),
    item.get('scheduledStart', ''),
    item.get('scheduledEnd', ''),
  )


def _write_item(ws, row: int, values: tuple) -> None:
  for i, value in enumerate(values, 1):
    cell = ws.cell(row=row, column=i, value=value)
    cell.font = _BODY_FONT
    cell.border = _BORDER
    # 维护事项（第 3 列）左对齐长文本，其余居中
    cell.alignment = _WRAP_LEFT if i == 3 else _CENTER


def _build_workbook(snapshot: dict) -> Workbook:
  wb = Workbook()
  overview = wb.active
  overview.title = '变更预报'
  _fill_type_sheet(overview, snapshot)
  detail = wb.create_sheet('变更预报详情')
  _fill_detail_sheet(detail, snapshot)
  return wb


def _fill_detail_sheet(ws, snapshot: dict) -> None:
  """第二张「变更预报详情」：9 列明细，按园区→数据中心分组标题。"""
  day = (snapshot.get('day') or '').strip()
  days = snapshot.get('days') or 7
  label = snapshot.get('label') or snapshot.get('date') or ''
  total = snapshot.get('total', 0)
  generated_at = snapshot.get('generated_at') or ''

  title = f'计划变更 · {day}' if day else f'未来 {days} 天计划变更 · {label}'
  empty_text = f'{day} 无计划变更。' if day else f'未来 {days} 天无计划变更。'

  _apply_widths(ws)
  row = _write_banner(ws, 1, title, _TITLE_FONT, height=26)
  if generated_at:
    row = _write_banner(ws, row, f'生成于 {generated_at} · 共 {total} 项', _META_FONT, height=18)
  else:
    row = _write_banner(ws, row, f'共 {total} 项', _META_FONT, height=18)

  _write_header(ws, row)
  ws.freeze_panes = f'A{row + 1}'
  row += 1

  parks = snapshot.get('parks') or []
  if not parks:
    ws.cell(row=row, column=1, value=empty_text).font = _BODY_FONT
  else:
    for park in parks:
      park_name = park.get('park') or '未标注'
      row = _write_banner(ws, row, f'▍{park_name}（共 {park.get("total", 0)} 项）',
                          _PARK_FONT, fill=_PARK_FILL, height=22)
      for dc in park.get('dcs') or []:
        dc_name = dc.get('dc') or '未标注'
        row = _write_banner(ws, row, f'　▸ {dc_name}（{dc.get("total", 0)} 项）',
                            _DC_FONT, fill=_DC_FILL, height=18)
        for idx, item in enumerate(dc.get('items') or [], 1):
          _write_item(ws, row, _item_values(idx, item))
          row += 1


def _fill_type_sheet(ws, snapshot: dict) -> None:
  """第一张「变更预报」：按园区分块，数据中心各占一列并排，只列维护名称，按变更类型着色。"""
  day = (snapshot.get('day') or '').strip()
  days = snapshot.get('days') or 7
  label = snapshot.get('label') or snapshot.get('date') or ''
  total = snapshot.get('total', 0)
  title = (f'计划变更 · {day} · 共 {total} 项' if day
           else f'未来 {days} 天计划变更 · {label} · 共 {total} 项')

  parks = snapshot.get('parks') or []
  max_cols = max([1, *(len(park.get('dcs') or []) for park in parks)])
  for col in range(1, max_cols + 1):
    ws.column_dimensions[get_column_letter(col)].width = _TYPE_COL_WIDTH

  row = _write_banner(ws, 1, title, _TITLE_FONT, height=26, ncols=max_cols)
  row = _write_banner(
    ws, row, '图例：计划型变更（蓝）  非计划型变更（橙）  紧急变更（红）  其它（灰）',
    _META_FONT, height=18, ncols=max_cols)

  if not parks:
    ws.cell(row=row, column=1,
            value=(f'{day} 无计划变更。' if day else f'未来 {days} 天无计划变更。')).font = _BODY_FONT
    return

  for park in parks:
    dcs = park.get('dcs') or []
    row = _write_banner(ws, row, f'▍{park.get("park") or "未标注"}（共 {park.get("total", 0)} 项）',
                        _PARK_FONT, fill=_PARK_FILL, height=22, ncols=max(1, len(dcs)))
    # 数据中心表头：同一行各占一列
    for col, dc in enumerate(dcs, 1):
      cell = ws.cell(row=row, column=col,
                     value=f'{dc.get("dc") or "未标注"}（{dc.get("total", 0)} 项）')
      cell.font = _DC_FONT
      cell.fill = _DC_FILL
      cell.alignment = _CENTER
      cell.border = _BORDER
    row += 1
    # 事项：各 DC 的第 i 个并排，跨数据中心按行对齐
    max_items = max((len(dc.get('items') or []) for dc in dcs), default=0)
    for i in range(max_items):
      for col, dc in enumerate(dcs, 1):
        items = dc.get('items') or []
        if i >= len(items):
          continue
        mt = (items[i].get('modifyType') or '').strip()
        cell = ws.cell(row=row, column=col,
                       value=(items[i].get('projectName') or '').strip() or '未命名变更')
        cell.fill = _TYPE_FILLS.get(mt, _TYPE_DEFAULT_FILL)
        cell.font = Font(color=_TYPE_FONT_COLORS.get(mt, '4A4A4A'), size=10)
        cell.alignment = _WRAP_LEFT
        cell.border = _BORDER
      row += 1


def to_bytes(snapshot: dict) -> bytes:
  """构建变更预报 xlsx 字节流（不落盘）。"""
  buf = io.BytesIO()
  _build_workbook(snapshot).save(buf)
  return buf.getvalue()
