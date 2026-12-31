"""故障工单报告统计的口径断言（纯 Python，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_breakdown_compute`

**不依赖任何外部数据/网络** —— 合成的小数据集刻意构造成能抓住已知坑的形状：

1. **"最多的那个"不能按编码位置取**：样本里 `breakDownLevel` 最多的是 **3级**（既非最小 2 级
   也非最大 4 级）；`breakdownEquipmentType` 最多的是 **冷水机组**（不是列表首项 UPS蓄电池）。
   用位置下标取就会错（2026-10-15 事件报告踩过同名事故）。
2. **`faultHandlingTime` 是毫秒** → 要换算成分钟再分箱/分位；`超时` 用 360 分钟（6 小时）
   为界（严格大于，样本里 1440、2000 两条计入，其余不计入）。
3. **重复＝同园区 + 设备类型 + 发生地点**（故障名几乎不重名；不同园区同名地点不是同一簇）。
4. **`checkEndApprove` 允许为空** → 验收时长整列不可得时要降级，不崩、不编。
5. **确定性**：同一份输入跑两次，结果必须逐字节一致。
"""

import json

import pandas as pd

from service.scheduled_task.report.breakdown_compute import _breakdown_topics, compute_stats
from service.scheduled_task.report.common import _pct

_WINDOW = {'cur': ('2026-10-05', '2026-10-11'), 'prev': ('2026-09-28', '2026-10-04')}


def _ms(day: str, hour: int = 8) -> int:
  """北京时间某天的某个钟点 → 毫秒时间戳。"""
  ts = pd.Timestamp(f'2026-10-{day} {hour:02d}:00:00', tz='Asia/Shanghai')
  return int(ts.timestamp() * 1000)


def _mins(minutes: float) -> int:
  """分钟 → `faultHandlingTime` 的毫秒（真实字段就是这个单位）。"""
  return int(minutes * 60000)


def _fixture() -> pd.DataFrame:
  """8 行合成数据。每一列的分布都是刻意设计的（见模块 docstring）。"""
  return pd.DataFrame([
    # ticketNo occur       projectName dc      specialty level status stage checkApprove  faultTime        equip     site      companyName
    ['T-1', _ms('05', 8),  'X', 'A分部', 1, 2, 1, 5, '',            _mins(10),   'UPS蓄电池', 'M1-301', 'A园区'],
    ['T-2', _ms('05', 9),  'X', 'A分部', 2, 3, 1, 5, '',            _mins(20),   'UPS蓄电池', 'M1-301', 'A园区'],
    ['T-3', _ms('05', 10), 'X', 'A分部', 2, 3, 1, 2, '',            _mins(30),   '冷水机组',  'M1-301', 'A园区'],
    ['T-4', _ms('05', 11), 'Y', 'A分部', 2, 3, 1, 5, None,          _mins(45),   '冷水机组',  'M1-302', 'A园区'],
    ['T-5', _ms('05', 12), 'Z', 'A分部', 2, 4, 2, 2, '',            _mins(2000), '冷却塔',    'M2-101', 'B园区'],
    ['T-6', _ms('06', 8),  'W', 'B分部', 4, 4, 1, 5, '',            _mins(5),    '冷却塔',    'M2-101', 'B园区'],
    ['T-7', _ms('06', 9),  'V', 'B分部', 4, 4, 1, 5, None,          _mins(1440), 'CDU',      'M2-102', 'B园区'],
    ['T-8', _ms('06', 10), 'U', 'B分部', 4, 3, 1, 5, '',            _mins(15),   '冷水机组',  'M1-303', 'B园区'],
  ], columns=['ticketNo', 'occurrenceTime', 'projectName', 'dc', 'specialty', 'breakDownLevel',
              'status', 'stage', 'checkEndApprove', 'faultHandlingTime',
              'breakdownEquipmentType', 'occurrenceSite', 'companyName']).assign(
    deleteTime=0,                      # 真实数据里恒为 0（软删标记，不是结束时间）
  )


