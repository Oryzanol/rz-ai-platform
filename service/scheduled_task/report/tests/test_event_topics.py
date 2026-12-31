"""事件详情文本聚合分析的自检（纯 Python，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_event_topics`

**不依赖外部数据/网络**。覆盖：

1. **降级**：0 条有效详情 / 全部取数失败 → `available=False`，`failed_n` 如实计数；
   error 行跳过、空 fields 跳过、重复 ticketNo 首条优先。
2. **原因/结果归类**：有序关键词首命中、未标注（空）与未归类（无命中）分开计数，
   占比分母＝有值文本数；「已恢复/解除」与「设备正常/无需处理」拆开；
   叙述前缀（现场人员/动环查看…）先剥掉，不把设备问题抢到「人员/作业」。
3. **影响范围**：按标点切分计数 Top，`n_tokens` 为切分片段总数。
4. **事件描述**：填写率与平均字数。
5. **分事件一级共性问题**：Top5 用同一 `event_topic_of` 归详情，原因/结果各 Top3，
   典型案例取描述/原因/结果最完整的一条（截断沿用 `impact._TRUNC`）。
"""

from service.scheduled_task.report.event_topics import (
  EVENT_CAUSE_MEANINGS, EVENT_CAUSE_RULES, EVENT_RESULT_MEANINGS, EVENT_RESULT_RULES,
  NO_ACTION_RULES, RESULT_NO_ACTION, RESULT_UNKNOWN, TOPIC_EXTRA_TOP, _CAUSE_ADVICE,
  _RESULT_ADVICE, _TRUNC, _aggregate, _category_advice, _clean_text, _classify_text,
  _park_advice, _result_bucket, _scope_top, analyze,
)


def _row(no: str, name: str, cause: str = '', result: str = '', desc: str = '',
         scope: str = '', level: str = '2', park: str = '') -> dict:
  fields = {'事件名称': name, '原因分析': cause, '处理结果': result,
            '事件描述': desc, '影响范围': scope, '级别': level}
  return {'ticketNo': no, 'fields': fields, 'park': park}


def test_empty_and_all_failed_degrade():
  out = analyze([])
  assert out == {'available': False, 'n_details': 0, 'failed_n': 0}, out
  out = analyze([{'ticketNo': 'T-1', 'error': '超时', 'fields': {'原因分析': '温度过高'}},
                 {'ticketNo': 'T-2', 'fields': {}}])
  assert out['available'] is False and out['n_details'] == 0, out
  assert out['failed_n'] == 1, out
  assert analyze(None) == {'available': False, 'n_details': 0, 'failed_n': 0}


def test_partial_failure_and_dedup():
  rows = [
    _row('T-1', '冷通道温度过高', cause='环境温度过高', result='已恢复'),
    {'ticketNo': 'T-2', 'error': '取数失败', 'fields': {}},
    _row('T-1', '冷通道温度过高', cause='空调停机', result='已恢复'),   # 重复编号，丢弃
    _row('T-3', '蓄电池电压低', cause='市电停电', result='设备正常'),
  ]
  out = analyze(rows)
  assert out['available'] and out['n_details'] == 2, out
  assert out['failed_n'] == 1, out
  # 重复编号丢弃的是第二条 → 原因里不应出现「空调停机」
  names = [i['name'] for i in out['cause']['items']]
  assert '环境因素' in names and '设备本体故障' not in names, out['cause']
  assert out['desc']['total'] == 2 and out['desc']['filled'] == 0, out['desc']


def test_same_ticket_no_different_id_counted_separately():
  """同编号多单（ticketId 不同）各算一单；同 ticketId 才去重。"""
  rows = [
    {**_row('T-1', '冷通道温度过高', cause='环境温度过高', result='已恢复'),
     'ticketId': 'id-a'},
    {**_row('T-1', '冷通道温度过高', cause='空调停机', result='已恢复'),
     'ticketId': 'id-b'},
    {**_row('T-1', '冷通道温度过高', cause='光伏发电', result='已恢复'),
     'ticketId': 'id-a'},
  ]
  out = analyze(rows)
  assert out['n_details'] == 2, out['n_details']
  names = [i['name'] for i in out['cause']['items']]
  assert '环境因素' in names, out['cause']
  samples = [s['text'] for s in out['cause']['未归类样例']]
  assert '空调停机' in samples, out['cause']


