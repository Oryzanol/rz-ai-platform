"""故障详情文本聚合分析的自检（纯 Python，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_breakdown_topics`

**不依赖外部数据/网络**。覆盖：

1. **降级**：0 条有效详情 / 全部取数失败 → `available=False`，`failed_n` 如实计数；
   error 行跳过、空 fields 跳过、重复 ticketNo 首条优先。
2. **原因/结果归类**：有序关键词首命中、未标注（空）与未归类（无命中）分开计数，
   占比分母＝有值文本数；叙述前缀（现场人员/经检查…）先剥掉，不把设备问题抢到
   「人员/操作」；「无需处置」动作桶与未归类分开。
3. **设备类型归类**：`topic_text` 固定按设备类型顺序、`其他` 不进；
   原因/结果热力行＝详情单数前 ROSE_TOP_N 的设备类型（其余进 `rest`）。
4. **园区针对性**：主导类型、top_diff 跳过「其他/未标注」与阈值。
5. **整体总结**：设备类型 Top3、主因/主结果、0–1 级计数与三条规则建议。
6. **多标签**：`_classify_all` 按规则序返回全部命中桶、主因仍取首命中；
   `_aggregate` 追加次因分布 / 多原因单数占比 / 平均命中类数 / 多标签样例（旧键不变）。
7. **重复故障集中分析**：簇匹配（园区 + 设备类型 + 发生地点，空白归一）、次数取 stats、
   日期解析与跨度、原因/处置/备件/品牌聚合、四档优先级判据边界、
   台账缺口、空详情/无簇降级。
8. **三块底色面板**：5.1 / 5.2 / 5.3 各包一块不同底色面板（蓝 / 绿 / 橙，顺序固定），
   `RZ_CSS` 带三 class、`print-color-adjust: exact` 与 `break-inside: avoid`。
"""

from service.scheduled_task.report.breakdown_topics import (
  BREAKDOWN_CAUSE_MEANINGS, BREAKDOWN_CAUSE_RULES, BREAKDOWN_RESULT_MEANINGS,
  BREAKDOWN_RESULT_RULES, NO_ACTION_RULES, RESULT_NO_ACTION, RESULT_UNKNOWN,
  ROSE_TOP_N, _RECURRENCE_LEDGER_GAPS, _RECURRENCE_MIN_COUNT, _RECURRENCE_TOP_N,
  _RECURRENCE_PRIORITY_CODES,
  _aggregate, _category_advice, _classify_all, _classify_text, _clean_text,
  _parse_dt, _park_block, _recurrence_advice, _recurrence_block,
  _recurrence_priority, _result_bucket, _result_text, analyze,
)


def _row(no: str, etype: str = '', cause: str = '', process: str = '',
         summary: str = '', spare: str = '', level: str = '2', park: str = '',
         desc: str = '', name: str = '') -> dict:
  fields = {'故障名称': name or f'故障-{no}', '设备类型': etype, '原因分析': cause,
            '处置过程': process, '处置总结': summary, '更换备件': spare,
            '故障级别': level, '故障描述': desc}
  return {'ticketNo': no, 'fields': fields, 'park': park}


def _rec_row(no: str, etype: str = 'UPS蓄电池', site: str = 'A101机房',
             when: str = '2026-01-01', cause: str = '市电停电',
             process: str = '更换备件', spare: str = '', level: str = '2',
             park: str = '廊坊园区', brand: str = '', model: str = '',
             handler: str = '', occurred: str = '', minutes=None) -> dict:
  r = _row(no, etype, cause=cause, process=process, spare=spare, level=level,
           park=park)
  r['fields'].update({'发生地点': site, '发生时间': when, '设备品牌': brand,
                      '设备型号': model, '受理人': handler})
  if occurred:
    r['occurred'] = occurred
  if minutes is not None:
    r['minutes'] = minutes
  return r


def test_empty_and_all_failed_degrade() -> None:
  for got, failed in ((analyze([]), 0), (analyze(None), 0),
                      (analyze([{'ticketNo': 'T-1', 'error': '超时', 'fields': {}},
                                {'ticketNo': 'T-2', 'fields': {}}]), 1)):
    assert got['available'] is False
    assert got['n_details'] == 0
    assert got['failed_n'] == failed
    assert got['recurrence']['available'] is False


def test_prefix_stripping_avoids_misclassification() -> None:
  assert _clean_text('现场人员查看电压异常') == '查看电压异常'
  assert _classify_text('检查发现电压异常', BREAKDOWN_CAUSE_RULES) == '供电异常'
  assert _classify_text('现场检查发现漏水', BREAKDOWN_CAUSE_RULES) == '环境因素'
  assert _classify_text('现场人员查看，参数被修改', BREAKDOWN_CAUSE_RULES) == '人员操作/配置'
  assert _classify_text('温度过高导致模块损坏', BREAKDOWN_CAUSE_RULES) == '备件/元件故障'
  assert _classify_text('市电停电导致跳闸', BREAKDOWN_CAUSE_RULES) == '供电异常'


def test_same_ticket_no_different_id_counted_separately():
  """同编号多单（ticketId 不同）各算一单；同 ticketId 才去重。"""
  rows = [
    {**_row('T-1', cause='电源模块故障', summary='更换电源模块'), 'ticketId': 'id-a'},
    {**_row('T-1', cause='线路松动', summary='紧固接线'), 'ticketId': 'id-b'},
    {**_row('T-1', cause='其他原因', summary='其他'), 'ticketId': 'id-a'},
  ]
  out = analyze(rows)
  assert out['n_details'] == 2, out['n_details']


def test_rule_tables_cover_meaning_keys() -> None:
  assert len(BREAKDOWN_CAUSE_RULES) == 9
  assert {n for n, _ in BREAKDOWN_CAUSE_RULES} == set(BREAKDOWN_CAUSE_MEANINGS)
  assert len(BREAKDOWN_RESULT_RULES) == 6
  assert ({n for n, _ in BREAKDOWN_RESULT_RULES} | {RESULT_NO_ACTION, RESULT_UNKNOWN}
          == set(BREAKDOWN_RESULT_MEANINGS))
  assert RESULT_NO_ACTION not in [n for n, _ in BREAKDOWN_RESULT_RULES]