def test_distributions():
  """分布按**编码**排序（跨期显示顺序稳定）；故障级别字段名是 `breakDownLevel`。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  assert s['total'] == 8, s['total']
  # 日均按**统计期自然日**（7 天）算，不按"有单的 2 天"（否则与 7 天趋势图自相矛盾）
  assert s['daily_avg'] == 1.1, s['daily_avg']
  assert [(r['label'], r['count']) for r in s['level']] == [
    ('2级', 1), ('3级', 4), ('4级', 3)], s['level']
  assert [(r['label'], r['count']) for r in s['specialty']] == [
    ('供配电', 1), ('制冷', 4), ('智能化', 3)], s['specialty']
  assert s['park'][0]['name'] == 'A园区' and s['park'][0]['count'] == 4, s['park']


def test_kpi_cards_pick_max_by_count():
  """**回归闸**：卡片取"最多"必须按**计数**，不能按编码/列表位置。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  assert s['kpi']['top_level']['value'] == '3级', s['kpi']['top_level']
  assert s['kpi']['top_specialty']['value'] == '制冷', s['kpi']['top_specialty']
  assert s['kpi']['equipment_top']['value'] == '冷水机组', s['kpi']['equipment_top']
  assert '3' in s['kpi']['equipment_top']['sub'], s['kpi']['equipment_top']


def test_equipment_top10_compare():
  """设备类型计数、类别数、本期/上期对比字段；旧的 pareto/cum_pct 已删。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  e = s['equipment']
  assert e['classes'] == 4, e
  assert [(r['name'], r['count']) for r in e['rows']] == [
    ('冷水机组', 3), ('UPS蓄电池', 2), ('冷却塔', 2), ('CDU', 1)], e['rows']
  # 无上期 → prev 为 None（不是 0），三个比量字段全 None（写 0 会被读成「上期 0%」）
  assert all(r['prev'] is None and r['delta_count'] is None and r['delta_pp'] is None
             for r in e['rows']), e['rows']
  assert 'pareto' not in e and 'cum_pct' not in e and 'scatter' not in e, e.keys()


def test_equipment_mom_delta():
  """设备类型环比＝本期−上期；上期有、本期归零的类目也出现（键取并集，count=0）。"""
  prev = pd.DataFrame({'breakdownEquipmentType': [
    '冷水机组', '冷水机组', '冷却塔', '冷却塔', '冷却塔', '冷却塔', '新设备X']})
  s = compute_stats(_fixture(), prev, _WINDOW)       # 本期 8 单；上期 7 单
  rows = {r['name']: r for r in s['equipment']['rows']}
  assert rows['冷水机组']['prev'] == 2 and rows['冷水机组']['delta_count'] == 1, rows['冷水机组']
  assert rows['冷却塔']['prev'] == 4 and rows['冷却塔']['delta_count'] == -2, rows['冷却塔']
  assert rows['新设备X']['count'] == 0 and rows['新设备X']['prev'] == 1, rows['新设备X']
  assert rows['新设备X']['delta_count'] == -1, rows['新设备X']
  assert rows['冷水机组']['prev_pct'] == 28.6 and rows['冷水机组']['delta_pp'] == 8.9, rows['冷水机组']
  # 类别数只算本期出现过的（4），上期特有、本期 0 单的「新设备X」不算本期类别
  assert len(s['equipment']['rows']) == 5, s['equipment']['rows']
  assert s['equipment']['classes'] == 4, s['equipment']


def test_fault_duration():
  """`faultHandlingTime`（毫秒）→ 分钟分位/分箱；超时用 360 分钟（6 小时）严格大于。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  a = s['accept']
  assert a['valid'] == 8 and a['rows'] == 8, a
  assert a['p50'] == 25.0, a           # [5,10,15,20,30,45,1440,2000] 的中位数
  assert a['max'] == 2000.0, a
  assert sum(a['hist']['counts']) == 8, a['hist']
  # 超时＝处理时长 > 360 分钟：1440、2000 两条计入
  assert (a['over_6h_n'], a['over_6h_rate']) == (2, 25.0), a
  # 超时率分母＝有效处理时长单数（正文与风险质量行同源，不再用总单量）
  assert s['quality']['over_6h_base'] == a['valid'], s['quality']
  # 不足 1 小时按分钟显示（2026-10-29 起 >60 分钟才换算成小时）
  assert a['readable']['p50'] == '25 分钟', a['readable']
  # 验收时长单独解析（样本里全部为空 → 不可得），不影响处理时长
  assert a['approve_valid'] == 0 and a['approve_p50'] is None, a
  # 按级别分组只含有时长的级别
  assert set(a['by_level']) == {'2级', '3级', '4级'}, a['by_level']