def test_prefix_stripping_avoids_misclassification():
  assert _clean_text('现场人员查看空调温度过高') == '查看空调温度过高'
  # 不剥前缀时「动环平台」会先命中「采集/监控异常」，把漏水抢走
  assert _classify_text('动环平台查看，发现漏水', EVENT_CAUSE_RULES) == '漏水/水系统'
  assert _classify_text('现场人员查看设备损坏', EVENT_CAUSE_RULES) == '设备本体故障'


def test_cause_aggregation_counts_and_shares():
  texts = ['市电停电导致UPS切换', '空调温度过高', '', '未知原因描述', '设备损坏', '温度波动']
  agg = _aggregate(texts, EVENT_CAUSE_RULES)
  assert agg['总数'] == 6 and agg['未标注'] == 1, agg
  assert agg['可归类'] == 2 and agg['未归类'] == 3, agg
  assert agg['未归类占比'] == 60, agg
  by = {i['name']: i for i in agg['items']}
  # 「切换」先命中「运行调节/参数配置」，市电/外部 不再入桶
  assert by['运行调节/参数配置']['count'] == 1, agg['items']
  assert by['设备本体故障']['count'] == 1, agg['items']
  assert by['设备本体故障']['share'] == 20, by   # 分母＝有值文本 5
  assert agg['items'][0]['name'] == '运行调节/参数配置', agg['items']   # 同计数按规则表序


def test_result_aggregation_actions_and_no_action():
  texts = ['设备已恢复正常', '现场检查为误报', '已解除告警', '2T5-UPS4通讯中断告警',
           '联系厂家更换模块', '已通知厂家', '持续观察', '']
  agg = _aggregate(texts, EVENT_RESULT_RULES, no_action_rules=NO_ACTION_RULES)
  assert agg['未标注'] == 1 and agg['未归类'] == 1, agg
  by = {i['name']: i['count'] for i in agg['items']}
  assert by['无需处置'] == 4, by      # 已恢复正常 / 已解除告警 / 通讯中断告警 / 持续观察
  assert by['更换备件'] == 1, by       # 「更换」在「联系厂家」之前先命中（动作桶优先于无动作兜底）
  assert by['上报/待跟进'] == 1, by
  assert agg['未归类'] == 1 and agg['未归类占比'] == 14.3, agg
  assert {i['name']: i['share'] for i in agg['items']} == {
    RESULT_NO_ACTION: 57.1, '更换备件': 14.3, '上报/待跟进': 14.3}, agg['items']


def test_no_action_fallback_only_when_action_buckets_miss():
  assert _result_bucket('联系厂家更换模块，已恢复正常',
                        EVENT_RESULT_RULES, NO_ACTION_RULES) == '更换备件'
  assert _result_bucket('设备已恢复正常', EVENT_RESULT_RULES, NO_ACTION_RULES) == RESULT_NO_ACTION
  assert _result_bucket('现场检查为误报', EVENT_RESULT_RULES, NO_ACTION_RULES) is None


def test_bucket_advice_and_meanings_cover_all_rules():
  cause_names = [n for n, _ in EVENT_CAUSE_RULES]
  assert set(EVENT_CAUSE_MEANINGS) == set(cause_names), (list(EVENT_CAUSE_MEANINGS), cause_names)
  assert set(_CAUSE_ADVICE) == set(cause_names), list(_CAUSE_ADVICE)
  result_names = [n for n, _ in EVENT_RESULT_RULES] + [RESULT_NO_ACTION, RESULT_UNKNOWN]
  assert set(EVENT_RESULT_MEANINGS) == set(result_names), (
    list(EVENT_RESULT_MEANINGS), result_names)
  assert set(_RESULT_ADVICE) == set(result_names) - {RESULT_UNKNOWN}, list(_RESULT_ADVICE)