def test_cause_aggregation_counts_and_shares() -> None:
  texts = ['市电停电导致跳闸', '设备长期运行老化', '', '无明显规律待观察',
           '继电器损坏', '现场人员查看，参数被修改']
  agg = _aggregate(texts, BREAKDOWN_CAUSE_RULES)
  assert agg['总数'] == 6
  assert agg['未标注'] == 1
  assert agg['可归类'] == 4
  assert agg['未归类'] == 1
  assert agg['未归类占比'] == 20
  names = [it['name'] for it in agg['items']]
  assert names == ['供电异常', '设备老化/磨损', '备件/元件故障', '人员操作/配置']
  assert all(it['count'] == 1 and it['share'] == 20 for it in agg['items'])
  assert agg['未归类样例'] == [{'text': '无明显规律待观察', 'count': 1}]


def test_result_aggregation_actions_and_no_action() -> None:
  assert _result_text({'处置过程': '更换', '处置总结': '正常', '更换备件': '风机'}) == '更换；正常；风机'
  assert _result_text({'处置过程': '  ', '处置总结': '已恢复'}) == '已恢复'
  assert _result_bucket('更换设备并更换备件', BREAKDOWN_RESULT_RULES, NO_ACTION_RULES) == '更换设备'
  assert _result_bucket('更换UPS蓄电池', BREAKDOWN_RESULT_RULES, NO_ACTION_RULES) == '更换备件'
  assert _result_bucket('现场复位后恢复正常', BREAKDOWN_RESULT_RULES, NO_ACTION_RULES) == '复位重启'
  assert _result_bucket('设备运行正常', BREAKDOWN_RESULT_RULES, NO_ACTION_RULES) == '无需处置'
  assert _result_bucket('已恢复正常', BREAKDOWN_RESULT_RULES, NO_ACTION_RULES) == '无需处置'
  assert _result_bucket('abcxyz', BREAKDOWN_RESULT_RULES, NO_ACTION_RULES) is None
  agg = _aggregate(['更换备件', '设备运行正常', '', 'abcxyz', '已恢复'],
                   BREAKDOWN_RESULT_RULES, NO_ACTION_RULES)
  assert agg['总数'] == 5
  assert agg['未标注'] == 1
  assert agg['可归类'] == 3
  assert agg['未归类'] == 1
  assert agg['未归类占比'] == 25
  assert agg['items'] == [{'name': '无需处置', 'count': 2, 'share': 50},
                          {'name': '更换备件', 'count': 1, 'share': 25}]
  assert agg['未归类样例'] == [{'text': 'abcxyz', 'count': 1}]