def test_fault_duration_yearly_coarse_bins():
  """年度故障处理时长改 5 档粗档（≤1时/1-6时/6-24时/1-3天/>3天）；周/月报仍 9 档。"""
  yearly = dict(_WINDOW, period='yearly')
  a = compute_stats(_fixture(), pd.DataFrame(), yearly)['accept']
  assert a['hist']['labels'] == ['≤1时', '1-6时', '6-24时', '1-3天', '>3天'], a['hist']
  # 样本分钟 [5,10,15,20,30,45,1440,2000] → ≤1时 6 单、1-3天 2 单
  assert a['hist']['counts'] == [6, 0, 0, 2, 0], a['hist']
  # 分界左闭右开：[60,360) 归 1-6时、[360,1440) 归 6-24时（360 分钟＝6 小时）
  df = pd.DataFrame([
    ['B-1', _ms('05', 8), 'X', 'A分部', 1, 2, 1, 5, '', _mins(60), 'UPS', 'S1', 'A园区'],
    ['B-2', _ms('05', 9), 'X', 'A分部', 1, 2, 1, 5, '', _mins(360), 'UPS', 'S1', 'A园区'],
    ['B-3', _ms('05', 10), 'X', 'A分部', 1, 2, 1, 5, '', _mins(1440), 'UPS', 'S1', 'A园区'],
  ], columns=_fixture().columns[:-1]).assign(deleteTime=0)
  b = compute_stats(df, pd.DataFrame(), yearly)['accept']['hist']
  assert b['counts'] == [0, 1, 1, 1, 0], b
  # 周报（无 period 键）仍是 9 档
  w = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)['accept']['hist']
  assert len(w['labels']) == 9, w


def test_overdue_block():
  """超时清单：阈值 360、按时长降序，severe 是 all 的前 5 条，时间转北京时间。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  od = s['overdue']
  assert od['threshold_min'] == 360 and od['n'] == 2, od
  assert od['base'] == 8 and od['rate'] == 25.0, od
  assert od['all_count'] == 2, od
  assert [r['ticketNo'] for r in od['all']] == ['T-5', 'T-7'], od['all']
  assert od['severe'] == od['all'][:5], od['severe']
  top = od['all'][0]
  assert top['minutes'] == 2000.0 and top['level'] == '4级', top
  assert top['occurred'] == '2026-10-05 12:00', top     # occurrenceTime 毫秒 → 北京时间
  assert top['readable'] and top['equipmentType'] == '冷却塔', top


def test_repeat_by_equipment_site():
  """重复 = **同园区 + 同类设备在同一地点**反复故障（不是按故障名称），簇名无 `@`、无公司名。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  assert s['quality']['repeat_classes'] == 2, s['quality']
  assert s['quality']['repeat_n'] == 4, s['quality']
  assert s['quality']['repeat_rate'] == 50.0, s['quality']
  names = {r['name'] for r in s['repeat']}
  assert names == {'A园区｜UPS蓄电池（M1-301）', 'B园区｜冷却塔（M2-101）'}, names
  assert all(' @ ' not in r['name'] for r in s['repeat']), s['repeat']
  r = {x['name']: x for x in s['repeat']}['A园区｜UPS蓄电池（M1-301）']
  assert (r['park'], r['equipment'], r['site']) == ('A园区', 'UPS蓄电池', 'M1-301'), r
  assert r['parks'] == ['A园区'], r


def test_repeat_keeps_parks_apart():
  """**回归闸**：同名地点在不同园区**不合并**成一簇（2026-12-26 事故：M1冷冻站跨园区并成 15 次）。"""
  df = pd.DataFrame([
    ['T-1', '冷水机组', 'M1冷冻站', '润泽科技发展有限公司'],
    ['T-2', '冷水机组', 'M1冷冻站', '润泽科技发展有限公司'],
    ['T-3', '冷水机组', 'M1冷冻站', '重庆润泽智惠大数据有限公司'],
    ['T-4', '冷水机组', 'M1冷冻站', '重庆润泽智惠大数据有限公司'],
  ], columns=['ticketNo', 'breakdownEquipmentType', 'occurrenceSite', 'companyName'])
  s = compute_stats(df, pd.DataFrame(), _WINDOW)
  names = {r['name'] for r in s['repeat']}
  assert names == {'廊坊园区｜冷水机组（M1冷冻站）', '重庆园区｜冷水机组（M1冷冻站）'}, names
  assert s['quality']['repeat_classes'] == 2, s['quality']
  assert all(r['count'] == 2 for r in s['repeat']), s['repeat']
  assert all('润泽' not in r['name'] and '润泽' not in ''.join(r['parks'])
             for r in s['repeat']), s['repeat']


def test_quality_and_reject():
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  q = s['quality']
  assert q['reject_n'] == 1 and q['reject_rate'] == 12.5, q
  assert q['closed_n'] == 6 and q['closed_rate'] == 75.0, q


