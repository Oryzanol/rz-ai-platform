"""变更预报 xlsx 自检（纯 assert、不连库）：
单表分组标题布局 —— 标题 / meta / 列头、园区加粗标题（含项数）、数据中心小标题、
明细 8 列的值与条数、空快照不报错。读回工作簿校验文本与单元格。"""

import io

from openpyxl import load_workbook

from service.scheduled_task.change_forecast import xlsx


def assert_equal(a, b, msg=''):
  assert a == b, f'{msg}：期望 {b!r}，实际 {a!r}'


def assert_true(cond, msg=''):
  assert cond, msg


def _sample() -> dict:
  return {
    'date': '2026-11-27', 'start_date': '2026-11-27', 'end_date': '2026-12-03',
    'label': '2026-11-27 ~ 2026-12-03', 'days': 7,
    'generated_at': '2026-11-27 09:00', 'total': 3, 'truncated': False,
    'parks': [
      {'park': '廊坊园区', 'total': 3, 'dcs': [
        {'dc': 'A1', 'total': 2, 'items': [
          {'ticketNo': 'T-A1-1', 'projectName': '冷塔维护', 'modifyType': '计划型变更',
           'level': '高风险', 'stage': '实施期', 'specialty': '制冷',
           'scheduledStart': '2026-11-28 09:00', 'scheduledEnd': '2026-11-28 12:00'},
          {'ticketNo': 'T-A1-2', 'projectName': 'UPS 检修', 'modifyType': '计划型变更',
           'level': '中风险', 'stage': '等待期', 'specialty': '供配电',
           'scheduledStart': '2026-11-29 10:00', 'scheduledEnd': '2026-11-29 14:00'},
        ]},
        {'dc': 'A2', 'total': 1, 'items': [
          {'ticketNo': 'T-A2-1', 'projectName': '门禁调试', 'modifyType': '紧急变更',
           'level': '低风险', 'stage': '实施期', 'specialty': '智能化',
           'scheduledStart': '2026-11-30 08:00', 'scheduledEnd': '2026-11-30 09:00'},
        ]},
      ]},
    ],
  }


def _texts(ws) -> list[str]:
  out = []
  for row in ws.iter_rows(values_only=True):
    for v in row:
      if isinstance(v, str):
        out.append(v)
  return out


def test_basic():
  data = xlsx.to_bytes(_sample())
  assert_true(bool(data), '应返回非空字节流')
  assert_equal(data[:2], b'PK', 'xlsx 应以 zip 头 PK 开头')

  wb = load_workbook(io.BytesIO(data))
  ws = wb['变更预报详情']
  texts = _texts(ws)

  assert_equal(ws.title, '变更预报详情')
  assert_true(any('未来 7 天计划变更 · 2026-11-27 ~ 2026-12-03' == t for t in texts), '应有标题行')
  assert_true(any('共 3 项' in t and '生成于' in t for t in texts), '应有 meta 行')
  # 列头
  assert_equal([ws.cell(row=3, column=i).value for i in range(1, len(xlsx.COLUMNS) + 1)],
               list(xlsx.COLUMNS))
  assert_true(any('高风险' == t for t in texts), '详情应含变更等级值')
  # 园区 / 数据中心分组标题
  assert_true(any('▍廊坊园区（共 3 项）' in t for t in texts), '应有园区标题（含项数）')
  assert_true(any('▸ A1（2 项）' in t for t in texts), '应有 A1 小标题')
  assert_true(any('▸ A2（1 项）' in t for t in texts), '应有 A2 小标题')

  # 明细：A1 两行，序号按数据中心内 1..n
  ticket_cells = [(ws.cell(row=r, column=2).value, ws.cell(row=r, column=1).value)
                  for r in range(1, ws.max_row + 1)]
  a1 = [pair for pair in ticket_cells if pair[0] in ('T-A1-1', 'T-A1-2')]
  assert_equal(len(a1), 2, 'A1 应有两行明细')
  assert_equal(sorted(n for _, n in a1), [1, 2], 'A1 序号应为 1..2')
  a2 = [pair for pair in ticket_cells if pair[0] == 'T-A2-1']
  assert_equal(len(a2), 1, 'A2 应有一行明细')
  assert_equal(a2[0][1], 1, 'A2 序号从 1 开始（按数据中心内重排）')

  # 冻结窗格在列头下一行
  assert_equal(ws.freeze_panes, 'A4')


def test_empty():
  snap = {'date': '2026-11-27', 'start_date': '2026-11-27', 'end_date': '2026-12-03',
          'label': '2026-11-27 ~ 2026-12-03', 'days': 7,
          'generated_at': '2026-11-27 09:00', 'total': 0, 'parks': []}
  data = xlsx.to_bytes(snap)  # 不报错
  wb = load_workbook(io.BytesIO(data))
  texts = _texts(wb.active)
  assert_true(any('未来 7 天无计划变更。' == t for t in texts), '空快照应写无变更说明')


def test_day():
  snap = _sample()
  snap['day'] = '2026-11-28'
  wb = load_workbook(io.BytesIO(xlsx.to_bytes(snap)))
  assert_true(any('计划变更 · 2026-11-28' == t for t in _texts(wb['变更预报详情'])),
              '按天标题应含所选日期')


def test_day_empty():
  snap = {'days': 7, 'day': '2026-12-05', 'generated_at': '2026-11-27 09:00',
          'total': 0, 'parks': []}
  wb = load_workbook(io.BytesIO(xlsx.to_bytes(snap)))
  assert_true(any('2026-12-05 无计划变更。' == t for t in _texts(wb.active)), '按天空态文案')


def test_type_sheet():
  snap = _sample()
  snap['day'] = '2026-11-28'
  wb = load_workbook(io.BytesIO(xlsx.to_bytes(snap)))
  assert_true('变更预报' in wb.sheetnames, '应含第一张「变更预报」sheet')
  assert_equal(wb.sheetnames[0], '变更预报', '类型一览应是第一个 sheet')
  assert_equal(wb.sheetnames[1], '变更预报详情', '明细应是第二个 sheet')
  ws = wb['变更预报']

  def _cell(v):
    for r in ws.iter_rows():
      for c in r:
        if c.value == v:
          return c
    return None

  blue = _cell('冷塔维护')    # 计划型变更
  red = _cell('门禁调试')     # 紧急变更
  assert_true(blue and blue.fill.fgColor.rgb.endswith('DCE7F3'), '计划型变更应为蓝色填充')
  assert_true(red and red.fill.fgColor.rgb.endswith('F8D7DA'), '紧急变更应为红色填充')

  # 数据中心各占一列并排：A1 / A2 表头同行不同列
  a1 = _cell('A1（2 项）')
  a2 = _cell('A2（1 项）')
  assert_true(a1 and a2, '应有 A1 / A2 数据中心表头')
  assert_equal(a1.row, a2.row, 'A1 / A2 表头应在同一行')
  assert_true(a1.column != a2.column, 'A1 / A2 表头应在不同列')
  # 维护事项跨数据中心按行对齐：冷塔维护（A1 首项）/ 门禁调试（A2 首项）同行不同列
  assert_equal(blue.row, red.row, '冷塔维护 / 门禁调试 应在同一行')
  assert_true(blue.column != red.column, '冷塔维护 / 门禁调试 应在不同列')


def main():
  test_basic()
  test_empty()
  test_day()
  test_day_empty()
  test_type_sheet()
  print('变更预报 xlsx 自检通过')


if __name__ == '__main__':
  main()
