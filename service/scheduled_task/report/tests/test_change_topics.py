"""年度变更「归因与处置汇总分析」自检（纯 assert，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_change_topics`

守住：变更名称关键词首命中归类、按变更类型分组、其他/未标注计数、确定性建议触发、
空列表降级、确定性（不取全量详情，`detail_rows` 入参被忽略）。
"""

from service.scheduled_task.report.change_topics import CHANGE_ITEM_RULES, analyze


def _list_row(no, name, v2='', legacy=''):
  return {'ticketNo': no, 'projectName': name, 'modifyTypeV2': v2,
          'modifyType': legacy}


def test_item_rules_first_hit():
  assert analyze([_list_row('A', 'UPS年度维护')])['item']['rows'][0]['name'] == '维护保养'
  assert analyze([_list_row('A', '冷机变频改造')])['item']['rows'][0]['name'] == '扩容改造'
  row = _list_row('A', 'A1数据中心M2-304机房机柜上电')
  assert analyze([row])['item']['rows'][0]['name'] == '上电停送电'
  row = _list_row('A', 'UPS故障抢修')
  assert analyze([row])['item']['rows'][0]['name'] == '故障处置'
  row = _list_row('A', '某不相关项目ABC')
  assert analyze([row])['item']['rows'][0]['name'] == '其他'
  row = _list_row('A', '')
  assert analyze([row])['item']['rows'][0]['name'] == '未标注'
  # 关键词顺序：名称同时含「改造」「维护」→ 扩容改造在前
  row = _list_row('A', '空调系统改造维护')
  assert analyze([row])['item']['rows'][0]['name'] == '扩容改造'
  assert [n for n, _ in CHANGE_ITEM_RULES][:3] == ['故障处置', '扩容改造', '上电停送电']


def test_analyze_group_by_type_and_matrix():
  rows = [
    _list_row('P1', 'UPS季度维护', '1'),
    _list_row('P2', '消防月度维护', '1'),
    _list_row('P3', '机房改造', '1'),
    _list_row('E1', '机柜上电', '3'),
    _list_row('E2', '机柜加电', '3'),
    _list_row('U1', '无类型单', ''),
  ]
  ct = analyze(rows)
  assert ct['available'] and ct['n_list'] == 6
  assert [t['name'] for t in ct['types']] == ['计划型变更', '紧急变更', '未标注'], ct['types']
  plan = ct['types'][0]
  assert plan['count'] == 3 and plan['pct'] == 50, plan
  assert plan['items'][0] == {'name': '维护保养', 'count': 2, 'pct': 66.7}, plan['items']
  assert plan['case'] and plan['case']['ticketNo'] in ('P1', 'P2'), plan['case']
  em = ct['types'][1]
  assert em['count'] == 2 and em['items'][0]['name'] == '上电停送电', em['items']
  assert em['case'] and em['case']['项目名称'] == '机柜上电', em['case']
  # 未标注类型：仅含「无类型单」
  unk = ct['types'][2]
  assert unk['count'] == 1 and unk['items'][0]['name'] == '其他', unk
  mi = ct['matrix_item']
  assert mi['rows'] == ['计划型变更', '紧急变更', '未标注'], mi
  assert '维护保养' in mi['cols'] and '上电停送电' in mi['cols'], mi['cols']
  i_maint = mi['cols'].index('维护保养')
  assert mi['matrix'][0][i_maint] == 2 and mi['matrix'][1][i_maint] == 0, mi['matrix']
  # 详情入参被忽略：不再有原因相关键
  assert 'cause' not in ct and 'matrix_cause' not in ct


def test_advice_and_rule_triggers():
  rows = [
    _list_row('P1', 'UPS季度维护', '1'),
    _list_row('E1', '机柜上电', '3'),
    _list_row('X1', '无法归类的名字Q', '2'),
  ]
  ct = analyze(rows)
  txt = '；'.join(ct['advice'])
  assert '计划型变更' in txt and '维护保养' in txt, txt
  assert '紧急变更' in txt and '上电停送电' in txt, txt
  # 分类质量与规则建议已删除（2026-12-31 用户口径）：不再产出 rule_advice
  assert 'rule_advice' not in ct, ct.keys()


def test_empty_degrade_and_detail_ignored():
  empty = analyze([])
  assert empty['available'] is False and empty['types'] == [] and empty['advice'] == []
  rows = [_list_row('P1', 'UPS季度维护', '1')]
  # 传了 detail_rows 也不影响结果（不取全量详情）
  a = analyze(rows)
  b = analyze(rows, [{'ticketNo': 'P1', 'fields': {'变更原因': '按年度维护计划'}}])
  assert a == b


def test_determinism():
  rows = [_list_row('P1', 'UPS季度维护', '1'), _list_row('E1', '机柜上电', '3')]
  assert analyze(rows) == analyze(rows)


def main() -> int:
  tests = [(n, f) for n, f in sorted(globals().items())
           if n.startswith('test_') and callable(f)]
  failed = []
  for name, fn in tests:
    try:
      fn()
      print(f'  OK    {name}')
    except AssertionError as e:
      failed.append(name)
      print(f'  FAIL  {name}: {e}')
    except Exception as e:                        # noqa: BLE001
      failed.append(name)
      print(f'  ERROR {name}: {type(e).__name__}: {e}')
  print(f'\n{len(tests) - len(failed)}/{len(tests)} 通过'
        + (f'，失败：{failed}' if failed else ''))
  return 1 if failed else 0


if __name__ == '__main__':
  raise SystemExit(main())