def test_scope_top_splits_on_punctuation():
  texts = ['A1机房、B1机房', 'A1机房，C1机房；D1机房', 'E1机房\nA1机房', '']
  out = _scope_top(texts)
  assert out['n_with_scope'] == 3 and out['n_tokens'] == 7, out
  by = {i['name']: i for i in out['items']}
  assert by['A1机房']['count'] == 3 and by['A1机房']['share'] == 42.9, out['items']
  assert out['items'][0]['name'] == 'A1机房', out['items']
  assert len(out['items']) <= 10


def test_desc_stats_fill_and_avg_len():
  rows = [_row('T-1', '冷通道温度过高', desc='abc'),
          _row('T-2', '冷通道温度过高', desc='这是描述'),
          _row('T-3', '蓄电池电压低', desc='  ')]
  out = analyze(rows)
  d = out['desc']
  assert d['total'] == 3 and d['filled'] == 2, d
  assert d['fill_pct'] == 66.7 and d['avg_len'] == 3.5, d


def test_topic_text_top_and_case_selection():
  rows = [
    _row('RZKJ-LF-0001', '冷通道温度过高', cause='环境温度过高', result='已恢复',
         desc='发现温度过高', scope='A1机房', level='2'),
    _row('RZKJ-LF-0002', '冷通道温度过低', cause='设定温度过低', result='调整参数',
         desc='发现温度过低并调高设定值', scope='A1机房', level='1'),
    _row('RZKJ-LF-0003', '蓄电池单体电压偏低', cause='设备老化', result='更换备件',
         desc='巡检发现', scope='电池室', level='3'),
  ]
  stats = {'event_topics': {'types': [
    {'name': '冷通道温湿度传感器', 'group': '温湿度', 'count': 2},
    {'name': '蓄电池', 'group': '供配电', 'count': 1},
    {'name': '其他', 'group': '其他', 'count': 9},
    {'name': '未标注', 'group': '未标注', 'count': 4},
  ]}}
  out = analyze(rows, stats=stats)
  tt = out['topic_text']
  assert [t['name'] for t in tt] == ['冷通道温湿度传感器', '蓄电池'], tt
  wh = tt[0]
  assert wh['group'] == '温湿度' and wh['n'] == 2 and wh['total_count'] == 2, wh
  # 原因：行1「环境温度过高」→ 环境因素；行2「设定温度过低」无原因关键词 → 未归类
  assert wh['causes'] == [{'name': '环境因素', 'count': 1, 'share': 50}], wh['causes']
  # 结果：行1「已恢复」→ 无需处置；行2「调整参数」→ 参数调整
  assert wh['results'] == [
    {'name': '参数调整', 'count': 1, 'share': 50},
    {'name': RESULT_NO_ACTION, 'count': 1, 'share': 50}], wh['results']
  assert len(wh['causes']) <= TOPIC_EXTRA_TOP, wh['causes']
  assert wh['causes_rest'] == 0 and wh['results_rest'] == 0, wh
  assert wh['cause_unclassified'] == 1 and wh['result_unclassified'] == 0, wh
  assert wh['cause_unclassified_pct'] == 50 and wh['result_unclassified_pct'] == 0, wh
  assert wh['high_level'] == {'n': 1, 'pct': 50}, wh['high_level']
  assert wh['parks'] == [{'name': '廊坊园区', 'count': 2, 'share': 100}], wh['parks']
  assert wh['advice'] == [
    '主因「环境因素」占 50%，建议核查该区域空调与温湿度传感阈值联动，排查温湿度波动点位',
    '主要处置为「参数调整」占 50%，建议固化参数调整操作规范与复核',
    '该类别原因/结果未说明占 50%/0%，建议完善该类别原因与处置结果填写',
    '0–1 级占 50%（1 单），建议纳入重点管控与复盘',
    '主要发生于廊坊园区（占 100%），建议园区级专项排查',
  ], wh['advice']
  case = wh['case']
  assert case['编号'] == 'RZKJ-LF-0002', case       # 描述/原因/结果字数最多
  assert case['园区'] == '廊坊园区' and case['级别'] == '1级', case
  bt = tt[1]
  assert bt['n'] == 1 and bt['case']['编号'] == 'RZKJ-LF-0003', bt
  assert len(bt['case']['原因摘要']) <= _TRUNC['原因摘要']
  assert len(bt['case']['结果摘要']) <= _TRUNC['结果摘要']
  # 玫瑰图：全部事件类别 × 全部原因桶/结果桶（未归类有值才列）
  rose = out['rose']
  assert rose['n'] == 2 and rose['rows'] == ['蓄电池', '冷通道温湿度传感器'], rose
  assert rose['cause']['cols'] == (
    ['通讯链路故障', '采集/监控异常', '负载/容量变化', '运行调节/参数配置',
     '人员作业/维护', '设备本体故障', '漏水/水系统', '环境因素', '市电/外部',
     '误报/原因不明', '未归类']), rose['cause']['cols']
  assert rose['cause']['matrix'] == [
    [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1],
    [0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 1]], rose['cause']['matrix']
  assert rose['result']['cols'] == [
    '更换备件', '隔离/切换', '参数调整', '紧固/接线/封闭', '重启/复位', '清理/维护',
    '维修/检修', '上报/待跟进', '无需处置'], rose['result']['cols']
  assert rose['result']['matrix'] == [
    [1, 0, 0, 0, 0, 0, 0, 0, 0],
    [0, 0, 1, 0, 0, 0, 0, 0, 1]], rose['result']['matrix']
  # 每行合计＝该类别的有效详情数
  assert [sum(row) for row in rose['cause']['matrix']] == [1, 2], rose['cause']['matrix']
  assert [sum(row) for row in rose['result']['matrix']] == [1, 2], rose['result']['matrix']
  # 非 Top5 类型（其他/未标注）不进入 topic_text
  assert all(t['name'] not in ('其他', '未标注') for t in tt)