def test_analyze_structure() -> None:
  stats = {'breakdown_topics': {
    'total': 6,
    'types': [
      {'name': 'UPS蓄电池', 'count': 3, 'share': 50, 'group': '供配电'},
      {'name': '精密空调', 'count': 2, 'share': 33.3, 'group': '制冷'},
      {'name': '其他', 'count': 1, 'share': 16.7, 'group': '智能化'},
    ],
    'unclassified': 0, 'unclassified_top_names': []}}
  rows = [
    _row('T-1', 'UPS蓄电池', cause='蓄电池老化', process='更换蓄电池', level='2',
         park='廊坊园区', desc='A' * 10),
    _row('T-2', 'UPS蓄电池', cause='市电停电导致掉电', summary='设备运行正常', level='1',
         park='廊坊园区'),
    _row('T-3', 'UPS蓄电池', cause='原因不明', level='3', park='廊坊园区'),
    _row('T-1', 'UPS蓄电池', cause='另一条重复编号', level='2', park='廊坊园区'),
    _row('T-4', '精密空调', cause='温度过高', process='清洁滤网', level='2', park='佛山园区'),
    _row('T-5', '精密空调', cause='风机损坏', process='更换风机', level='2', park='佛山园区'),
    {'ticketNo': 'T-9', 'error': '超时', 'fields': {}},
  ]
  res = analyze(rows, stats=stats)
  assert res['available'] is True
  assert res['n_details'] == 5
  assert res['failed_n'] == 1

  assert [it['name'] for it in res['cause']['items']] == [
    '供电异常', '设备老化/磨损', '备件/元件故障', '环境因素', '原因不明']
  assert all(it['count'] == 1 and it['share'] == 20 for it in res['cause']['items'])
  assert res['cause']['未标注'] == 0
  assert res['cause']['未归类'] == 0
  assert res['cause']['未归类占比'] == 0

  assert res['result']['items'] == [
    {'name': '更换备件', 'count': 2, 'share': 50},
    {'name': '清洁保养', 'count': 1, 'share': 25},
    {'name': '无需处置', 'count': 1, 'share': 25},
  ]
  assert res['result']['未标注'] == 1
  assert res['result']['可归类'] == 4
  assert res['result']['未归类'] == 0
  assert res['result']['未归类占比'] == 0

  tt = res['topic_text']
  assert len(tt) == 2
  assert [e['name'] for e in tt] == ['UPS蓄电池', '精密空调']
  assert res['topic_appendix'] == []
  ups = tt[0]
  assert ups['group'] == '供配电'
  assert ups['n'] == 3
  assert ups['total_count'] == 3
  assert ups['causes'] == [
    {'name': '供电异常', 'count': 1, 'share': 33.3},
    {'name': '设备老化/磨损', 'count': 1, 'share': 33.3},
    {'name': '原因不明', 'count': 1, 'share': 33.3},
  ]
  assert ups['results'] == [
    {'name': '更换备件', 'count': 1, 'share': 33.3},
    {'name': '无需处置', 'count': 1, 'share': 33.3},
  ]
  assert ups['cause_unclassified'] == 0
  assert ups['result_unclassified'] == 1
  assert ups['result_unclassified_pct'] == 33.3
  assert ups['high_level'] == {'n': 1, 'pct': 33.3}
  assert ups['parks'] == [{'name': '廊坊园区', 'count': 3, 'share': 100}]
  assert ups['case'] == {
    '编号': 'T-1', '故障名称': '故障-T-1', '级别': '2级', '园区': '廊坊园区',
    '原因摘要': '蓄电池老化', '结果摘要': '更换蓄电池'}
  assert ups['advice'] == [
    '主因「供电异常」占 33.3%，建议核查供电回路与配电保护配置，完善电压/电流监测与告警',
    '主要处置为「更换备件」占 33.3%，建议评估备件库存与易损件更换周期，跟踪更换后运行状态',
    '该类别原因/结果未说明占 0%/33.3%，建议完善该类别原因与处置结果填写',
    '0–1 级占 33.3%（1 单），建议纳入重点管控与复盘',
    '主要发生于廊坊园区（占 100%），建议园区级专项排查',
  ]

  ac = tt[1]
  assert ac['group'] == '制冷'
  assert ac['n'] == 2
  assert ac['total_count'] == 2
  assert ac['causes'] == [
    {'name': '备件/元件故障', 'count': 1, 'share': 50},
    {'name': '环境因素', 'count': 1, 'share': 50},
  ]
  assert ac['results'] == [
    {'name': '更换备件', 'count': 1, 'share': 50},
    {'name': '清洁保养', 'count': 1, 'share': 50},
  ]
  assert ac['cause_unclassified'] == 0
  assert ac['result_unclassified'] == 0
  assert ac['high_level'] == {'n': 0, 'pct': 0}
  assert ac['parks'] == [{'name': '佛山园区', 'count': 2, 'share': 100}]
  assert ac['case']['编号'] == 'T-4'
  assert ac['case']['原因摘要'] == '温度过高'
  assert ac['case']['结果摘要'] == '清洁滤网'
  assert ac['advice'] == [
    '主因「备件/元件故障」占 50%，建议评估备件库存与易损件更换周期，提升关键元件可靠性',
    '主要处置为「更换备件」占 50%，建议评估备件库存与易损件更换周期，跟踪更换后运行状态',
    '主要发生于佛山园区（占 100%），建议园区级专项排查',
  ]

  parks = res['parks']
  assert len(parks) == 2
  lf, fs = parks
  assert lf['name'] == '廊坊园区'
  assert lf['n'] == 3
  assert lf['share'] == 60
  assert lf['type_mix']['items'] == [{'name': 'UPS蓄电池', 'count': 3, 'share': 100}]
  assert lf['type_mix']['rest_n'] == 0
  assert lf['type_mix']['all'] == lf['type_mix']['items']
  assert lf['high_level'] == {'n': 1, 'pct': 33.3}
  assert lf['cause_unclassified_pct'] == 0
  assert lf['result_unclassified_pct'] == 33.3
  assert lf['top_diff'] == {'name': 'UPS蓄电池', 'pp': 50.0}
  assert lf['advice'] == [
    '主导设备类型为「UPS蓄电池」（占 100%），常见原因为「供电异常」，'
    '建议核查供电回路与配电保护配置，完善电压/电流监测与告警',
    'UPS蓄电池占比高于整体 50.0 个百分点，建议作为该园区重点治理方向',
    '0–1 级占 33.3%（1 单），建议园区级重点管控与复盘',
    '原因/结果未说明占 0%/33.3%，建议完善原因与处置结果填写',
  ]
  assert fs['name'] == '佛山园区'
  assert fs['n'] == 2
  assert fs['share'] == 40
  assert fs['type_mix']['items'] == [{'name': '精密空调', 'count': 2, 'share': 100}]
  assert fs['high_level'] == {'n': 0, 'pct': 0}
  assert fs['top_diff'] == {'name': '精密空调', 'pp': 66.7}
  assert fs['advice'] == [
    '主导设备类型为「精密空调」（占 100%），常见原因为「备件/元件故障」，'
    '建议评估备件库存与易损件更换周期，提升关键元件可靠性',
    '精密空调占比高于整体 66.7 个百分点，建议作为该园区重点治理方向',
  ]

  rose = res['rose']
  assert rose['n'] == 2
  assert rose['rows'] == ['UPS蓄电池', '精密空调']
  assert rose['cause']['cols'] == [n for n, _ in BREAKDOWN_CAUSE_RULES]
  assert rose['cause']['matrix'] == [
    [1, 1, 0, 0, 0, 0, 0, 0, 1],
    [0, 0, 1, 1, 0, 0, 0, 0, 0],
  ]
  assert rose['result']['cols'] == [
    '更换设备', '更换备件', '维修修复', '复位重启', '参数调整', '清洁保养', '无需处置', '未标注']
  assert rose['result']['matrix'] == [
    [0, 1, 0, 0, 0, 0, 1, 1],
    [0, 1, 0, 0, 0, 1, 0, 0],
  ]

  ov = res['overall']
  assert ov['analysis'] == [
    '设备类型前三位：UPS蓄电池（50%）、精密空调（33.3%）、其他（16.7%）',
    '主要原因「供电异常」占 20%',
    '主要处置结果「更换备件」占 50%',
    '0–1 级重点单 1 条（占 20%）',
  ]
  assert ov['advice'] == [
    '主因「供电异常」占 20%，建议核查供电回路与配电保护配置，完善电压/电流监测与告警',
    '主要处置为「更换备件」占 50%，建议评估备件库存与易损件更换周期，跟踪更换后运行状态',
    '佛山园区的「精密空调」占比高于整体 66.7 个百分点，建议作为园区级重点治理方向',
  ]
  assert ov['rule_advice'] == [
    '设备类型填写完整，无空设备类型的单',
    '原因分析填写完整，无未归类文本',
    '处置结果填写完整，无未归类文本',
  ]
  assert ov['cause_unclassified_samples'] == []
  assert ov['result_unclassified_samples'] == []


def test_rose_matrices_optional_columns_and_order() -> None:
  stats = {'breakdown_topics': {'types': [{'name': 'B型', 'count': 3},
                                          {'name': 'A型', 'count': 1}]}}
  rows = [
    _row('T1', 'B型', cause='市电停电', process='更换备件'),
    _row('T2', 'B型'),
    _row('T3', 'B型', cause='abcxyz', process='qwerty'),
    _row('T4', 'A型', cause='温度过高', summary='设备运行正常'),
  ]
  rose = analyze(rows, stats=stats)['rose']
  assert rose['rows'] == ['B型', 'A型']
  assert rose['cause']['cols'] == [n for n, _ in BREAKDOWN_CAUSE_RULES] + ['未归类']
  assert rose['cause']['matrix'][0] == [1, 0, 0, 0, 0, 0, 0, 0, 0, 2]
  assert rose['cause']['matrix'][1] == [0, 0, 0, 1, 0, 0, 0, 0, 0, 0]
  assert rose['result']['cols'] == [
    '更换设备', '更换备件', '维修修复', '复位重启', '参数调整', '清洁保养', '无需处置',
    '未归类', '未标注']
  assert rose['result']['matrix'][0] == [0, 1, 0, 0, 0, 0, 0, 1, 1]
  assert rose['result']['matrix'][1] == [0, 0, 0, 0, 0, 0, 1, 0, 0]
  assert [sum(r) for r in rose['cause']['matrix']] == [3, 1]
  assert [sum(r) for r in rose['result']['matrix']] == [3, 1]


