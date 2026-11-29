"""变更预报快照 → 表格图片（飞书群推送用）。

版式与同名 xlsx 的「变更预报」sheet 一致：每园区一块，数据中心各占一列并排、维护事项
在各自列内向下排列并按行对齐，按变更类型着色。颜色复用 `xlsx` 里同一套 hex。
"""

import html as _html

from service.feishu.table_image import render_table_png

_TYPE_BG = {'计划型变更': '#DCE7F3', '非计划型变更': '#FDE9D9', '紧急变更': '#F8D7DA'}
_TYPE_FG = {'计划型变更': '#134B70', '非计划型变更': '#B4651F', '紧急变更': '#B02A37'}
_TYPE_DEFAULT_BG = '#EDEDED'
_TYPE_DEFAULT_FG = '#4A4A4A'

_EXTRA_CSS = """
h1.title { text-align: center; }
div.meta { text-align: center; }
div.empty { text-align: center; }
table.park { margin: 0 0 18px; }
td.band { background: #134b70; color: #ffffff; font-weight: 700; font-size: 14px;
          padding: 10px 12px; text-align: center; border: none; }
td.cell { text-align: left; vertical-align: top; border: 1px solid #ffffff; }
td.empty-cell { background: #fafbfc; border: 1px solid #ffffff; }
div.cname { font-size: 13px; font-weight: 600; line-height: 1.45; }
div.csub { font-size: 10px; color: #6b7a8d; margin-top: 3px; }
"""

# ── 概览：固定等宽列 + 单行（不换行），避免列宽参差与一项占多行 ────────────────
_OVERVIEW_COL_PX = 240

_OVERVIEW_CSS = """
h1.title { text-align: center; }
div.meta { text-align: center; }
div.empty { text-align: center; }
table.park { width: auto; table-layout: fixed; margin: 0 0 18px; }
td.band { background: #134b70; color: #ffffff; font-weight: 700; font-size: 14px;
          padding: 10px 12px; text-align: center; border: none; }
td.cell { text-align: left; vertical-align: middle; border: 1px solid #ffffff;
          padding: 6px 9px; }
td.empty-cell { background: #fafbfc; border: 1px solid #ffffff; }
th { white-space: nowrap; }
div.cname { font-size: 13px; font-weight: 600; line-height: 1.3;
            white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
"""


def _esc(value) -> str:
  return _html.escape('' if value is None else str(value))


def _metrics(payload: dict) -> tuple[int, int]:
  parks = payload.get('parks') or []
  max_cols = max([1, *(len(p.get('dcs') or []) for p in parks)])
  width = max(900, min(1600, 360 + 320 * max_cols))
  rows = sum(max((len(dc.get('items') or []) for dc in (p.get('dcs') or [])), default=0)
             for p in parks)
  height = 200 + len(parks) * 80 + rows * 72
  return width, height


def build_html(payload: dict) -> str:
  """把快照渲染成表格 HTML（纯函数，测试断言它）。"""
  parks = payload.get('parks') or []
  day = (payload.get('day') or '').strip()
  days = payload.get('days') or 7
  label = payload.get('label') or payload.get('date') or ''
  total = payload.get('total', 0)
  generated_at = payload.get('generated_at') or ''
  title = f'计划变更 · {day}' if day else f'未来 {days} 天计划变更 · {label}'

  meta = f'共 {total} 项' + (f' · 生成于 {generated_at}' if generated_at else '')
  parts = [f'<h1 class="title">{_esc(title)}</h1>', f'<div class="meta">{_esc(meta)}</div>']

  if not parks:
    empty = f'{day} 无计划变更。' if day else '明日无计划变更。'
    parts.append(f'<div class="empty">{_esc(empty)}</div>')
    return '\n'.join(parts)

  for park in parks:
    dcs = park.get('dcs') or []
    ncol = max(1, len(dcs))
    parts.append('<table class="park">')
    parts.append(
      f'<tr><td class="band" colspan="{ncol}">'
      f'{_esc(park.get("park") or "未标注")}（共 {park.get("total", 0)} 项）</td></tr>')
    if dcs:
      head = ''.join(f'<th>{_esc(dc.get("dc") or "未标注")}（{dc.get("total", 0)} 项）</th>'
                     for dc in dcs)
    else:
      head = '<th>未标注</th>'
    parts.append(f'<tr>{head}</tr>')

    max_items = max((len(dc.get('items') or []) for dc in dcs), default=0)
    for i in range(max_items):
      cells = []
      for dc in dcs:
        items = dc.get('items') or []
        if i >= len(items):
          cells.append('<td class="cell empty-cell"></td>')
          continue
        item = items[i]
        modify_type = (item.get('modifyType') or '').strip()
        bg = _TYPE_BG.get(modify_type, _TYPE_DEFAULT_BG)
        fg = _TYPE_FG.get(modify_type, _TYPE_DEFAULT_FG)
        name = _esc(item.get('projectName') or '未命名变更')
        sub = _esc(item.get('ticketNo') or '')
        cells.append(
          f'<td class="cell" style="background:{bg};color:{fg}">'
          f'<div class="cname">{name}</div><div class="csub">{sub}</div></td>')
      parts.append(f'<tr>{"".join(cells)}</tr>')
    parts.append('</table>')

  return '\n'.join(parts)