def test_aggregate_unclassified_samples_top_and_clip():
  texts = ['u0001', 'u0002', 'u0003', 'u0004', 'u0005', 'u0006'] + ['u0006'] * 5
  agg = _aggregate(texts, EVENT_CAUSE_RULES)
  assert agg['未归类'] == 11, agg
  names = [s['text'] for s in agg['未归类样例']]
  assert len(names) == 5, names
  assert names == ['u0006', 'u0001', 'u0002', 'u0003', 'u0004'], names
  assert agg['未归类样例'][0] == {'text': 'u0006', 'count': 6}, agg['未归类样例']
  long_text = 'q' * 39 + 'A' + 'z' * 10
  agg2 = _aggregate([long_text, long_text, ' ab cd ', 'abcd'], EVENT_CAUSE_RULES)
  assert agg2['未归类'] == 4, agg2
  by = {s['text']: s['count'] for s in agg2['未归类样例']}
  assert by == {'abcd': 2, 'q' * 39 + 'A': 2}, by


def test_analyze_keeps_overall_aggregates():
  rows = [
    _row('T-1', '冷通道温度过高', cause='环境温度过高', result='已恢复',
         desc='abc', scope='A1机房'),
    _row('T-2', '蓄电池电压低', cause='市电停电', result='更换备件',
         desc='', scope='A1机房、B1机房'),
  ]
  out = analyze(rows)
  assert out['available'] and out['n_details'] == 2, out
  assert {i['name'] for i in out['cause']['items']} == {'环境因素', '市电/外部'}
  assert {i['name'] for i in out['result']['items']} == {'无需处置', '更换备件'}
  assert out['scope_top']['n_tokens'] == 3 and out['scope_top']['n_with_scope'] == 2
  assert out['desc'] == {'filled': 1, 'total': 2, 'fill_pct': 50, 'avg_len': 3.0}, out['desc']
  assert out['topic_text'] == []
  assert [p['name'] for p in out['parks']] == ['未标注'], out['parks']
  assert out['overall']['analysis'], out['overall']
  assert '未归类样例' in out['cause'] and '未归类样例' in out['result']