def test_rose_matrices_top_n_and_rest() -> None:
  n_types = ROSE_TOP_N + 2
  stats = {'breakdown_topics': {'types': [
    {'name': f'T{i:02d}', 'count': 100 - i, 'group': 'G' if i % 2 == 0 else 'H'}
    for i in range(n_types)]}}
  rows = []
  for i in range(n_types):
    for k in range(i + 3):
      if i == 0:
        rows.append(_row(f'D{i}-{k}', f'T{i:02d}', cause='温度过高',
                         process='更换UPS蓄电池'))
      elif i == 1:
        rows.append(_row(f'D{i}-{k}', f'T{i:02d}', cause='市电停电导致跳闸',
                         process='清洁滤网'))
      else:
        rows.append(_row(f'D{i}-{k}', f'T{i:02d}', cause='市电停电导致跳闸',
                         process='更换UPS蓄电池'))
  res = analyze(rows, stats=stats)
  rose = res['rose']
  assert (rose['n'] == ROSE_TOP_N and rose['total_n'] == n_types
          and rose['omitted_n'] == 2)
  assert rose['rows'] == [f'T{i:02d}' for i in
                          range(n_types - 1, n_types - ROSE_TOP_N - 1, -1)]
  expected_red = [n_types + 2 - j for j in range(ROSE_TOP_N)]
  assert [sum(r) for r in rose['cause']['matrix']] == expected_red
  assert [sum(r) for r in rose['result']['matrix']] == expected_red
  assert [it['name'] for it in rose['rest']] == ['T01', 'T00']
  assert rose['rest'][0] == {'name': 'T01', 'group': 'H', 'n': 4,
                             'cause': '供电异常', 'result': '清洁保养'}
  assert rose['rest'][1] == {'name': 'T00', 'group': 'G', 'n': 3,
                             'cause': '环境因素', 'result': '更换备件'}
  # 正文 Top10 = 全量单量前 10；其余进附录（含热力图 11–20 名与热力图外类型，按详情单数降序）
  text_names = [e['name'] for e in res['topic_text']]
  assert text_names == [f'T{i:02d}' for i in range(10)]
  app = res['topic_appendix']
  assert [e['name'] for e in app] == [f'T{i:02d}' for i in
                                      range(n_types - 1, 9, -1)]
  assert len(app) == 12
  assert not (set(text_names) & {e['name'] for e in app})
  assert [e['n'] for e in app] == sorted((e['n'] for e in app), reverse=True)
  assert all(e['causes'] and e['results'] and e['case'] and e['advice'] for e in app)
  assert all(e['total_count'] == 100 - int(e['name'][1:]) for e in app)
  # 同详情单数保持 stats 顺序（稳定排序），无省略时 rest 为空
  tie_stats = {'breakdown_topics': {'types': [{'name': 'X', 'count': 1},
                                              {'name': 'Y', 'count': 1}]}}
  tie = analyze([_row('X1', 'X', cause='温度过高'), _row('Y1', 'Y', cause='温度过高')],
                stats=tie_stats)
  assert tie['rose']['rows'] == ['X', 'Y']
  assert tie['rose']['n'] == 2 and tie['rose']['total_n'] == 2
  assert tie['rose']['omitted_n'] == 0
  assert tie['rose']['rest'] == []
  assert [e['name'] for e in tie['topic_appendix']] == []


def test_appendix_includes_other_excludes_unclassified() -> None:
  stats = {'breakdown_topics': {'types': [
    {'name': 'A型', 'count': 10, 'group': 'G'},
    {'name': '其他', 'count': 3, 'group': 'H'},
    {'name': '未标注', 'count': 2, 'group': 'H'},
  ]}}
  rows = [
    _row('A1', 'A型', cause='温度过高', process='更换备件'),
    _row('O1', '其他', cause='市电停电', process='清洁滤网'),
    _row('O2', '其他', cause='温度过高'),
    _row('U1', '未标注', cause='温度过高'),
  ]
  res = analyze(rows, stats=stats)
  # 正文 Top10 固定排除「其他」「未标注」
  assert [e['name'] for e in res['topic_text']] == ['A型']
  # 「其他」有详情且不在正文 Top10 → 进附录；「未标注」永不进
  app = res['topic_appendix']
  assert [e['name'] for e in app] == ['其他']
  assert app[0]['n'] == 2 and app[0]['group'] == 'H'
  assert app[0]['causes'] == [
    {'name': '供电异常', 'count': 1, 'share': 50},
    {'name': '环境因素', 'count': 1, 'share': 50},
  ]
  assert app[0]['case']['编号'] == 'O1'
  assert app[0]['advice']


def test_category_advice_thresholds() -> None:
  entry_a = {
    'causes': [{'name': '环境因素', 'count': 1, 'share': 100}],
    'results': [{'name': '更换备件', 'count': 1, 'share': 100}],
    'cause_unclassified_pct': 19.9, 'result_unclassified_pct': 19.9,
    'high_level': {'n': 0, 'pct': 2.9},
    'parks': [{'name': '廊坊园区', 'count': 1, 'share': 39.9}],
  }
  assert _category_advice(entry_a) == [
    '主因「环境因素」占 100%，建议核查设备运行环境温湿度与防护措施，完善环境监控联动',
    '主要处置为「更换备件」占 100%，建议评估备件库存与易损件更换周期，跟踪更换后运行状态',
  ]
  entry_b = {'cause_unclassified_pct': 20, 'high_level': {'n': 2, 'pct': 3},
             'parks': [{'name': '廊坊园区', 'share': 40}]}
  assert _category_advice(entry_b) == [
    '该类别原因/结果未说明占 20%/0%，建议完善该类别原因与处置结果填写',
    '0–1 级占 3%（2 单），建议纳入重点管控与复盘',
    '主要发生于廊坊园区（占 40%），建议园区级专项排查',
  ]
  assert _category_advice({}) == ['持续跟踪该类别原因与处置结果填写情况，必要时完善填报规范']