def test_deterministic():
  """同一份输入 → 结果逐字节一致（"固定口径"的底线）。"""
  a = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  b = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  assert json.dumps(a, sort_keys=True, ensure_ascii=False) == \
         json.dumps(b, sort_keys=True, ensure_ascii=False)


def test_empty_duration_degrades():
  """`faultHandlingTime` 整列缺失/全空 → 标"数据不可得"，**不崩、不编**。"""
  df = _fixture()
  df['faultHandlingTime'] = None
  s = compute_stats(df, pd.DataFrame(), _WINDOW)
  a = s['accept']
  assert a['available'] is False, a
  assert a['valid'] == 0 and a['p50'] is None, a
  assert sum(a['hist']['counts']) == 0, a['hist']
  assert a['by_level'] == {}, a['by_level']
  assert s['kpi']['p90_duration']['value'] == '—', s['kpi']['p90_duration']
  # 其余统计不受影响
  assert s['total'] == 8 and s['kpi']['equipment_top']['value'] == '冷水机组'


def test_without_equipment_column():
  """连设备类型列都没有 → 该维度整体降级，不崩。"""
  df = _fixture().drop(columns=['breakdownEquipmentType'])
  s = compute_stats(df, pd.DataFrame(), _WINDOW)
  assert s['equipment']['rows'] == [] and s['equipment']['classes'] == 0, s['equipment']
  assert s['kpi']['equipment_top']['value'] == '—', s['kpi']['equipment_top']
  assert s['quality']['repeat_classes'] == 0, s['quality']


def test_detail_targets_fall_back_to_equipment():
  """第 10 章的代表单：**重复聚类为空时按设备类型 Top 补足**（否则该章整章空着）。"""
  df = _fixture().drop(columns=['occurrenceSite'])      # 无地点 → 重复聚类为空
  s = compute_stats(df, pd.DataFrame(), _WINDOW)
  assert s['quality']['repeat_classes'] == 0, s['quality']
  t = s['detail_targets']
  assert t, '重复为空时必须按设备类型补足代表单'
  assert len(t) == len(set(t)), t                       # 去重
  # 4 类设备各取一张代表单（冷水机组 3 单取编号最小的 T-3，其余同类各 1-2 单）
  assert set(t) == {'T-1', 'T-3', 'T-5', 'T-7'}, t
  # 有重复时优先取重复单（UPS@M1-301 → T-1、冷却塔@M2-101 → T-5，均取编号最小的一张）
  s2 = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  assert s2['detail_targets'][:2] == ['T-1', 'T-5'], s2['detail_targets']


def test_trend_uses_full_window_axis():
  """趋势按**窗口完整日期轴**：没单的日期补 0，`prev` 与 `labels` 等长（不再错位）。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  t = s['trend']
  assert len(t['labels']) == 7 and len(t['cur']) == 7 and len(t['prev']) == 7, t
  assert t['labels'] == ['10-05', '10-06', '10-07', '10-08', '10-09', '10-10', '10-11'], t
  assert t['cur'] == [5, 3, 0, 0, 0, 0, 0], t['cur']
  assert sum(t['cur']) == s['total'], t
  assert t['prev_days'][0] == '2026-09-28' and t['prev_days'][-1] == '2026-10-04', t


def test_without_prev_period():
  """没有上一期数据 → 环比为空、园区上期为 0，不崩。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  assert s['prev_total'] == 0 and s['mom']['pct'] is None, s['mom']
  assert all(p['prev'] == 0 for p in s['park']), s['park']


def test_dept_distribution():
  """故障部门分布（按 `dc`）：按 (次数降序, 名称升序) 稳定排序；缺列降级为空（第 7 章维度）。

  刻意**不用** `occurrenceSite`：那是手写自由文本、每单唯一，做不出 TOP（真实数据 56 单 → 56 个地点）。
  """
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  dept = s['dept']
  assert dept['classes'] == 2, dept
  assert [(r['name'], r['count']) for r in dept['rows']] == [
    ('A分部', 5), ('B分部', 3)], dept['rows']
  # 无上期 → prev 全 0、delta == count（发散条形的数据源）
  assert all(r['prev'] == 0 and r['delta'] == r['count'] for r in dept['rows']), dept['rows']
  assert s['kpi']['dept_top']['value'] == 'A分部', s['kpi']['dept_top']
  assert '5 单' in s['kpi']['dept_top']['sub'], s['kpi']['dept_top']
  assert '2 个部门' in s['kpi']['dept_top']['sub'], s['kpi']['dept_top']
  s2 = compute_stats(_fixture().drop(columns=['dc']), pd.DataFrame(), _WINDOW)
  assert s2['dept'] == {'rows': [], 'classes': 0, 'min_n': 3}, s2['dept']
  assert s2['kpi']['dept_top']['value'] == '—', s2['kpi']['dept_top']