def test_category_advice_thresholds():
  base = {
    'causes': [{'name': '环境因素', 'count': 8, 'share': 80}],
    'results': [],
    'cause_unclassified_pct': 20,
    'result_unclassified_pct': 0,
    'high_level': {'n': 1, 'pct': 3},
    'parks': [{'name': '廊坊园区', 'count': 4, 'share': 40}],
  }
  adv = _category_advice(base)
  assert len(adv) == 4, adv
  assert adv[0] == ('主因「环境因素」占 80%，'
                    '建议核查该区域空调与温湿度传感阈值联动，排查温湿度波动点位'), adv
  assert adv[1] == '该类别原因/结果未说明占 20%/0%，建议完善该类别原因与处置结果填写', adv
  assert adv[2] == '0–1 级占 3%（1 单），建议纳入重点管控与复盘', adv
  assert adv[3] == '主要发生于廊坊园区（占 40%），建议园区级专项排查', adv
  low = {
    'causes': [{'name': '环境因素', 'count': 8, 'share': 80}],
    'results': [],
    'cause_unclassified_pct': 19.9,
    'result_unclassified_pct': 19.9,
    'high_level': {'n': 1, 'pct': 2.9},
    'parks': [{'name': '廊坊园区', 'count': 4, 'share': 39.9}],
  }
  adv = _category_advice(low)
  assert len(adv) == 1 and adv[0].startswith('主因「环境因素」'), adv
  assert _category_advice({'result_unclassified_pct': 25}) == [
    '该类别原因/结果未说明占 0%/25%，建议完善该类别原因与处置结果填写']
  assert _category_advice({}) == [
    '持续跟踪该类别原因与处置结果填写情况，必要时完善填报规范']


def test_topic_text_top5_and_advice_from_data():
  causes = ['人员操作', '市电停电', '漏水报警', '温度过高', '电流波动',
            '通讯中断', '参数错误', '设备损坏', '例行维护']
  rows = [_row(f'A-{i + 1:02d}', '冷通道温度过高', cause=c, result='已恢复',
               level='1' if i == 0 else '2',
               park='廊坊园区' if i < 9 else '佛山园区')
          for i, c in enumerate(causes + ['qq未知1', 'qq未知2', 'qq未知3'])]
  stats = {'event_topics': {
    'types': [{'name': '冷通道温湿度传感器', 'group': '温湿度', 'count': 12}],
    'total': 12}}
  out = analyze(rows, stats=stats)
  tt = out['topic_text']
  assert len(tt) == 1, tt
  e = tt[0]
  assert e['n'] == 12 and e['total_count'] == 12, e
  assert [c['name'] for c in e['causes']] == [
    '通讯链路故障', '负载/容量变化', '运行调节/参数配置', '设备本体故障', '漏水/水系统'], e['causes']
  assert len(e['causes']) == TOPIC_EXTRA_TOP
  assert e['causes_rest'] == 1 and e['cause_unclassified'] == 6, e
  assert e['cause_unclassified_pct'] == 50, e
  assert e['results'] == [{'name': '无需处置', 'count': 12, 'share': 100}], e['results']
  assert e['results_rest'] == 0 and e['result_unclassified'] == 0, e
  assert e['high_level'] == {'n': 1, 'pct': 8.3}, e['high_level']
  assert e['parks'] == [
    {'name': '廊坊园区', 'count': 9, 'share': 75},
    {'name': '佛山园区', 'count': 3, 'share': 25}], e['parks']
  adv = e['advice']
  assert len(adv) == 5, adv
  assert adv[0] == ('主因「通讯链路故障」占 8.3%，'
                    '建议检查网络链路与接口连接，补齐通讯中断告警覆盖')
  assert adv[1] == ('主要处置为「无需处置」占 100%，'
                    '建议复核恢复后趋势与告警阈值策略，防止同类告警反复与无效告警')
  assert adv[2] == '该类别原因/结果未说明占 50%/0%，建议完善该类别原因与处置结果填写'
  assert adv[3] == '0–1 级占 8.3%（1 单），建议纳入重点管控与复盘'
  assert adv[4] == '主要发生于廊坊园区（占 75%），建议园区级专项排查'