def test_park_block_top_diff_ignores_other_and_unclassified() -> None:
  stats = {'breakdown_topics': {
    'total': 10,
    'types': [{'name': 'UPS蓄电池', 'count': 5}, {'name': '其他', 'count': 5}]}}
  rows = ([_row(f'LF{i}', '', park='廊坊园区') for i in range(3)]
          + [_row(f'LF-u{i}', 'UPS蓄电池', park='廊坊园区') for i in range(2)]
          + [_row(f'FS{i}', 'UPS蓄电池', cause='设备老化', park='佛山园区') for i in range(2)])
  parks = analyze(rows, stats=stats)['parks']
  assert [(p['name'], p['n'], p['share']) for p in parks] == [
    ('廊坊园区', 5, 71.4), ('佛山园区', 2, 28.6)]
  lf, fs = parks
  assert lf['type_mix']['items'] == [
    {'name': '未标注', 'count': 3, 'share': 60},
    {'name': 'UPS蓄电池', 'count': 2, 'share': 40},
  ]
  assert lf['top_diff'] is None
  assert lf['advice'] == [
    '主导分类为「未标注」（占 60%），建议完善该园区设备类型填写',
    '原因/结果未说明占 100%/100%，建议完善原因与处置结果填写',
  ]
  assert fs['top_diff'] == {'name': 'UPS蓄电池', 'pp': 50.0}
  assert fs['advice'] == [
    '主导设备类型为「UPS蓄电池」（占 100%），常见原因为「设备老化/磨损」，'
    '建议建立老旧设备台账与预防性更换计划，加强重点部件状态监测',
    'UPS蓄电池占比高于整体 50.0 个百分点，建议作为该园区重点治理方向',
    '原因/结果未说明占 0%/100%，建议完善原因与处置结果填写',
  ]


def test_overall_block_rule_advice_unclassified() -> None:
  stats = {'breakdown_topics': {
    'total': 10, 'unclassified': 2,
    'unclassified_top_names': [['未知类型A', 1], ['未知类型B', 1]],
    'types': [{'name': 'UPS蓄电池', 'count': 8, 'share': 80}]}}
  rows = [
    _row('T1', 'UPS蓄电池', cause='设备老化', process='更换备件'),
    _row('T2', 'UPS蓄电池', cause='abcxyz', process='qwerty'),
  ]
  ov = analyze(rows, stats=stats)['overall']
  assert ov['rule_advice'] == [
    '设备类型为空 2 条（占 20%），高频名称：未知类型A（1）、未知类型B（1），'
    '建议补全填写',
    '原因分析未说明 1 条（占 50%），高频文本：abcxyz（1），建议规范原因填写',
    '处置结果未说明 1 条（占 50%），高频文本：qwerty（1），建议规范处置结果填写',
  ]


def test_park_matrix_caps_categories_with_rest_bucket() -> None:
  from service.scheduled_task.report.render import (
    _BREAKDOWN_PARK_MAX_COLS, _BREAKDOWN_PARK_REST_LABEL, _et_park_matrix)
  parks = [
    {'name': 'A园区', 'n': 120, 'type_mix': {'all': [
      {'name': f'类型{i:02d}', 'count': 15 - i} for i in range(15)]}},
    {'name': 'B园区', 'n': 6, 'type_mix': {'all': [
      {'name': '类型00', 'count': 2}, {'name': '长尾X', 'count': 4}]}},
  ]
  rows, cols, matrix, colors = _et_park_matrix(
    parks, _BREAKDOWN_PARK_MAX_COLS, _BREAKDOWN_PARK_REST_LABEL)
  assert rows == ['A园区', 'B园区']
  assert _BREAKDOWN_PARK_MAX_COLS == 12
  assert _BREAKDOWN_PARK_REST_LABEL == '其余设备类型'
  assert len(cols) == 13 and cols[-1] == '其余设备类型'
  assert cols[:12] == [f'类型{i:02d}' for i in range(12)]
  assert len(colors) == len(cols)
  assert matrix[0][-1] == 6 and sum(matrix[0]) == 120
  assert matrix[1][0] == 2 and matrix[1][-1] == 4 and sum(matrix[1]) == 6
  # 不给 max_cols（事件）不合并「其余」：全量并集、逐字不变
  _, cols_all, matrix_all, _ = _et_park_matrix(parks)
  assert len(cols_all) == 16 and '其余设备类型' not in cols_all
  assert matrix_all[0][cols_all.index('长尾X')] == 0
  assert matrix_all[1][cols_all.index('长尾X')] == 4


def test_classify_all_multi_label_and_first_equiv() -> None:
  """多标签：一条文本可命中多桶（按规则声明顺序），主因取首命中与旧单标签逐字等价。"""
  text = '温度过高导致模块损坏'
  assert _classify_all(text, BREAKDOWN_CAUSE_RULES) == ['备件/元件故障', '环境因素']
  assert _classify_text(text, BREAKDOWN_CAUSE_RULES) == '备件/元件故障'
  assert _classify_all('', BREAKDOWN_CAUSE_RULES) == []
  assert _classify_all('abcxyz', BREAKDOWN_CAUSE_RULES) == []
  assert _classify_text('abcxyz', BREAKDOWN_CAUSE_RULES) is None
  for t in (text, '市电停电导致跳闸', '设备长期运行老化', '现场人员查看，参数被修改',
            'abcxyz', ''):
    hits = _classify_all(t, BREAKDOWN_CAUSE_RULES)
    assert _classify_text(t, BREAKDOWN_CAUSE_RULES) == (hits[0] if hits else None), t


def test_aggregate_multi_label_metrics() -> None:
  texts = ['温度过高导致模块损坏', '市电停电导致跳闸', '设备长期运行老化', '']
  agg = _aggregate(texts, BREAKDOWN_CAUSE_RULES)
  assert agg['总数'] == 4 and agg['未标注'] == 1
  assert agg['可归类'] == 3 and agg['未归类'] == 0 and agg['未归类占比'] == 0
  assert [it['name'] for it in agg['items']] == ['供电异常', '设备老化/磨损', '备件/元件故障']
  assert all(it['count'] == 1 and it['share'] == 33.3 for it in agg['items'])
  assert agg['次因分布'] == [{'name': '环境因素', 'count': 1, 'share': 33.3}]
  assert agg['多原因单数'] == 1 and agg['多原因占比'] == 33.3
  assert agg['平均命中类数'] == 1.33
  assert agg['多标签样例'] == [{'text': '温度过高导致模块损坏', 'count': 1,
                              'hits': ['备件/元件故障', '环境因素']}]
  assert agg['未归类样例'] == []

  res = _aggregate(['更换设备并更换备件', '设备运行正常'], BREAKDOWN_RESULT_RULES,
                   NO_ACTION_RULES)
  assert res['items'] == [
    {'name': '更换设备', 'count': 1, 'share': 50},
    {'name': '无需处置', 'count': 1, 'share': 50},
  ]
  assert res['次因分布'] == [{'name': '更换备件', 'count': 1, 'share': 50}]
  assert res['多原因单数'] == 1 and res['多原因占比'] == 50
  assert res['平均命中类数'] == 1.0
  assert res['未标注'] == 0 and res['未归类'] == 0