def to_bytes(payload: dict) -> bytes:
  """渲染变更预报表格图片（PNG 字节流）。"""
  width_px, height_px = _metrics(payload)
  return render_table_png(build_html(payload), width_px=width_px, height_px=height_px,
                          extra_css=_EXTRA_CSS)


# ── 概览：沿用原并排网格（每行对齐），只列变更项名称、去掉工单编号 ─────────────

def build_overview_html(payload: dict) -> str:
  """概览版：每园区一张表，数据中心各占一列并排、变更项按行对齐（不显示工单号）。"""
  parks = payload.get('parks') or []
  days = payload.get('days') or 7
  day = (payload.get('day') or '').strip()
  label = payload.get('label') or payload.get('date') or ''
  total = payload.get('total', 0)
  generated_at = payload.get('generated_at') or ''
  # 按天裁剪过的 payload 带 `day`，标题必须写当天，不能沿用整窗的「未来 N 天」
  title = f'计划变更概览 · {day}' if day else f'未来 {days} 天计划变更概览 · {label}'
  meta = f'共 {total} 项' + (f' · 生成于 {generated_at}' if generated_at else '')
  parts = [f'<h1 class="title">{_esc(title)}</h1>', f'<div class="meta">{_esc(meta)}</div>']

  if not parks:
    empty = f'{day} 无计划变更。' if day else '无计划变更。'
    parts.append(f'<div class="empty">{_esc(empty)}</div>')
    return '\n'.join(parts)

  for park in parks:
    dcs = park.get('dcs') or []
    ncol = max(1, len(dcs))
    parts.append('<table class="park">')
    # 固定等宽列（跨园区一致），杜绝「每列宽度不一样」
    parts.append('<colgroup>'
                 + ''.join(f'<col style="width:{_OVERVIEW_COL_PX}px">' for _ in range(ncol))
                 + '</colgroup>')
    parts.append(
      f'<tr><td class="band" colspan="{ncol}">'
      f'{_esc(park.get("park") or "未标注")}（共 {park.get("total", 0)} 项）</td></tr>')
    if dcs:
      head = ''.join(f'<th>{_esc(dc.get("dc") or "未标注")}（{dc.get("total", 0)} 项）</th>'
                     for dc in dcs)
    else:
      head = '<th>未标注</th>'
    parts.append(f'<tr>{head}</tr>')

    max_items = max((len(dc.get('items') or []) for dc in dcs), default=0)
    for i in range(max_items):
      cells = []
      for dc in dcs:
        items = dc.get('items') or []
        if i >= len(items):
          cells.append('<td class="cell empty-cell"></td>')
          continue
        item = items[i]
        mt = (item.get('modifyType') or '').strip()
        bg = _TYPE_BG.get(mt, _TYPE_DEFAULT_BG)
        fg = _TYPE_FG.get(mt, _TYPE_DEFAULT_FG)
        name = _esc(item.get('projectName') or '未命名变更')
        cells.append(
          f'<td class="cell" style="background:{bg};color:{fg}">'
          f'<div class="cname">{name}</div></td>')
      parts.append(f'<tr>{"".join(cells)}</tr>')
    parts.append('</table>')

  return '\n'.join(parts)


def _overview_metrics(payload: dict) -> tuple[int, int]:
  parks = payload.get('parks') or []
  max_cols = max([1, *(len(p.get('dcs') or []) for p in parks)])
  width = max(900, 56 + _OVERVIEW_COL_PX * max_cols + 40)
  rows = sum(max((len(dc.get('items') or []) for dc in (p.get('dcs') or [])), default=0)
             for p in parks)
  height = 200 + len(parks) * 80 + rows * 38
  return width, height


def overview_to_bytes(payload: dict) -> bytes:
  """渲染变更预报概览图（并排网格、固定等宽列、单项单行、只列变更项、无工单号）。"""
  width_px, height_px = _overview_metrics(payload)
  return render_table_png(build_overview_html(payload), width_px=width_px,
                          height_px=height_px, extra_css=_OVERVIEW_CSS, scale=1.5)