def test_park_block_aggregation_and_top_diff():
  rows = [_row(f'RZKJ-LF-{i + 1:04d}', '冷通道温度过高', cause='环境温度过高',
               result='已恢复', level='1' if i == 0 else '2', park='')
          for i in range(11)]
  rows += [_row(f'X-{i + 1:02d}', '蓄电池电压低', cause='市电停电',
                result='更换备件', park='广东润惠科技发展有限公司')
           for i in range(9)]
  stats = {'event_topics': {
    'types': [
      {'name': '冷通道温湿度传感器', 'group': '温湿度', 'count': 11},
      {'name': '蓄电池', 'group': '供配电', 'count': 9},
    ],
    'total': 20}}
  out = analyze(rows, stats=stats)
  parks = out['parks']
  assert [p['name'] for p in parks] == ['廊坊园区', '佛山园区'], parks
  lf, fs = parks
  assert lf['n'] == 11 and lf['share'] == 55, lf
  assert lf['type_mix'] == {
    'items': [{'name': '冷通道温湿度传感器', 'count': 11, 'share': 100}], 'rest_n': 0,
    'all': [{'name': '冷通道温湿度传感器', 'count': 11, 'share': 100}]}, lf
  assert lf['causes'][0] == {'name': '环境因素', 'count': 11, 'share': 100}, lf['causes']
  assert lf['results'][0] == {'name': '无需处置', 'count': 11, 'share': 100}, lf['results']
  assert lf['high_level'] == {'n': 1, 'pct': 9.1}, lf['high_level']
  assert lf['cause_unclassified_pct'] == 0 and lf['result_unclassified_pct'] == 0, lf
  assert lf['top_diff'] == {'name': '冷通道温湿度传感器', 'pp': 45.0}, lf['top_diff']
  assert lf['advice'] == [
    '主导事件类别为「冷通道温湿度传感器」（占 100%），常见原因为「环境因素」，'
    '建议核查该区域空调与温湿度传感阈值联动，排查温湿度波动点位',
    '冷通道温湿度传感器占比高于整体 45.0 个百分点，建议作为该园区重点治理方向',
    '0–1 级占 9.1%（1 单），建议园区级重点管控与复盘',
  ], lf['advice']
  assert fs['n'] == 9 and fs['share'] == 45, fs
  assert fs['top_diff'] == {'name': '蓄电池', 'pp': 55.0}, fs['top_diff']
  assert fs['advice'] == [
    '主导事件类别为「蓄电池」（占 100%），常见原因为「市电/外部」，'
    '建议关注外部供电计划与客户侧变更，完善市电切换与应急演练',
    '蓄电池占比高于整体 55.0 个百分点，建议作为该园区重点治理方向',
  ], fs['advice']
  assert out['overall']['advice'][-1] == (
    '佛山园区的「蓄电池」占比高于整体 55.0 个百分点，建议作为园区级重点治理方向'), \
    out['overall']['advice']


def test_park_top_diff_ignores_other_and_unclassified():
  rows = [_row(f'B-{i + 1:02d}', '奇怪事件甲', cause='温度过高', result='已恢复',
               park='廊坊园区') for i in range(10)]
  rows.append(_row('B-11', '冷通道温度过高', cause='温度过高', result='已恢复',
                   park='廊坊园区'))
  stats = {'event_topics': {
    'types': [
      {'name': '其他', 'group': '其他', 'count': 100},
      {'name': '冷通道温湿度传感器', 'group': '温湿度', 'count': 10},
    ],
    'total': 110}}
  out = analyze(rows, stats=stats)
  p = out['parks'][0]
  assert p['name'] == '廊坊园区' and p['n'] == 11, p
  assert p['type_mix']['items'][0] == {'name': '其他', 'count': 10, 'share': 90.9}, p
  assert p['causes'] == [], p['causes']
  assert p['results'] == [{'name': '无需处置', 'count': 11, 'share': 100}], p['results']
  assert p['top_diff'] is None, p['top_diff']
  assert p['advice'] == [
    '主导分类为「其他」（占 90.9%），建议完善该园区常见事件名称填写',
    '原因/结果未说明占 100%/0%，建议完善原因与处置结果填写',
  ], p['advice']