def test_recurrence_parse_dt_forms() -> None:
  def _fmt(v):
    dt = _parse_dt(v)
    return dt.strftime('%Y-%m-%d %H:%M') if dt else None

  # 毫秒 / 秒 / 数字串 / ISO Z（转北京时间）/ 空格分隔 / 日期级正则（补 00:00）
  for raw in (1767571200000, 1767571200, '1767571200000'):
    assert _fmt(raw) == '2026-01-05 08:00', raw
  assert _fmt('2026-01-05T00:00:00Z') == '2026-01-05 08:00'
  assert _fmt('2026-01-05 08:30:00') == '2026-01-05 08:30'
  assert _fmt('2026/1/5 08:30') == '2026-01-05 00:00'
  assert _fmt('2026年1月5日') == '2026-01-05 00:00'
  for bad in ('', None, 0, True, '乱写'):
    assert _parse_dt(bad) is None, bad


def test_recurrence_priority_boundaries() -> None:
  p = _recurrence_priority
  assert _RECURRENCE_MIN_COUNT == 3 and _RECURRENCE_TOP_N == 10
  # 立即治理：含高等级单，或次数 ≥5
  assert p(3, True, False, '', '', False) == '立即治理'
  assert p(5, False, False, '', '', False) == '立即治理'
  assert p(5, False, True, '', '', False) == '立即治理'
  # 季度专项：次数 ≥3 且原因一致 / 有更换备件
  assert p(4, False, True, '', '', False) == '季度专项'
  assert p(4, False, False, '', '', True) == '季度专项'
  assert p(3, False, True, '', '', False) == '季度专项'
  # 年度改造：次数 ≥3 且主处置为更换备件 / 主因为设备老化或设计质量
  assert p(3, False, False, '更换备件', '环境因素', False) == '年度改造'
  assert p(3, False, False, '', '设备老化/磨损', False) == '年度改造'
  assert p(3, False, False, '', '设计/质量问题', False) == '年度改造'
  # 持续观察：其余（含次数 <3 一律落底）
  assert p(3, False, False, '复位重启', '环境因素', False) == '持续观察'
  assert p(2, False, True, '', '供电异常', True) == '持续观察'
  assert p(4, False, False, '', '', False) == '持续观察'
  assert _RECURRENCE_PRIORITY_CODES == {
    '立即治理': 'P0', '季度专项': 'P1', '年度改造': 'P2', '持续观察': 'P3'}


def test_recurrence_cluster_fields_and_priority() -> None:
  r1 = _rec_row('T-1', when='2026-01-01', process='更换备件',
                spare='电池；熔断器、电池；无', brand='山特', model='C12-100',
                handler='张三', minutes=2000)
  r2 = _rec_row('T-2', when='', occurred='2026/01/11', process='重启设备',
                spare='电池')
  r3 = _rec_row('T-3', when='2026-02-10 00:00:00', process='更换备件',
                spare='电池', brand='华为')
  stats = {'repeat': [{'name': '廊坊园区｜UPS蓄电池（A101机房）', 'count': 5,
                       'park': '廊坊园区', 'equipment': 'UPS蓄电池',
                       'site': 'A101机房', 'dcs': ['A1分部', 'A1分部', 'A2分部']}]}
  rec = analyze([r1, r2, r3], stats=stats)['recurrence']
  assert rec['available'] is True
  assert rec['n_clusters'] == 1 and rec['候选簇数'] == 1
  c = rec['clusters'][0]
  assert c['name'] == '廊坊园区｜UPS蓄电池（A101机房）'
  assert c['园区'] == '廊坊园区'
  assert c['设备类型'] == 'UPS蓄电池' and c['发生地点'] == 'A101机房'
  assert c['次数'] == 5 and c['匹配详情单数'] == 3
  assert c['首次'] == '2026-01-01 00:00' and c['末次'] == '2026-02-10 00:00'
  assert c['跨度天数'] == 40.0 and c['跨度月数'] == 1.3
  assert c['原因构成'] == [{'name': '供电异常', 'count': 3, 'share': 100}]
  assert c['主因'] == '供电异常' and c['主因一致'] is True
  assert c['原因未归类'] == 0 and c['原因未归类占比'] == 0
  assert c['处置动作构成'] == [
    {'name': '更换备件', 'count': 2, 'share': 66.7},
    {'name': '复位重启', 'count': 1, 'share': 33.3}]
  assert c['结果未归类'] == 0
  assert c['更换备件'] == [
    {'name': '电池', 'count': 3, 'share': 100},
    {'name': '熔断器', 'count': 1, 'share': 33.3}]
  assert c['品牌型号'] == ['山特 C12-100', '华为']
  assert c['涉及设备型号数'] == 2
  assert c['涉及部门'] == ['A1分部', 'A2分部']
  assert c['高等级单数'] == 0
  assert c['建议优先级'] == '立即治理'
  assert c['优先级代码'] == 'P0'
  assert c['判断建议'] == (
    '同根因反复（主因「供电异常」），建议列入专项治理；'
    '重复更换备件（电池、熔断器）后仍重复，建议排查根因并评估更换品牌 / 型号')
  occ = c['occurrences']
  assert [o['工单编号'] for o in occ] == ['T-1', 'T-2', 'T-3']
  assert occ[0] == {
    '工单编号': 'T-1', '发生时间': '2026-01-01 00:00', '级别': '2级',
    '园区': '廊坊园区', '处理时长': '33.3 小时',
    '型号': '山特 C12-100', '主因': '供电异常', '处置动作': '更换备件',
    '根因原文': '市电停电', '处置措施原文': '更换备件',
    '更换备件': '电池；熔断器、电池；无', '受理人': '张三'}
  assert occ[1]['发生时间'] == '2026-01-11 00:00'
  assert occ[1]['处置动作'] == '复位重启'
  assert occ[1]['处理时长'] == '—' and occ[1]['受理人'] == '—'
  assert occ[1]['型号'] == '—'
  assert occ[1]['根因原文'] == '市电停电' and occ[1]['处置措施原文'] == '重启设备'
  assert occ[2]['发生时间'] == '2026-02-10 00:00'
  assert occ[2]['处置动作'] == '更换备件'
  assert occ[2]['型号'] == '华为'


