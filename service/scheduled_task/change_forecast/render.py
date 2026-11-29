"""变更预报渲染：飞书卡片正文（按园区）+ 运行摘要文本。"""

from __future__ import annotations


def _item_line(idx: int, it: dict) -> str:
  window = (f"{it['scheduledStart']} ~ {it['scheduledEnd']}"
            if it.get('scheduledStart') else '时间未标注')
  head = f"{idx}. {it['ticketNo'] or '（无工单号）'} {it['projectName'] or '（无事项）'}"
  tags = f"{it.get('modifyType') or '未标注'} · {it.get('stage') or '未标注'} · {it.get('specialty') or '未标注'}"
  return '\n'.join('   ' + line for line in (head, tags, window))


def park_markdown(park_block: dict, date: str) -> str:
  """单园区飞书卡片正文。"""
  park = park_block.get('park') or '未知园区'
  total = park_block.get('total', 0)
  lines = [f"**{date} 变更预报 · {park}**（共 {total} 条）"]
  if not total:
    lines.append('明日无计划变更。')
    return '\n'.join(lines)
  for dc in park_block.get('dcs') or []:
    lines.append('')
    lines.append(f"**{dc.get('dc') or '未标注'}**（{dc.get('total', 0)} 条）")
    for idx, it in enumerate(dc.get('items') or [], start=1):
      lines.append(_item_line(idx, it))
  return '\n'.join(lines)


def summary_text(payload: dict) -> str:
  """运行记录/通知用的简短摘要。"""
  date = payload.get('date', '')
  total = payload.get('total', 0)
  if not total:
    return f'《变更预报》{date}：明日无计划变更。'
  counts = ' · '.join(f"{p['park']} {p['total']}" for p in payload.get('parks') or [])
  return f'《变更预报》{date}：共 {total} 条明日计划变更（实施期/等待期）。{counts}'