# ── 详情：一行一项的清单（园区色带 + 数据中心纵向合并 + 全字段） ───────────────

_DETAIL_CSS = """
h1.title { text-align: center; }
div.meta { text-align: center; }
div.empty { text-align: center; }
table.grid { table-layout: auto; }
td { text-align: left; }
th { text-align: left; }
td.band { background: #134b70; color: #ffffff; font-weight: 700; font-size: 13px;
          text-align: center; padding: 8px 12px; border: none; }
td.dc { font-weight: 700; color: #134b70; background: #f4f8fd;
        text-align: left; vertical-align: middle; }
"""

_DETAIL_COLUMNS = ('序号', '工单号', '维护事项', '变更类型', '变更等级', '阶段', '专业',
                   '计划开始', '计划结束')


def build_detail_html(payload: dict) -> str:
  """详情版：一行一项，园区色带 + 数据中心纵向合并 + 序号/工单号/事项/类型/等级/阶段/专业/计划时间。"""
  parks = payload.get('parks') or []
  days = payload.get('days') or 7
  day = (payload.get('day') or '').strip()
  label = payload.get('label') or payload.get('date') or ''
  total = payload.get('total', 0)
  generated_at = payload.get('generated_at') or ''
  title = f'计划变更明细 · {day}' if day else f'未来 {days} 天计划变更明细 · {label}'
  meta = f'共 {total} 项' + (f' · 生成于 {generated_at}' if generated_at else '')
  parts = [f'<h1 class="title">{_esc(title)}</h1>', f'<div class="meta">{_esc(meta)}</div>']

  if not parks:
    empty = f'{day} 无计划变更。' if day else '无计划变更。'
    parts.append(f'<div class="empty">{_esc(empty)}</div>')
    return '\n'.join(parts)

  parts.append('<table class="grid">')
  parts.append('<tr><th>数据中心</th>'
               + ''.join(f'<th>{_esc(c)}</th>' for c in _DETAIL_COLUMNS) + '</tr>')
  for park in parks:
    dcs = park.get('dcs') or []
    park_total = sum(len(dc.get('items') or []) for dc in dcs)
    parts.append(f'<tr><td class="band" colspan="{1 + len(_DETAIL_COLUMNS)}">'
                 f'{_esc(park.get("park") or "未标注")}（共 {park_total} 项）</td></tr>')
    for dc in dcs:
      items = dc.get('items') or []
      for j, it in enumerate(items):
        cells = []
        if j == 0:
          cells.append(f'<td class="dc" rowspan="{len(items)}">'
                       f'{_esc(dc.get("dc") or "未标注")}</td>')
        mt = (it.get('modifyType') or '').strip()
        bg = _TYPE_BG.get(mt, _TYPE_DEFAULT_BG)
        fg = _TYPE_FG.get(mt, _TYPE_DEFAULT_FG)
        cells.append(f'<td>{j + 1}</td>')
        cells.append(f'<td>{_esc(it.get("ticketNo") or "")}</td>')
        cells.append(f'<td>{_esc(it.get("projectName") or "未命名变更")}</td>')
        cells.append(f'<td style="background:{bg};color:{fg}">{_esc(mt or "—")}</td>')
        cells.append(f'<td>{_esc(it.get("level") or "")}</td>')
        cells.append(f'<td>{_esc(it.get("stage") or "")}</td>')
        cells.append(f'<td>{_esc(it.get("specialty") or "")}</td>')
        cells.append(f'<td>{_esc(it.get("scheduledStart") or "")}</td>')
        cells.append(f'<td>{_esc(it.get("scheduledEnd") or "")}</td>')
        parts.append(f'<tr>{"".join(cells)}</tr>')
  parts.append('</table>')
  return '\n'.join(parts)


def _detail_metrics(payload: dict) -> tuple[int, int]:
  parks = payload.get('parks') or []
  n = sum(len(dc.get('items') or []) for p in parks for dc in (p.get('dcs') or []))
  width = 1780
  height = 140 + n * 40 + len(parks) * 40
  return width, height


def detail_to_bytes(payload: dict) -> bytes:
  """渲染变更预报详情清单图（一行一项，可能很高，故用 1.5 倍栅格）。"""
  width_px, height_px = _detail_metrics(payload)
  return render_table_png(build_detail_html(payload), width_px=width_px,
                          height_px=height_px, extra_css=_DETAIL_CSS, scale=1.5)