def test_recurrence_quarterly_advice() -> None:
  rows = [_rec_row('T-1', etype='精密空调', site='A201机房', when='2026-01-01'),
          _rec_row('T-2', etype='精密空调', site='A201机房', when='2026-02-01'),
          _rec_row('T-3', etype='精密空调', site='A201机房', when='2026-02-11')]
  stats = {'repeat': [{'name': '廊坊园区｜精密空调（A201机房）', 'count': 3,
                       'park': '廊坊园区', 'equipment': '精密空调',
                       'site': 'A201机房'}]}
  c = analyze(rows, stats=stats)['recurrence']['clusters'][0]
  assert c['建议优先级'] == '季度专项'
  assert c['判断建议'] == '同根因反复（主因「供电异常」），建议列入专项治理'


def test_recurrence_high_level_forces_immediate() -> None:
  rows = [_rec_row('T-1', etype='精密空调', site='A201机房', when='2026-01-01'),
          _rec_row('T-2', etype='精密空调', site='A201机房', when='2026-02-01'),
          _rec_row('T-3', etype='精密空调', site='A201机房', when='2026-02-11',
                   level='1')]
  stats = {'repeat': [{'name': '廊坊园区｜精密空调（A201机房）', 'count': 3,
                       'park': '廊坊园区', 'equipment': '精密空调',
                       'site': 'A201机房'}]}
  c = analyze(rows, stats=stats)['recurrence']['clusters'][0]
  assert c['高等级单数'] == 1
  assert c['建议优先级'] == '立即治理'        # 含高等级单 → 立即治理
  assert c['occurrences'][2]['级别'] == '1级'


def test_recurrence_whitespace_match_and_tie_order() -> None:
  rows = [_rec_row('T-1', when='2026-01-01')]
  stats = {'repeat': [
    {'name': '廊坊园区｜不存在的设备（X）', 'count': 9,
     'park': '廊坊园区', 'equipment': '不存在的设备', 'site': 'X'},
    {'name': '廊坊园区｜UPS 蓄电池（A101 机房）', 'count': 4,
     'park': '廊坊园区', 'equipment': 'UPS 蓄电池', 'site': 'A101 机房'},
    {'name': '廊坊园区｜UPS蓄电池（A101 机房）', 'count': 4,
     'park': '廊坊园区', 'equipment': 'UPS蓄电池', 'site': 'A101 机房'},
    {'name': '廊坊园区｜UPS蓄电池（A101机房）', 'count': 2,   # 低于 _RECURRENCE_MIN_COUNT
     'park': '廊坊园区', 'equipment': 'UPS蓄电池', 'site': 'A101机房'},
  ]}
  rec = analyze(rows, stats=stats)['recurrence']
  assert rec['available'] is True
  assert rec['候选簇数'] == 3 and rec['n_clusters'] == 2
  # 园区/类型/地点空白归一后命中；无匹配详情的簇跳过；同次数按 name 升序保序
  assert [c['name'] for c in rec['clusters']] == [
    '廊坊园区｜UPS 蓄电池（A101 机房）', '廊坊园区｜UPS蓄电池（A101 机房）']
  first = rec['clusters'][0]
  assert first['设备类型'] == 'UPS 蓄电池' and first['发生地点'] == 'A101 机房'
  assert first['次数'] == 4 and first['匹配详情单数'] == 1
  assert first['首次'] == '2026-01-01 00:00' and first['末次'] == '2026-01-01 00:00'
  assert first['跨度天数'] == 0.0 and first['跨度月数'] == 0.0
  assert first['原因构成'] == [{'name': '供电异常', 'count': 1, 'share': 100}]
  assert first['主因一致'] is True
  assert first['建议优先级'] == '季度专项'
  assert first['判断建议'] == '同根因反复（主因「供电异常」），建议列入专项治理'


def test_recurrence_candidate_cap() -> None:
  rows = [_rec_row(f'T-{i}', etype=f'设备{i:02d}', site='S1',
                   when='2026-01-01') for i in range(13)]
  stats = {'repeat': [{'name': f'廊坊园区｜设备{i:02d}（S1）', 'count': 20 - i,
                       'park': '廊坊园区', 'equipment': f'设备{i:02d}', 'site': 'S1'}
                      for i in range(13)]}
  rec = analyze(rows, stats=stats)['recurrence']
  assert rec['候选簇数'] == 13
  assert rec['n_clusters'] == _RECURRENCE_TOP_N == 10
  assert [c['次数'] for c in rec['clusters']] == list(range(20, 10, -1))
  assert rec['clusters'][0]['name'] == '廊坊园区｜设备00（S1）'


def test_recurrence_unavailable_and_ledger_gaps() -> None:
  rec = analyze([],
                stats={'repeat': [{'name': '廊坊园区｜UPS蓄电池（A101机房）', 'count': 9,
                                   'park': '廊坊园区', 'equipment': 'UPS蓄电池',
                                   'site': 'A101机房'}]}
                )['recurrence']
  assert rec['available'] is False
  assert rec['n_clusters'] == 0 and rec['clusters'] == []
  assert '候选簇数' not in rec
  assert rec['台账缺口'] == list(_RECURRENCE_LEDGER_GAPS)
  assert [p['name'] for p in rec['优先级判据']] == [
    '立即治理', '季度专项', '年度改造', '持续观察']
  assert '间隔趋势判据' not in rec
  assert '无稳定关联键' in rec['台账缺口说明']
  row = [_rec_row('T-1')]
  for stats in (None, {},
                {'repeat': [{'name': '廊坊园区｜UPS蓄电池（A101机房）', 'count': 2,
                             'park': '廊坊园区', 'equipment': 'UPS蓄电池',
                             'site': 'A101机房'}]},
                {'repeat': [{'name': '廊坊园区｜别的设备（别处）', 'count': 5,
                             'park': '廊坊园区', 'equipment': '别的设备',
                             'site': '别处'}]}):
    assert analyze(row, stats=stats)['recurrence']['available'] is False, stats
  assert _recurrence_block([], {'repeat': [{'name': '廊坊园区｜X（Y）', 'count': 9,
                                            'park': '廊坊园区', 'equipment': 'X',
                                            'site': 'Y'}]}
                           )['available'] is False