def test_dept_mom_delta():
  """部门环比＝本期−上期（发散条形：增为正/减为负）；本期归零的部门也要出现（键取并集）。"""
  prev = pd.DataFrame({'dc': ['A分部', 'A分部', 'B分部', 'B分部', 'B分部', 'B分部', 'C分部']})
  s = compute_stats(_fixture(), prev, _WINDOW)          # 本期 A5 / B3；上期 A2 / B4 / C1
  rows = {r['name']: r for r in s['dept']['rows']}
  assert rows['A分部']['prev'] == 2 and rows['A分部']['delta'] == 3, rows['A分部']
  assert rows['B分部']['prev'] == 4 and rows['B分部']['delta'] == -1, rows['B分部']
  assert rows['C分部']['count'] == 0 and rows['C分部']['delta'] == -1, rows['C分部']


def test_dept_duration_compare():
  """部门处理时长（第 7 章）：单期有效样本 <3 不给 P50/P90（也不判方向），但单量行照留。

  夹具本期：A分部 5 单（p50=30）、B分部 3 单（p50=15）；本期无 C分部。
  上期：A分部 3 单（p50=200）、B分部 2 单（不足）、C分部 3 单（p50=60）。
  """
  prev = pd.DataFrame({
    'dc': ['A分部'] * 3 + ['B分部'] * 2 + ['C分部'] * 3,
    'faultHandlingTime': [_mins(100), _mins(200), _mins(300),
                          _mins(10), _mins(20),
                          _mins(50), _mins(60), _mins(70)],
  })
  s = compute_stats(_fixture(), prev, _WINDOW)
  assert [r['name'] for r in s['dept']['rows']] == ['A分部', 'B分部', 'C分部'], s['dept']['rows']
  rows = {r['name']: r for r in s['dept']['rows']}
  # A分部：两期都有 ≥3 样本 → 差值 30 - 200 = 下降 170 分钟
  a = rows['A分部']
  assert (a['n_valid'], a['p50'], a['prev_p50'], a['p50_delta']) == (5, 30.0, 200.0, -170.0), a
  # B分部：上期仅 2 单 → 上期无同期数据，不给趋势
  b = rows['B分部']
  assert (b['n_valid'], b['p50'], b['prev_p50'], b['p50_delta']) == (3, 15.0, None, None), b
  # C分部：本期 0 单（本期时长无值）→ 行仍在（union），上期有值但本期缺 → 差值为 None
  c = rows['C分部']
  assert (c['count'], c['p50'], c['prev_p50'], c['p50_delta']) == (0, None, 60.0, None), c
  # 缺 `faultHandlingTime` 列 → 时长列整体不可得（不崩），单量行仍在
  s2 = compute_stats(_fixture().drop(columns=['faultHandlingTime']), pd.DataFrame(), _WINDOW)
  assert all(r['p50'] is None and r['p50_delta'] is None for r in s2['dept']['rows']), s2['dept']


def test_park_level_matrix():
  """各园区 × 故障级别（第 5 章横向堆叠条）：行=园区（按单量降序）、列=级别（按编码升序）。

  夹具：A园区=T1-4（级别 2/3/3/3）、B园区=T5-8（级别 4/4/4/3）→
  A=[2级1,3级3,4级0]、B=[2级0,3级1,4级3]。
  """
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  pl = s['park_level']
  assert pl['parks'] == ['A园区', 'B园区'], pl
  assert pl['levels'] == ['2级', '3级', '4级'], pl
  assert pl['matrix'] == [[1, 3, 0], [0, 1, 3]], pl['matrix']


