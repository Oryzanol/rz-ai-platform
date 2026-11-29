"""变更预报图片 HTML 自检（纯 assert、不调 WeasyPrint）：标题 / 园区色带 /
数据中心表头并排 / 变更类型配色 / 空态文案。"""

from service.scheduled_task.change_forecast import png


def _sample() -> dict:
  return {
    'date': '2026-11-27', 'label': '2026-11-27 ~ 2026-12-03', 'days': 7,
    'generated_at': '2026-11-27 09:00', 'total': 3,
    'parks': [
      {'park': '廊坊园区', 'total': 3, 'dcs': [
        {'dc': 'A1', 'total': 2, 'items': [
          {'ticketNo': 'T-A1-1', 'projectName': '冷塔维护', 'modifyType': '计划型变更',
           'level': '高风险', 'stage': '实施期', 'specialty': '制冷'},
          {'ticketNo': 'T-A1-2', 'projectName': 'UPS 检修', 'modifyType': '计划型变更'},
        ]},
        {'dc': 'A2', 'total': 1, 'items': [
          {'ticketNo': 'T-A2-1', 'projectName': '门禁调试', 'modifyType': '紧急变更'},
        ]},
      ]},
    ],
  }


def test_basic():
  html = png.build_html(_sample())
  assert '未来 7 天计划变更 · 2026-11-27 ~ 2026-12-03' in html, '应有标题'
  assert '廊坊园区（共 3 项）' in html, '应有园区色带'
  assert 'A1（2 项）' in html and 'A2（1 项）' in html, '应有数据中心表头'
  assert '冷塔维护' in html and '门禁调试' in html, '应有维护事项'
  # 变更类型配色：计划型蓝 / 紧急红
  assert '#DCE7F3' in html, '计划型应为浅蓝底'
  assert '#F8D7DA' in html, '紧急应为红底'


def test_day_title():
  snap = _sample()
  snap['day'] = '2026-11-28'
  assert '计划变更 · 2026-11-28' in png.build_html(snap), '按天标题'


def test_empty():
  html = png.build_html({'days': 7, 'total': 0, 'parks': []})
  assert '明日无计划变更' in html, '空态文案'


def test_overview():
  html = png.build_overview_html(_sample())
  assert '未来 7 天计划变更概览 · 2026-11-27 ~ 2026-12-03' in html, '概览标题'
  assert '廊坊园区（共 3 项）' in html, '概览园区色带'
  assert 'A1（2 项）' in html and 'A2（1 项）' in html, '概览数据中心表头'
  assert '冷塔维护' in html and '门禁调试' in html, '概览应有变更项名称'
  # 只显示变更项：不应带工单号
  assert 'T-A1-1' not in html and 'T-A2-1' not in html, '概览只列变更项、不列工单号'
  # 园区表左对齐（不居中，只有标题/色带居中）
  assert 'margin: 0 0 18px' in png._OVERVIEW_CSS, '园区表应左对齐'
  assert 'margin: 0 auto' not in png._OVERVIEW_CSS, '园区表不应水平居中'
  assert png._overview_metrics({'parks': []})[0] >= 900, '概览页面宽度需容下标题'


def test_day_titles():
  """按天裁剪的 payload 带 `day`：概览/详情标题都必须写当天，不能沿用「未来 N 天」。"""
  snap = _sample()
  snap['day'] = '2026-11-28'
  overview = png.build_overview_html(snap)
  assert '计划变更概览 · 2026-11-28' in overview, '概览按天标题'
  assert '未来 7 天' not in overview, '概览不应再写未来 N 天'
  detail = png.build_detail_html(snap)
  assert '计划变更明细 · 2026-11-28' in detail, '详情按天标题'
  assert '未来 7 天' not in detail, '详情不应再写未来 N 天'


def test_empty_day():
  snap = {'day': '2026-11-28', 'days': 7, 'total': 0, 'parks': []}
  assert '2026-11-28 无计划变更' in png.build_overview_html(snap), '概览按天空态'
  assert '2026-11-28 无计划变更' in png.build_detail_html(snap), '详情按天空态'


def test_detail():
  html = png.build_detail_html(_sample())
  assert '未来 7 天计划变更明细 · 2026-11-27 ~ 2026-12-03' in html, '详情标题'
  assert '工单号' in html and '变更类型' in html and '变更等级' in html, '详情表头'
  assert '计划开始' in html
  assert '高风险' in html, '详情应含变更等级值'
  # 与 xlsx 明细列对齐：序号 / 维护事项 / 阶段 / 专业
  for col in ('序号', '维护事项', '阶段', '专业'):
    assert col in html, f'详情应含列 {col}'
  assert '实施期' in html and '制冷' in html, '详情应含阶段/专业值'
  assert 'rowspan="2"' in html, '数据中心纵向合并'
  assert 'T-A1-1' in html and 'UPS 检修' in html, '详情应含工单号与维护事项'
  assert '#F8D7DA' in html, '详情紧急类型配色'


def main():
  test_basic()
  test_day_title()
  test_empty()
  test_overview()
  test_day_titles()
  test_empty_day()
  test_detail()
  print('变更预报图片 self-check 通过')


if __name__ == '__main__':
  main()
