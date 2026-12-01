"""日常变更统计 → 表格图片（飞书群推送用）。

版式与 `xlsx.to_bytes_grouped` 的分组形态一致：园区色带整行 + 每个数据中心「首列纵向
合并（rowspan）」+ 13 列明细（末两列等级匹配、多人作业）；重点列按值上底色。色值复用 `xlsx`。
"""

import html as _html

from service.feishu.table_image import render_table_png
from service.scheduled_task.change_notice import xlsx
from service.scheduled_task.change_notice.build import group_view

_COLS = xlsx._GROUP_DETAIL_COLUMNS
_NCOL = 1 + len(_COLS)

_EXTRA_CSS = """
h1.title { text-align: center; }
div.meta { text-align: center; }
div.empty { text-align: center; }
table.grid { table-layout: auto; }
td { text-align: left; }
th { text-align: left; }
td.band { color: #ffffff; font-weight: 700; font-size: 13px; text-align: center;
          padding: 9px 12px; border: none; }
td.dc { font-weight: 700; color: #134b70; background: #f4f8fd;
        text-align: left; vertical-align: middle; }
"""


def _esc(value) -> str:
  return _html.escape('' if value is None else str(value))


def _tone(column: str, value) -> str:
  code = xlsx._TONE_FILLS.get(column, {}).get(str(value))
  return f'background:#{code};' if code else ''


def _metrics(rows: list[dict]) -> tuple[int, int]:
  width = 1560
  height = 200 + len(rows) * 46
  return width, height


def build_html(rows: list[dict], title: str = '', period: str = '') -> str:
  """把统计明细渲染成表格 HTML（纯函数，测试断言它）。"""
  rows = [group_view(r) for r in rows]
  head = f'{title or xlsx.DETAIL_SHEET} · {period}' if period else (title or xlsx.DETAIL_SHEET)
  parts = [f'<h1 class="title">{_esc(head)}</h1>',
           f'<div class="meta">{_esc(f"共 {len(rows)} 条")}</div>']
  if not rows:
    parts.append('<div class="empty">本日无变更记录。</div>')
    return '\n'.join(parts)

  parks = xlsx._group_by_park_dc(rows)
  order = sorted(parks, key=lambda p: (-sum(len(v) for v in parks[p].values()), p))
  parts.append('<table class="grid">')
  parts.append('<tr><th>数据中心</th>'
               + ''.join(f'<th>{_esc(c)}</th>' for c in _COLS) + '</tr>')

  for idx, park in enumerate(order):
    dcs = parks[park]
    total = sum(len(v) for v in dcs.values())
    color = xlsx._PARK_HEADER_COLORS[idx % len(xlsx._PARK_HEADER_COLORS)]
    parts.append(f'<tr><td class="band" colspan="{_NCOL}" style="background:#{color}">'
                 f'{_esc(park)}（共 {total} 条）</td></tr>')
    for dc in sorted(dcs, key=xlsx._natural_key):
      items = dcs[dc]
      for j, data in enumerate(items):
        cells = []
        if j == 0:
          cells.append(f'<td class="dc" rowspan="{len(items)}">{_esc(dc)}</td>')
        for column in _COLS:
          value = data.get(column, '')
          cells.append(f'<td style="{_tone(column, value)}">{_esc(value)}</td>')
        parts.append(f'<tr>{"".join(cells)}</tr>')

  parts.append('</table>')
  return '\n'.join(parts)


def to_bytes(rows: list[dict], title: str = '', period: str = '') -> bytes:
  """渲染变更统计表格图片（PNG 字节流）。"""
  width_px, height_px = _metrics(rows)
  return render_table_png(build_html(rows, title, period), width_px=width_px,
                          height_px=height_px, extra_css=_EXTRA_CSS)