def test_park_level_extras_has_pct():
  """各园区级别构成带**预计算占比**（图表解析要写"哪个园区高等级占比高"，解读层禁四则运算）。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  rows = {r['园区']: r for r in s['extras']['各园区级别构成']}
  a, b = rows['A园区'], rows['B园区']                     # A=T1-4(2/3/3/3)、B=T5-8(4/4/4/3)
  assert a['合计'] == 4 and a['3级'] == 3 and a['3级占比'] == 75.0, a
  assert b['合计'] == 4 and b['4级占比'] == 75.0 and b['2级占比'] == 0.0, b
  for r in (a, b):                                       # 各级计数之和 = 合计；占比之和 ≈ 100
    lv_keys = [k for k in r if k.endswith('级') and not k.endswith('占比')]
    assert sum(r[k] for k in lv_keys) == r['合计'], r
    assert round(sum(r[f'{k}占比'] for k in lv_keys), 1) == 100.0, r


def test_existing_risk():
  """现存风险清单（第 10 章）：未关闭 / 长时间未处理 / 重复故障，各带代表工单。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  r = s['risk']
  assert (r['open_n'], r['open_rate']) == (2, 25.0), r        # T-3、T-5 的 stage=2
  assert (r['long_n'], r['long_rate']) == (0, 0.0), r          # 无一条 > 3 天
  assert r['high_open_n'] == 0, r                              # 夹具无 0–1 级故障
  assert [row['风险'] for row in r['rows']] == [
    '未关闭故障单', '长时间未处理（超 3 天）', '重复故障（园区·设备类型·发生地点）'], r['rows']
  assert r['rows'][0]['代表工单'] == ['T-3', 'T-5'], r['rows'][0]
  assert r['rows'][2]['单数'] == 4, r['rows'][2]              # UPS@M1-301 + 冷却塔@M2-101


def test_scorecard_dimensions_and_meanings():
  """综合评分：5 个业务维度、0~100、含义非空，且与本章统计口径同源。"""
  s = compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  sc = s['scorecard']
  assert [r['维度'] for r in sc['rows']] == \
         ['规模控制', '处理时效', '闭环质量', '重复故障管控', '高危故障管控'], sc
  assert len(sc['cur']) == len(sc['prev']) == 5, sc
  assert all(0 <= v <= 100 for v in sc['cur'] + sc['prev']), sc
  assert all(r['含义'].strip() for r in sc['rows']), sc
  q = s['quality']
  assert sc['cur'][1] == round(max(40.0, 100 - 0.6 * q['over_6h_rate']), 1), sc
  assert sc['cur'][2] == round(0.6 * q['closed_rate'] + 0.4 * (100 - q['reject_rate']), 1), sc
  assert sc['cur'][3] == round(100 - q['repeat_rate'], 1), sc
  assert sc['cur'][4] == round(100 - s['risk']['high_open_n'] / s['total'] * 100, 1), sc
  # 每行并列真实指标文案（趋势参考表用，与评分同源）
  assert all(r.get('本期数据') and r.get('上一期数据') for r in sc['rows']), sc
  assert sc['rows'][0]['本期数据'] == f"{s['total']} 起", sc
  assert sc['rows'][1]['本期数据'] == f"超 6 小时占比 {q['over_6h_rate']}%", sc
  assert sc['rows'][2]['本期数据'] == \
         f"关闭率 {q['closed_rate']}% · 驳回率 {q['reject_rate']}%", sc
  assert sc['rows'][3]['本期数据'] == f"重复故障占比 {q['repeat_rate']}%", sc
  assert sc['rows'][4]['本期数据'] == \
         f"高等级未关闭占比 {_pct(int(s['risk']['high_open_n']), s['total'])}%", sc


def test_high_open_counts_only_level_0_1_unclosed():
  """高危未关闭＝0–1 级且未关闭（数字越小越严重），与第 10 章 0–1 级口径同源。"""
  df = _fixture().copy()
  df['breakDownLevel'] = [0, 1, 1, 2, 4, 2, 3, 4]
  df['stage'] = [2, 2, 5, 2, 2, 5, 5, 5]
  s = compute_stats(df, pd.DataFrame(), _WINDOW)
  # 0 级未关闭(T-1) + 1 级未关闭(T-2)；T-3 是 1 级但已关闭、T-4/T-5 是 2/4 级 → 不计
  assert s['risk']['high_open_n'] == 2, s['risk']
  assert s['risk']['open_n'] == 4, s['risk']