def test_park_advice_thresholds():
  base = {
    'type_mix': {'items': [{'name': '其他', 'count': 1, 'share': 100}]},
    'causes': [],
    'top_diff': {'name': '蓄电池', 'pp': 5.0},
    'high_level': {'n': 1, 'pct': 3},
    'cause_unclassified_pct': 20,
    'result_unclassified_pct': 0,
  }
  adv = _park_advice(base)
  assert adv == [
    '主导分类为「其他」（占 100%），建议完善该园区常见事件名称填写',
    '蓄电池占比高于整体 5.0 个百分点，建议作为该园区重点治理方向',
    '0–1 级占 3%（1 单），建议园区级重点管控与复盘',
    '原因/结果未说明占 20%/0%，建议完善原因与处置结果填写',
  ], adv
  low = {
    'type_mix': {'items': [{'name': '其他', 'count': 1, 'share': 100}]},
    'causes': [],
    'top_diff': None,
    'high_level': {'n': 1, 'pct': 2.9},
    'cause_unclassified_pct': 19.9,
    'result_unclassified_pct': 3,
  }
  adv = _park_advice(low)
  assert len(adv) == 1 and adv[0].startswith('主导分类为「其他」'), adv
  assert _park_advice({}) == ['持续跟踪，暂无突出集中问题']


def test_overall_positive_rule_advice_when_fully_classified():
  rows = [_row('T-1', '冷通道温度过高', cause='环境温度过高', result='已恢复'),
          _row('T-2', '冷通道温度过高', cause='环境温度过高', result='已恢复')]
  stats = {'event_topics': {
    'types': [{'name': '冷通道温湿度传感器', 'group': '温湿度', 'count': 2, 'share': 100}],
    'total': 2, 'other_n': 0}}
  ov = analyze(rows, stats=stats)['overall']
  assert ov['analysis'] == [
    '事件类别前三位：冷通道温湿度传感器（100%）',
    '主要原因「环境因素」占 100%',
    '主要处理结果「无需处置」占 100%',
    '0–1 级重点单 0 条（占 0%）',
  ], ov['analysis']
  assert len(ov['advice']) == 2, ov['advice']
  assert ov['advice'] == [
    '主因「环境因素」占 100%，建议核查该区域空调与温湿度传感阈值联动，排查温湿度波动点位',
    '主要处置为「无需处置」占 100%，建议复核恢复后趋势与告警阈值策略，防止同类告警反复与无效告警',
  ], ov['advice']
  assert ov['rule_advice'] == [
    '事件名称填写完整，无归「其他」的单',
    '原因分析填写完整，无未归类文本',
    '处理结果填写完整，无未归类文本',
  ], ov['rule_advice']
  assert ov['cause_unclassified_samples'] == [] and ov['result_unclassified_samples'] == []


def test_overall_rule_advice_lists_other_and_unclassified_samples():
  rows = [
    _row('T-1', '冷通道温度过高', cause='环境温度过高', result='已恢复'),
    _row('T-2', '冷通道温度过高', cause='环境温度过高', result='已恢复'),
    _row('T-3', '未知事件甲', cause='xyz未知', result='zznotmatch'),
    _row('T-4', '未知事件乙', cause='xyz未知', result='zznotmatch'),
  ]
  stats = {'event_topics': {
    'types': [
      {'name': '冷通道温湿度传感器', 'group': '温湿度', 'count': 2, 'share': 50},
      {'name': '其他', 'group': '其他', 'count': 2, 'share': 50},
    ],
    'total': 4, 'other_n': 2,
    'other_top_names': [['未知事件甲', 1], ['未知事件乙', 1]]}}
  ov = analyze(rows, stats=stats)['overall']
  assert ov['cause_unclassified_samples'] == [{'text': 'xyz未知', 'count': 2}], ov
  assert ov['result_unclassified_samples'] == [{'text': 'zznotmatch', 'count': 2}], ov
  assert ov['rule_advice'] == [
    '事件名称归「其他」2 条（占 50%），高频名称：未知事件甲（1）、未知事件乙（1），'
    '建议评估是否新增事件类别或规范事件名称填写',
    '原因分析未说明 2 条（占 50%），高频文本：xyz未知（2），建议规范原因填写',
    '处理结果未说明 2 条（占 50%），高频文本：zznotmatch（2），建议规范处理结果填写',
  ], ov['rule_advice']