def test_recurrence_missing_dates_and_unclassified_occurrence() -> None:
  r1 = _rec_row('T-9', when='', cause='说不清原因', process='处理了但不知道算啥',
                park='')
  r2 = _rec_row('T-10', when='', cause='', process='', park='')
  stats = {'repeat': [{'name': 'UPS蓄电池（A101机房）', 'count': 3,
                       'equipment': 'UPS蓄电池', 'site': 'A101机房'}]}
  c = analyze([r1, r2], stats=stats)['recurrence']['clusters'][0]
  assert c['次数'] == 3 and c['匹配详情单数'] == 2
  assert c['园区'] == '—'
  assert c['首次'] == '—' and c['末次'] == '—'
  assert c['跨度天数'] is None and c['跨度月数'] is None
  assert c['原因构成'] == [] and c['主因'] == '—' and c['主因一致'] is False
  assert c['原因未归类'] == 2 and c['原因未归类占比'] == 100
  assert c['结果未归类'] == 2
  assert c['建议优先级'] == '持续观察'
  assert c['判断建议'] == '原因未归类占 100%，建议补全根因分析'
  occ = c['occurrences']
  assert [o['工单编号'] for o in occ] == ['T-9', 'T-10']
  assert occ[0]['发生时间'] == '—' and occ[0]['园区'] == '—'
  assert occ[0]['处理时长'] == '—' and occ[0]['更换备件'] == '—'
  assert occ[0]['受理人'] == '—'
  assert occ[0]['主因'] == '未归类' and occ[0]['处置动作'] == '未归类'
  assert occ[1]['主因'] == '未标注' and occ[1]['处置动作'] == '未标注'


def test_recurrence_matches_by_park() -> None:
  """同设备类型 + 同发生地点、不同园区 → 各成一簇，只匹配本园区详情行。"""
  rows = [
    _rec_row('T-LF-1', etype='冷水机组', site='M1冷冻站', park='廊坊园区'),
    _rec_row('T-CQ-1', etype='冷水机组', site='M1冷冻站', park='重庆园区'),
    _rec_row('T-CQ-2', etype='冷水机组', site='M1冷冻站', park='重庆园区',
             when='2026-02-01'),
  ]
  stats = {'repeat': [
    {'name': '廊坊园区｜冷水机组（M1冷冻站）', 'count': 3, 'park': '廊坊园区',
     'equipment': '冷水机组', 'site': 'M1冷冻站'},
    {'name': '重庆园区｜冷水机组（M1冷冻站）', 'count': 3, 'park': '重庆园区',
     'equipment': '冷水机组', 'site': 'M1冷冻站'},
  ]}
  rec = analyze(rows, stats=stats)['recurrence']
  by_name = {c['name']: c for c in rec['clusters']}
  lf = by_name['廊坊园区｜冷水机组（M1冷冻站）']
  cq = by_name['重庆园区｜冷水机组（M1冷冻站）']
  assert lf['园区'] == '廊坊园区' and lf['匹配详情单数'] == 1, lf
  assert [o['工单编号'] for o in lf['occurrences']] == ['T-LF-1'], lf
  assert cq['园区'] == '重庆园区' and cq['匹配详情单数'] == 2, cq
  assert [o['工单编号'] for o in cq['occurrences']] == ['T-CQ-1', 'T-CQ-2'], cq


def test_recurrence_advice_units() -> None:
  assert _recurrence_advice({
    '主因一致': False, '更换备件': [],
    '原因未归类占比': 0}) == '未触发升级条件，按现有措施持续观察'


def test_advice_panels_css_and_render() -> None:
  """5.1 / 5.2 / 5.3 各包一块不同底色面板（蓝 / 绿 / 橙），CSS 带三 class 与打印保色。"""
  from core.sandbox.report_style import RZ_CSS
  from service.scheduled_task.report import render
  from service.scheduled_task.report.spec import BREAKDOWN_YEARLY_SPEC
  for cls, bg in (('advice-panel-blue', '#eaf1fa'),
                  ('advice-panel-green', '#f4faf7'),
                  ('advice-panel-orange', '#fdf7ee')):
    assert f'.{cls}' in RZ_CSS, cls
    assert bg in RZ_CSS, cls
  assert 'print-color-adjust: exact' in RZ_CSS
  assert 'break-inside: avoid' in RZ_CSS

  rows = [
    _row('T-1', 'UPS蓄电池', cause='市电停电导致跳闸', process='更换备件',
         park='廊坊园区'),
    _row('T-2', 'UPS蓄电池', cause='设备长期运行老化', process='更换设备',
         park='佛山园区'),
  ]
  bt = {
    'total': 2, 'classified': 2, 'cov_pct': 100, 'unclassified': 0,
    'groups': [{'name': '供配电', 'count': 2, 'share': 100,
                'prev_count': None, 'delta_count': None, 'delta_pp': None,
                'levels': {'2级': 2}, 'parks': [['廊坊园区', 1], ['佛山园区', 1]],
                'dcs': [], 'top_types': [['UPS蓄电池', 2]]}],
    'types': [{'name': 'UPS蓄电池', 'group': '供配电', 'count': 2, 'share': 100,
               'prev_count': None, 'delta_count': None, 'top_names': [],
               'levels': {'2级': 2}}]}
  stats = {'window': {'scope': '廊坊园区', 'period': 'yearly'},
           'breakdown_topics': bt}
  det = analyze(rows, stats={'breakdown_topics': bt})
  assert det['available'] and det['topic_text'] and det['parks'], det.keys()
  narr = {'章节': {'9': {'整体总结': ['整体运行平稳。'], '风险建议': ['加强巡检。']}}}
  ctx = render._Ctx(stats, {'breakdown_topics': det}, narr,
                    BREAKDOWN_YEARLY_SPEC, set(), {})
  html = render._r_breakdown_topics(ctx, 9)
  pos = [html.find(f'<div class="advice-panel-{c}">')
         for c in ('blue', 'green', 'orange')]
  assert all(p > 0 for p in pos), pos
  assert pos == sorted(pos), pos
  assert '9.5.1 设备类型针对性分析' in html
  assert '9.5.2 园区针对性分析与建议' in html
  assert '9.5.3 整体总结与风险建议' in html
  assert html.find('5.1、5.2 由平台确定性规则触发') < pos[0]


if __name__ == '__main__':
  tests = [(name, fn) for name, fn in sorted(globals().items())
           if name.startswith('test_') and callable(fn)]
  failed = 0
  for name, fn in tests:
    try:
      fn()
      print(f'  OK    {name}')
    except AssertionError as exc:
      failed += 1
      print(f'  FAIL  {name}: {exc}')
  print(f'\n{len(tests) - failed}/{len(tests)} 通过')
  raise SystemExit(1 if failed else 0)