def test_breakdown_topics_groups_and_types():
  """`breakdown_topics`（年度故障新增）：专业 groups + 设备类型 types + 级别/园区/部门下钻。"""
  bt = _breakdown_topics(_fixture(), pd.DataFrame(), park_label='默认园区')
  assert bt['total'] == 8 and bt['prev_total'] == 0, bt
  assert [g['name'] for g in bt['groups']] == ['供配电', '制冷', '智能化', '其他'], bt['groups']
  g = {r['name']: r for r in bt['groups']}
  assert (g['供配电']['count'], g['供配电']['share']) == (1, 12.5), g['供配电']
  assert (g['制冷']['count'], g['制冷']['share']) == (4, 50), g['制冷']
  assert (g['智能化']['count'], g['智能化']['share']) == (3, 37.5), g['智能化']
  assert g['其他']['count'] == 0 and g['其他']['levels'] == {}, g['其他']
  # 无上期 → prev_count / delta_count / delta_pp 全 None（不写 0）
  assert all(r['prev_count'] is None and r['delta_count'] is None
             and r['delta_pp'] is None for r in bt['groups']), bt['groups']
  # 专业分组下钻：级别按编码升序，园区/部门/设备类型 Top 按计数降序
  zl = g['制冷']
  assert zl['levels'] == {'3级': 3, '4级': 1}, zl
  assert zl['parks'] == [['A园区', 3], ['B园区', 1]], zl
  assert zl['dcs'] == [['A分部', 4]], zl
  assert zl['top_types'] == [['冷水机组', 2], ['UPS蓄电池', 1], ['冷却塔', 1]], zl
  # types 排序：count 降序 → 上期 count 降序 → 名称升序；group 取该类型最常见的专业
  assert [(r['name'], r['count']) for r in bt['types']] == [
    ('冷水机组', 3), ('UPS蓄电池', 2), ('冷却塔', 2), ('CDU', 1)], bt['types']
  t = {r['name']: r for r in bt['types']}
  assert t['冷水机组']['group'] == '制冷', t['冷水机组']
  assert t['UPS蓄电池']['group'] == '供配电', t['UPS蓄电池']   # 1:1 平票按专业名升序
  assert t['冷却塔']['group'] == '制冷', t['冷却塔']
  assert t['CDU']['group'] == '智能化', t['CDU']
  assert t['UPS蓄电池']['levels'] == {'2级': 1, '3级': 1}, t['UPS蓄电池']
  assert t['UPS蓄电池']['top_names'] == [['M1-301', 2]], t['UPS蓄电池']
  assert t['冷水机组']['top_names'] == [
    ['M1-301', 1], ['M1-302', 1], ['M1-303', 1]], t['冷水机组']
  assert t['CDU']['share'] == 12.5 and t['CDU']['delta_count'] is None, t['CDU']
  assert (bt['classified'], bt['unclassified'], bt['cov_pct']) == (8, 0, 100), bt
  assert bt['other_n'] == 0 and bt['other_top_names'] == [], bt
  assert bt['unclassified_top_names'] == [], bt


def test_breakdown_topics_with_prev():
  """上期同规则重算：prev_count / delta_count / delta_pp；上期特有类型补到 types 末尾。"""
  prev = pd.DataFrame({
    'specialty': [1, 2, 2, 99],
    'breakdownEquipmentType': ['UPS蓄电池', '冷水机组', '冷水机组', '旧设备'],
  })
  bt = _breakdown_topics(_fixture(), prev)
  assert bt['prev_total'] == 4, bt
  g = {r['name']: r for r in bt['groups']}
  assert (g['供配电']['prev_count'], g['供配电']['delta_count'],
          g['供配电']['delta_pp']) == (1, 0, -12.5), g['供配电']
  assert (g['制冷']['prev_count'], g['制冷']['delta_count'],
          g['制冷']['delta_pp']) == (2, 2, 0), g['制冷']
  assert (g['智能化']['prev_count'], g['智能化']['delta_count'],
          g['智能化']['delta_pp']) == (0, 3, 37.5), g['智能化']
  # 未知数字专业码（99）→ 未标注：本期无未标注行，不追加进 groups
  assert [r['name'] for r in bt['groups']] == ['供配电', '制冷', '智能化', '其他'], bt['groups']
  rows = {r['name']: r for r in bt['types']}
  assert rows['冷水机组']['prev_count'] == 2 and rows['冷水机组']['delta_count'] == 1, rows['冷水机组']
  assert rows['冷水机组']['delta_pp'] == -12.5, rows['冷水机组']
  assert rows['冷却塔']['prev_count'] == 0 and rows['冷却塔']['delta_count'] == 2, rows['冷却塔']
  assert rows['旧设备']['count'] == 0 and rows['旧设备']['prev_count'] == 1, rows['旧设备']
  assert rows['旧设备']['delta_count'] == -1, rows['旧设备']
  # 上期特有类型的 group 降级为「其他」（本期无它的专业记录）
  assert rows['旧设备']['group'] == '其他', rows['旧设备']
  assert [r['name'] for r in bt['types']] == [
    '冷水机组', 'UPS蓄电池', '冷却塔', 'CDU', '旧设备'], bt['types']