def test_park_matrix_uses_all_categories_without_rest_bucket():
  from service.scheduled_task.report.render import _et_park_matrix
  parks = [
    {'name': '廊坊园区', 'type_mix': {
      'items': [{'name': '蓄电池', 'count': 3, 'share': 50}],
      'rest_n': 1,
      'all': [{'name': '蓄电池', 'count': 3, 'share': 50},
              {'name': '消防', 'count': 2, 'share': 33},
              {'name': '其他', 'count': 1, 'share': 17}]}},
    {'name': '平湖园区', 'type_mix': {
      'items': [], 'rest_n': 0,
      'all': [{'name': '消防', 'count': 5, 'share': 100}]}},
  ]
  rows, cols, matrix, colors = _et_park_matrix(parks)
  assert rows == ['廊坊园区', '平湖园区'], rows
  assert cols == ['消防', '蓄电池', '其他'], cols
  assert matrix == [[2, 3, 1], [5, 0, 0]], matrix
  assert len(colors) == len(cols), colors


def test_treemap_layout():
  from service.scheduled_task.report.common import _squarify
  W, H = 8.0, 4.5
  assert _squarify([], 0, 0, W, H) == []
  assert _squarify([('a', 0)], 0, 0, W, H) == []
  assert _squarify([('a', -1)], 0, 0, W, H) == []
  items = [('a', 12), ('b', 3), ('c', 0), ('d', 7), ('e', -2), ('f', 1)]
  rects = _squarify(items, 0.0, 0.0, W, H)
  assert [k for k, *_ in rects] == ['a', 'b', 'd', 'f'], rects
  area = 0.0
  eps = 1e-6
  for k, x, y, w, h in rects:
    assert w > 0 and h > 0, (k, w, h)
    assert x >= -eps and y >= -eps and x + w <= W + eps and y + h <= H + eps, (k, x, y, w, h)
    area += w * h
  assert abs(area - W * H) < 1e-4, area
  for i in range(len(rects)):
    _, ax, ay, aw, ah = rects[i]
    for j in range(i + 1, len(rects)):
      _, bx, by, bw, bh = rects[j]
      ox = min(ax + aw, bx + bw) - max(ax, bx)
      oy = min(ay + ah, by + bh) - max(ay, by)
      assert ox <= 1e-6 or oy <= 1e-6, (rects[i], rects[j], ox, oy)


def test_rose_labels_and_adaptive_canvas():
  from service.scheduled_task.report.common import (
    _ROSE_UNIT_IN, _ROSE_X_LIM, _ROSE_Y_LIM,
    _rose_figsize, _rose_value_text, _rose_ylim,
  )
  assert _rose_value_text(3276, 7877) == '3276 单（42%）'
  assert _rose_value_text(0, 100) == '0 单（0%）'
  assert _rose_value_text(1, 5000) == '1 单（<0.1%）'
  assert _rose_value_text(3, 100) == '3 单（3%）'
  assert _rose_value_text(1, 30) == '1 单（3.3%）'
  assert _rose_value_text(1, 10) == '1 单（10%）'

  # 20 个短名（每行若 1 行高）一侧 10 块仍装得下 → 维持默认 Y 限值
  short = [f'类别{i:02d}' for i in range(20)]
  assert _rose_ylim(short) == _ROSE_Y_LIM
  # 24 个 9 字名（折两行）→ 单侧 12 块超限，画布按需加高
  long_names = [f'某事件类别第{i:02d}项' for i in range(24)]
  assert len(long_names[0]) == 9
  assert _rose_ylim(long_names) > _ROSE_Y_LIM
  assert _rose_ylim([]) == _ROSE_Y_LIM

  w, h = _rose_figsize(short)
  assert abs(w - 2 * _ROSE_X_LIM * _ROSE_UNIT_IN) < 1e-9, w
  assert abs(h - 2 * _ROSE_Y_LIM * _ROSE_UNIT_IN) < 1e-9, h
  _, h2 = _rose_figsize(long_names)
  assert h2 > h, (h, h2)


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