def test_breakdown_topics_labels():
  """专业/级别标签解码与兜底：码值→中文、中文串放行、未知码/空→未标注；`level` 列回退。"""
  df = pd.DataFrame([
    # specialty, breakDownLevel, equip, site, companyName, dc
    [1,    3,    'UPS蓄电池', 'M1-301', 'A园区', 'A分部'],
    ['制冷', '3',  None,        'M1-301', '',      None],
    ['99',   None, 'CDU',       '',       'B园区', 'B分部'],
    [8,     4,    'UPS蓄电池', '',       'B园区', 'B分部'],
    [None,  2,    'UPS蓄电池', '',       '',      ''],
  ], columns=['specialty', 'breakDownLevel', 'breakdownEquipmentType',
              'occurrenceSite', 'companyName', 'dc'])
  bt = _breakdown_topics(df, pd.DataFrame(), park_label='默认园区')
  g = {r['name']: r for r in bt['groups']}
  # 有「未标注」专业行 → groups 末尾追加「未标注」
  assert [r['name'] for r in bt['groups']] == \
         ['供配电', '制冷', '智能化', '其他', '未标注'], bt['groups']
  assert (g['供配电']['count'], g['制冷']['count'], g['智能化']['count']) == (1, 1, 0), g
  assert g['其他']['count'] == 1 and g['未标注']['count'] == 2, g   # '99' 与 None 都归未标注
  assert g['供配电']['levels'] == {'3级': 1}, g['供配电']
  assert g['制冷']['levels'] == {'3级': 1}, g['制冷']             # 字符串 '3' 解码成 3级
  assert g['未标注']['levels'] == {'2级': 1, '未标注': 1}, g['未标注']
  assert g['制冷']['parks'] == [['默认园区', 1]], g['制冷']       # 园区空回退 park_label
  assert g['制冷']['dcs'] == [['未标注', 1]], g['制冷']           # 部门空归未标注
  t = {r['name']: r for r in bt['types']}
  assert t['UPS蓄电池']['levels'] == {'2级': 1, '3级': 1, '4级': 1}, t['UPS蓄电池']
  assert t['UPS蓄电池']['top_names'] == [['M1-301', 1]], t['UPS蓄电池']
  assert t['CDU']['group'] == '未标注' and t['未标注']['group'] == '制冷', t
  # 设备类型空 1 条 → 未标注类型，计入 unclassified / 覆盖缺口，不取 occurrenceSite
  assert (bt['classified'], bt['unclassified'], bt['cov_pct']) == (4, 1, 80), bt
  assert bt['unclassified_top_names'] == [['（空设备类型）', 1]], bt
  assert t['未标注']['top_names'] == [], t['未标注']
  # 无 breakDownLevel 列 → 回退 level 列；None 级别归「未标注」
  df2 = pd.DataFrame({
    'specialty': [1, 2], 'level': ['3', None],
    'breakdownEquipmentType': ['CDU', 'CDU']})
  bt2 = _breakdown_topics(df2, pd.DataFrame())
  assert bt2['types'][0]['levels'] == {'3级': 1, '未标注': 1}, bt2['types']


def test_breakdown_topics_yearly_only():
  """`stats['breakdown_topics']` 只在年度分支写入；周报 / 月报不带该键。"""
  yearly = {'cur': ('2026-01-01', '2026-12-31'),
            'prev': ('2025-01-01', '2025-12-31'), 'period': 'yearly'}
  s = compute_stats(_fixture(), pd.DataFrame(), yearly)
  bt = s.get('breakdown_topics')
  assert bt and bt['total'] == 8 and len(bt['groups']) == 4 and len(bt['types']) == 4, bt
  assert 'breakdown_topics' not in compute_stats(_fixture(), pd.DataFrame(), _WINDOW)
  monthly = compute_stats(_fixture(), pd.DataFrame(), dict(_WINDOW, period='monthly'))
  assert 'breakdown_topics' not in monthly


def main() -> int:
  """无框架跑法：逐个跑测试函数，打印结果并返回退出码。"""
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
    except Exception as e:                        # noqa: BLE001 — 自检脚本要报告一切异常
      failed.append(name)
      print(f'  ERROR {name}: {type(e).__name__}: {e}')
  print(f'\n{len(tests) - len(failed)}/{len(tests)} 通过'
        + (f'，失败：{failed}' if failed else ''))
  return 1 if failed else 0


if __name__ == '__main__':
  raise SystemExit(main())
