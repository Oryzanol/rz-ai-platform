"""「数据事实 + 依据校验」的口径断言（纯 Python，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_report_facts`

**不依赖任何外部数据/网络**。合成数据刻意构造成能抓住这次实测事故的形状：

1. **对齐矩阵不能直接喂模型**：`惠州A3分部 = [0,4,10,0]` 与名字相近的 `A3分部 = [1,5,10,1]`
   放在同一份数据里 —— 真实报告就是在这里读出「惠州A3分部 4 级密集」（实为 0）。
   事实化后**每一格坐标写全**，且零格由「其余 N 个组合为 0 单」兜底，模型无从猜。
2. **设备类型 Top10 的本期/上期对比折进同一条**：`delta_count` 由平台算好、与设备类型绑死，模型不做减法。
3. **依据校验**：缺依据、引用了不存在编号的句子**整条丢弃**；合规的保留并**拍平成 str**。
4. **确定性**：同一份输入跑两次，结果必须逐字节一致。
"""

import json

from service.scheduled_task.report.common import (
  DEPT_TABLE_LIMIT, _date_axis, _month_rhythm, _mom_top)
from service.scheduled_task.report.facts import _dept_facts, build_facts
from service.scheduled_task.report.narrate import _validate_section
from service.scheduled_task.report.spec import (
  BREAKDOWN_MONTHLY_SPEC, BREAKDOWN_SPEC, BREAKDOWN_YEARLY_SPEC,
  EVENT_MONTHLY_SPEC, EVENT_SPEC, EVENT_YEARLY_SPEC,
  QUESTION_SPEC, THRESHOLD_SPEC)


# 事故原型的复刻：两个名字只差前缀，4 级一列一个 1 一个 0
_DC_LEVEL = {
  'dcs': ['A3分部', '惠州A3分部'],
  'levels': ['1级', '2级', '3级', '4级'],
  'matrix': [[1, 5, 10, 1], [0, 4, 10, 0]],
}

_EQUIPMENT = {
  'rows': [{'name': '冷水机组', 'count': 3, 'pct': 37.5, 'prev': 2, 'prev_pct': 28.6,
            'delta_count': 1, 'delta_pp': 8.9},
           {'name': 'UPS蓄电池', 'count': 2, 'pct': 25.0, 'prev': None, 'prev_pct': None,
            'delta_count': None, 'delta_pp': None}],
  'classes': 4,
}


def _facts(stats: dict, role: str, spec=BREAKDOWN_SPEC) -> list[str]:
  return [f['事实'] for f in build_facts(stats, spec, role)]


def test_heatmap_covers_nonzero_cells_only():
  """热力图：**只逐格列非零格**（坐标写全），零格靠「其余 N 个组合为 0 单」兜底。"""
  got = _facts({'dc_level': _DC_LEVEL}, 'duration', EVENT_SPEC)
  for cell in ('A3分部 1级 1 单', 'A3分部 4级 1 单',
               '惠州A3分部 2级 4 单', '惠州A3分部 3级 10 单'):
    assert cell in got, (cell, got)
  # 0 格不得以任何形式出现（它就是被读错的那一格）
  assert not any('惠州A3分部 4级' in t for t in got), got
  assert not any('惠州A3分部 1级' in t for t in got), got
  # 2 行 × 4 列 = 8 格，非零 6 格 → 其余 2 格为 0
  assert '其余 2 个机房×级别组合为 0 单' in got, got
  assert '机房×级别分布（2 行 × 4 列）' in got, got


def test_similar_names_never_mix():
  """**回归闸**（2026-10-15 事故）：只差前缀的两个机房名，事实各带全坐标、不会互相串。"""
  got = _facts({'dc_level': _DC_LEVEL}, 'duration', EVENT_SPEC)
  # 两条 3级 事实必须各自带完整机房名，不能只有"3级 10 单"
  assert 'A3分部 3级 10 单' in got, got
  assert '惠州A3分部 3级 10 单' in got, got
  assert sum(1 for t in got if t.endswith('3级 10 单')) == 2, got
  # 4 级只有 A3分部 有，且事实里的数字来自**它自己那一行**
  four = [t for t in got if '4级' in t]
  assert four == ['A3分部 4级 1 单'], four


def test_equipment_facts():
  """设备类型：Top10 本期/上期同句（变化量平台算好）+ 总数句。"""
  got = _facts({'equipment': _EQUIPMENT}, 'equipment_specialty')
  assert '设备类型故障 Top10（按本期单量降序）' in got, got
  assert '冷水机组：本期 3 单（占 37.5%），上期 2 单，较上期增加 1 单' in got, got
  assert 'UPS蓄电池：本期 2 单（占 25.0%）' in got, got
  assert '共 4 类设备，上图仅列出故障最多的 2 类' in got, got
  assert _facts({'equipment': {}}, 'equipment_specialty') == []


def test_facts_limited_to_declared_charts():
  """事实**只服务报告真会画出来的图**：故障报告已无热力图/园区×专业图，其时长章不得再给机房×级别事实。"""
  got = _facts({'dc_level': _DC_LEVEL}, 'duration')       # 默认 BREAKDOWN_SPEC
  assert not any('机房×级别' in t for t in got), got
  assert not any(c.key in ('dc_level', 'park_specialty') for c in BREAKDOWN_SPEC.charts)


def test_hist_lists_every_bin():
  """直方图：档位**全列**（含 0 单档）——档位与计数绑在一句里。"""
  stats = {'accept': {'hist': {'labels': ['<15分', '15-30分', '30-60分'],
                               'counts': [3, 0, 2]}}}
  got = _facts(stats, 'duration')
  assert '<15分 3 单' in got and '15-30分 0 单' in got and '30-60分 2 单' in got, got
  assert got[0] == '故障处理时长区间分布（共 3 档）', got


def test_trend_binds_date_and_value():
  """日趋势：日期与数值绑在一句里，且增减量由平台算好（模型不用做减法）。"""
  stats = {'trend': {'labels': ['10-05', '10-06'], 'cur': [2, 3], 'prev': [1, 5],
                     'prev_days': ['2026-10-05', '2026-10-06'],
                     'peak_day': '2026-10-06', 'peak_n': 3,
                     'low_day': '2026-10-05', 'low_n': 2}}
  got = _facts(stats, 'trend', EVENT_SPEC)
  assert '本期共 5 起，上一期 6 起（减少 1 起）' in got, got
  assert '10-05：本期 2 起，上一期同日 1 起（增加 1 起）' in got, got
  assert '10-06：本期 3 起，上一期同日 5 起（减少 2 起）' in got, got
  assert '本期单量由高到低：10-06 3 起 > 10-05 2 起' in got, got
  assert '峰值日 10-06（3 起）；低谷日 10-05（2 起）' in got, got


def test_trend_facts_zero_days_and_ties():
  """零单日必须兜底列出；峰/谷并列时全部列出（只报一天会误导）。"""
  stats = {'trend': {'labels': ['10-05', '10-06', '10-07'], 'cur': [4, 0, 4],
                     'prev': [], 'prev_days': [],
                     'peak_day': '2026-10-05', 'peak_n': 4,
                     'low_day': '2026-10-06', 'low_n': 0}}
  got = _facts(stats, 'trend', EVENT_SPEC)
  assert '10-06：本期 0 起（上一期无对位日期）' in got, got
  assert '无单日期：10-06（共 1 天，均为 0 起）' in got, got
  assert '峰值日 10-05、10-07（各 4 起）；低谷日 10-06（0 起）' in got, got


def test_trend_facts_uniform_series():
  """全平趋势（周报常见：多数日期 0 单或每天都 2 单）→ 只给平铺事实，不写峰谷句。

  全 0 时「峰值日=低谷日=所有日期」会自相矛盾，模型据此写出的峰谷判断全是编的。
  """
  for vals in ([0, 0, 0], [2, 2, 2]):
    stats = {'trend': {'labels': ['10-05', '10-06', '10-07'], 'cur': vals,
                       'prev': [], 'prev_days': []}}
    got = _facts(stats, 'trend', EVENT_SPEC)
    assert f'每日均为 {vals[0]} 起（共 3 天）' in got, got
    assert not any('峰值日' in t or '低谷日' in t for t in got), got
    assert not any('由高到低' in t for t in got), got


def test_is_weekly_reads_window():
  """周期判定只看 stats['window']['period']；缺 window 按月报处理（老 stats 兼容）。"""
  from service.scheduled_task.report.facts import is_weekly
  assert is_weekly({'window': {'period': 'weekly'}})
  assert not is_weekly({'window': {'period': 'monthly'}})
  assert not is_weekly({}) and not is_weekly(None)


def test_trend_facts_missing_prev_position_not_zero():
  """月报 31 天 vs 上期 30 天：末位是「无对位日期」，不能写成「上一期 0 起」。"""
  stats = {'trend': {'labels': ['10-30', '10-31'], 'cur': [1, 2],
                     'prev': [3, 0], 'prev_days': ['2026-09-30', ''],
                     'peak_day': '2026-10-31', 'peak_n': 2,
                     'low_day': '2026-10-30', 'low_n': 1}}
  got = _facts(stats, 'trend', EVENT_SPEC)
  assert '10-30：本期 1 起，上一期同日 3 起（减少 2 起）' in got, got
  assert '10-31：本期 2 起（上一期无对位日期）' in got, got
  assert '本期共 3 起，上一期 3 起（持平）' in got, got


def test_park_specialty_matrix_becomes_cells():
  """园区×专业（两串平行名字）→ 逐格事实；空矩阵不崩。"""
  ps = {'parks': ['A园区'], 'specialties': ['制冷', '智能化'],
        'matrix': [[3, 0]]}
  got = _facts({'park_specialty': ps}, 'park', EVENT_SPEC)
  assert 'A园区 制冷 3 单' in got, got
  assert not any('A园区 智能化' in t for t in got), got
  assert '其余 1 个园区×专业组合为 0 单' in got, got
  # 缺列/空块 → 空事实，不抛
  assert _facts({'park_specialty': {'parks': [], 'specialties': [], 'matrix': []}},
                'park', EVENT_SPEC) == []


def test_park_level_matrix_becomes_cells():
  """园区×级别（横向堆叠条的数据源）→ 逐格事实（对齐型结构必须事实化）；空矩阵不崩。"""
  pl = {'parks': ['A园区', 'B园区'], 'levels': ['2级', '3级', '4级'],
        'matrix': [[1, 3, 0], [0, 1, 3]]}
  got = _facts({'park_level': pl}, 'park')                # 默认 BREAKDOWN_SPEC
  for cell in ('A园区 2级 1 单', 'A园区 3级 3 单', 'B园区 3级 1 单', 'B园区 4级 3 单'):
    assert cell in got, (cell, got)
  assert not any('A园区 4级' in t for t in got), got       # 0 格不得出现
  assert '其余 2 个园区×级别组合为 0 单' in got, got
  assert _facts({'park_level': {'parks': [], 'levels': [], 'matrix': []}}, 'park') == []


def test_park_level_facts_scoped_to_park_role():
  """对齐型事实**按章节角色收限**：变更报告的「园区×等级」图在 park 章，
  不得漏进 specialty 章（否则模型在专业章写出离题的园区×等级结论）。"""
  from service.scheduled_task.report.spec import CHANGE_SPEC

  pl = {'parks': ['A园区'], 'levels': ['低风险', '中风险', '高风险'],
        'matrix': [[1, 0, 3]]}
  assert 'A园区 高风险 3 单' in _facts({'park_level': pl}, 'park', CHANGE_SPEC)
  assert _facts({'park_level': pl}, 'specialty', CHANGE_SPEC) == []
  # 事件报告 2026-10-29 起专业并入园区章：事实归 park 角色（图仍在第 5 章），
  # 事件已无 specialty 角色 → 该角色取不到事实
  ps = {'parks': ['A园区'], 'specialties': ['制冷'], 'matrix': [[2]]}
  assert _facts({'park_specialty': ps}, 'park', EVENT_SPEC) == [
    '园区×专业分布（1 行 × 1 列）', 'A园区 制冷 2 单']
  assert _facts({'park_specialty': ps}, 'specialty', EVENT_SPEC) == []
  # 变更报告的专业章仍靠同样的图拿事实（`_r_specialty` 保留路径）
  assert _facts({'park_specialty': ps}, 'specialty', CHANGE_SPEC) == [
    '园区×专业分布（1 行 × 1 列）', 'A园区 制冷 2 单']


def test_named_roles_have_no_facts():
  """具名型结构（级别/专业/重复…）读不出错，**不进事实层**（维度不收限）。"""
  stats = {'level': [{'label': '3级', 'count': 4, 'pct': 50.0}],
           'quality': {'reject_n': 1, 'reject_rate': 12.5},
           'repeat': [{'name': 'X', 'count': 2}]}
  for role in ('level', 'quality', 'repeat', 'root_cause'):
    assert build_facts(stats, EVENT_SPEC, role) == [], role


def test_deterministic():
  """同一份输入 → 事实列表逐字节一致。"""
  stats = {'dc_level': _DC_LEVEL, 'equipment': _EQUIPMENT}
  a = build_facts(stats, BREAKDOWN_SPEC, 'duration')
  b = build_facts(stats, BREAKDOWN_SPEC, 'duration')
  assert json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)


def test_question_level_stage_facts_scoped():
  """问题单：级别×阶段矩阵 → 逐格事实，且只进 level_stage 章。"""
  ls = {'levels': ['3级', '4级'], 'stages': ['处理期', '关闭期'],
        'matrix': [[1, 2], [0, 3]]}
  got = _facts({'level_stage': ls}, 'level_stage', QUESTION_SPEC)
  assert '3级 处理期 1 单' in got and '3级 关闭期 2 单' in got, got
  assert '4级 关闭期 3 单' in got and not any('4级 处理期' in t for t in got), got
  assert '其余 1 个级别×阶段组合为 0 单' in got, got
  assert _facts({'level_stage': ls}, 'aging', QUESTION_SPEC) == []


def test_question_aging_facts_bands_and_matrix():
  """问题单：滞留分档逐档一句 + 园区×滞留档矩阵逐格（都在 aging 章）。"""
  stats = {'aging': {'bins': ['≤7天', '8-14天'], 'counts': [4, 1]},
           'dc_aging': {'dcs': ['A分部', 'B分部'], 'bins': ['≤7天', '8-14天'],
                        'matrix': [[3, 0], [1, 1]]}}
  got = _facts(stats, 'aging', QUESTION_SPEC)
  assert '未关闭问题滞留时长分布（共 2 档）' in got, got
  assert '≤7天 4 单' in got and '8-14天 1 单' in got, got
  assert 'A分部 ≤7天 3 单' in got and 'B分部 8-14天 1 单' in got, got
  assert not any('A分部 8-14天' in t for t in got), got
  assert '其余 1 个空间×滞留档组合为 0 单' in got, got


def test_question_entry_lag_facts():
  """问题单：录入滞后分档全列（含 0 单档）。"""
  stats = {'entry_lag': {'bins': ['≤1时', '1-24时'], 'counts': [0, 3]}}
  got = _facts(stats, 'entry_lag', QUESTION_SPEC)
  assert got[0] == '录入滞后分布（共 2 档）', got
  assert '≤1时 0 单' in got and '1-24时 3 单' in got, got


def test_event_entry_lag_facts_in_duration_role():
  """事件单：建单延迟事实进 duration 章（分档 + 分位 + 超 1 天按部门）；其余类型不出。"""
  stats = {'entry_lag': {
    'bins': ['≤1时', '1-24时', '1-3天'], 'counts': [1, 2, 3],
    'valid': 6, 'invalid_n': 1, 'missing_n': 0,
    'readable': {'p50': '2 小时', 'p90': '30 小时', 'mean': '10 小时',
                 'max': '4.2 天'},
    'over_1d_n': 3, 'over_1d_rate': 50,
    'over_1d_by_dc': [{'dc': 'A分部', 'n': 2, 'rate': 33.3},
                      {'dc': '未标注', 'n': 1, 'rate': 16.7}],
  }}
  got = _facts(stats, 'duration', EVENT_SPEC)
  assert '建单延迟分布（共 3 档）' in got, got
  assert '≤1时 1 单' in got and '1-3天 3 单' in got, got
  assert any('建单延迟 P50 2 小时、P90 30 小时' in g for g in got), got
  assert ('建单延迟超过 1 天的工单 3 单（占可统计单 50%），'
          '按部门：A分部 2 单、未标注 1 单') in got, got
  # 问题/故障单的 duration 章不出这一块
  for sp in (QUESTION_SPEC, BREAKDOWN_SPEC):
    assert all('建单延迟' not in g for g in _facts(stats, 'duration', sp)), sp
  # 无 bins 时不出行（键缺失不猜）
  assert all('建单延迟' not in g for g in _facts(
    {'entry_lag': {'p90': 1}}, 'duration', EVENT_SPEC))


def test_threshold_lead_and_execution_facts():
  """阈值单：计划提前期直方与开始偏差分档 → 逐档一句，互不串章。"""
  stats = {'lead': {'hist': {'labels': ['≤1天', '1-3天'], 'counts': [2, 1]}},
           'execution': {'start_delay': {'hist': [
             {'档位': '按时', '单数': 3}, {'档位': '延迟<1时', '单数': 1}]}}}
  lead = _facts(stats, 'lead_time', THRESHOLD_SPEC)
  assert lead[0] == '计划提前期分布（共 2 档）', lead
  assert '≤1天 2 单' in lead and '1-3天 1 单' in lead, lead
  ex = _facts(stats, 'execution', THRESHOLD_SPEC)
  assert ex[0] == '实际开始相对计划开始的偏差分布（共 2 档）', ex
  assert '按时 3 单' in ex and '延迟<1时 1 单' in ex, ex
  assert _facts({'lead': stats['lead']}, 'execution', THRESHOLD_SPEC) == []


def test_validate_section_keeps_uncited():
  """依据缺失 / 假编号 / 裸字符串 **只记日志、不丢句**（2026-10-30 降级）。

  唯一保留逐章日志的一天（2026-10-19）里，13 条丢弃中 12 条来自依据校验，删掉的是
  带本章真实数字的分析句；而它抓不到数值关系错误（2026-10-15 事故的依据编号是存在的）。
  """
  data = {
    '要点': [{'文本': 'A园区 4 单最多', '依据': ['F1']},
             {'文本': '这条没写依据'},
             {'文本': '这条引用不存在的编号', '依据': ['F9']},
             {'文本': '这条引用本章数据的键名', '依据': ['级别分布']}],
    '图说明': {'level': [{'文本': '3级最多', '依据': ['F2']}, '裸字符串']},
  }
  sec, dropped = _validate_section(data, ['level'], {'F1', 'F2', '级别分布'})
  assert sec == {'要点': ['A园区 4 单最多', '这条没写依据',
                         '这条引用不存在的编号', '这条引用本章数据的键名'],
                 '图说明': {'level': ['3级最多', '裸字符串']}}, sec
  assert dropped == 0, dropped


def test_validate_section_ignores_unknown_chart_keys():
  """未知图键一律丢弃（模型编键名）。"""
  data = {'图说明': {'编造图': [{'文本': 'x', '依据': ['F1']}]}}
  sec, _ = _validate_section(data, ['level'], {'F1'})
  assert sec == {'要点': [], '图说明': {}}, sec


def test_validate_section_drops_trend_contradiction():
  """趋势章：有依据但与数值关系相反（5 起写成"高于"6 起）的句子照样丢弃。"""
  from service.scheduled_task.report.trend_guard import build_index

  idx = build_index({'labels': ['10-05', '10-11'], 'cur': [6, 5],
                     'prev': [], 'prev_days': []})
  data = {'要点': [{'文本': '10月11日高于10月5日', '依据': ['F1']},
                   {'文本': '10月11日低于10月5日', '依据': ['F2']}],
          '图说明': {}}
  sec, dropped = _validate_section(data, [], {'F1', 'F2'}, trend_index=idx)
  assert sec['要点'] == ['10月11日低于10月5日'], sec
  assert dropped == 1, dropped


def test_validate_section_free_text_when_no_facts():
  """无「数据事实」的章（质量/重复…）：自由文本**不被丢弃**（实测旧行为会把整章清空）。"""
  data = {'要点': ['全国关闭率 87.5%，需下钻部门核实', {'文本': '驳回率为 0', '依据': []}],
          '图说明': {'level': ['裸字符串说明']}}
  sec, dropped = _validate_section(data, ['level'], set(), require_evidence=False)
  assert sec['要点'] == ['全国关闭率 87.5%，需下钻部门核实', '驳回率为 0'], sec
  assert sec['图说明'] == {'level': ['裸字符串说明']}, sec
  assert dropped == 0, dropped


class _Ax:
  """只记录刻度调用的假坐标轴（`_date_axis` 只碰 `set_xticks/set_xticklabels`）。"""

  def __init__(self):
    self.ticks: list = []
    self.labels: list = []
    self.kw: dict = {}

  def set_xticks(self, idx):
    self.ticks = list(idx)

  def set_xticklabels(self, labels, **kw):
    self.labels = list(labels)
    self.kw = kw


def test_date_axis_thins_month_and_keeps_week_intact():
  """月报 31 个标签抽稀到 ≤9 且首尾必在；周报 7 个标签**原样不动**（零旋转）。"""
  month = [f'10-{d:02d}' for d in range(1, 32)]
  ax = _Ax()
  _date_axis(ax, month)
  assert len(ax.ticks) <= 9, ax.ticks
  assert ax.ticks[0] == 0 and ax.ticks[-1] == 30, ax.ticks
  assert ax.labels[0] == '10-01' and ax.labels[-1] == '10-31', ax.labels
  assert ax.kw.get('rotation') == 45, ax.kw

  week = ['10-01', '10-02', '10-03', '10-04', '10-05', '10-06', '10-07']
  ax = _Ax()
  _date_axis(ax, week)
  assert ax.ticks == list(range(7)), ax.ticks
  assert ax.labels == week, ax.labels
  assert 'rotation' not in ax.kw, ax.kw


def test_month_rhythm_buckets_sum_to_total():
  """周桶与工作日/周末拆分都必须回到总数（2026-10 首周四天、末周六天）。"""
  axis = [f'2026-10-{d:02d}' for d in range(1, 32)]
  trend = {'cur': [1] * 31, 'labels': [d[5:] for d in axis]}
  window = {'cur': ['2026-10-01 00:00:00', '2026-10-31 23:59:59']}
  r = _month_rhythm(trend, window, '起')
  assert r['total'] == 31, r['total']
  assert sum(w['count'] for w in r['weeks']) == 31
  assert sum(w['days'] for w in r['weeks']) == 31
  assert r['weeks'][0]['days'] == 4 and r['weeks'][0]['label'] == '第1周', r['weeks'][0]
  assert r['weeks'][-1]['days'] == 6 and r['weeks'][-1]['label'] == '第5周', r['weeks'][-1]
  work, rest = r['split']
  assert work['days'] + rest['days'] == 31
  assert work['count'] + rest['count'] == 31
  assert work['avg'] == 1.0 and rest['avg'] == 1.0
  assert r['weeks'][1]['avg'] == 1.0
  assert [d['label'] for d in r['dow']][0] == '周一'
  assert sum(d['count'] for d in r['dow']) == 31
  assert not _month_rhythm({'cur': []}, window), '无日趋势数据应返回空'


def test_mom_top_sorts_skips_and_truncates():
  """按 |增减| 降序；`prev is None` 与双零行跳过；top 截断；占比变化按行带。"""
  stats = {
    'park': {'rows': [
      {'label': '廊坊', 'count': 12, 'prev': 5, 'delta_count': 7, 'delta_pp': 3.1},
      {'label': '平湖', 'count': 4, 'prev': 4, 'delta_count': 0, 'delta_pp': 0.0},
      {'label': '惠州', 'count': 3, 'prev': None}]},
    'level': [
      {'label': '1级', 'count': 1, 'prev': 9, 'delta_count': -8},
      {'label': '2级', 'count': 0, 'prev': 0, 'delta_count': 0}],
  }
  got = _mom_top(stats, [('园区', 'park'), ('级别', 'level')])
  assert [r['项目'] for r in got] == ['1级', '廊坊', '平湖'], got
  assert got[0]['增减'] == -8
  assert got[1]['占比变化'] == 3.1
  assert '占比变化' not in got[0], got[0]
  assert _mom_top(stats, [('园区', 'park')], top=1)[0]['项目'] == '廊坊'


_RHYTHM = {
  'weeks': [
    {'label': '第1周', 'start': '2026-10-01', 'end': '2026-10-04', 'days': 4,
     'count': 10, 'avg': 2.5, 'work_avg': 2, 'rest_avg': 3.3},
    {'label': '第2周', 'start': '2026-10-05', 'end': '2026-10-11', 'days': 7,
     'count': 21, 'avg': 3, 'work_avg': 3.1, 'rest_avg': 2.5}],
  'split': [{'label': '工作日', 'days': 21, 'count': 60, 'avg': 2.9},
            {'label': '周末', 'days': 10, 'count': 30, 'avg': 3}],
  'dow': [{'label': f'{d}', 'count': n} for d, n in
          zip(('周一', '周二', '周三', '周四', '周五', '周六', '周日'),
              (8, 7, 9, 12, 11, 3, 4))],
  'total': 90, 'unit': '起',
}

_MOM_TOP = [
  {'维度': '园区', '项目': '廊坊', '本期': 12, '上一期': 5, '增减': 7,
   '占比变化': 3.1},
  {'维度': '级别', '项目': '1级', '本期': 4, '上一期': 4, '增减': 0},
]


def test_trend_facts_append_rhythm_and_mom_top_with_continuous_numbers():
  """月报：趋势事实之后接节奏/环比事实，**编号章内连续**（F1…Fn），文案含日均与增减量。"""
  stats = {
    'window': {'cur': ['2026-10-01 00:00:00', '2026-10-31 23:59:59'],
               'period': 'monthly'},
    'trend': {'labels': ['10-01', '10-02'], 'cur': [2, 3], 'prev': [1, 1],
              'prev_days': ['10-01', '10-02']},
    'rhythm': _RHYTHM,
    'mom_top': _MOM_TOP,
  }
  facts = build_facts(stats, EVENT_SPEC, 'trend')
  assert [f['编号'] for f in facts] == [f'F{i}' for i in range(1, len(facts) + 1)]
  text = '\n'.join(f['事实'] for f in facts)
  assert '月内节奏' in text and '日均 2.5 起' in text, text
  assert '工作日日均 2、周末日均 3.3' in text, text
  assert '按星期单量由高到低' in text, text
  assert '环比变化 TOP' in text and '+7 起' in text, text
  assert '占比变化 +3.1 个百分点' in text, text
  assert '持平' in text, text


def test_trend_facts_weekly_unchanged_without_month_keys():
  """周报 stats 没有 rhythm/mom_top 键：事实只到日趋势为止（输出逐字不变）。"""
  stats = {'window': {'cur': ['2026-10-05', '2026-10-11'], 'period': 'weekly'},
           'trend': {'labels': ['10-05', '10-06'], 'cur': [2, 3],
                     'prev': [1, 1], 'prev_days': ['10-05', '10-06']}}
  text = '\n'.join(f['事实'] for f in build_facts(stats, EVENT_SPEC, 'trend'))
  assert '月内节奏' not in text and '环比变化 TOP' not in text, text


def test_dept_facts_capped_like_table():
  """部门事实**只列前 12 个**（与第 5 章表格同一切片），首句说明总数。

  2026-10-29 事故：第 5 章表格只印 12 行，解读却点名了第 13/16 名的部门 —— 读者在表里找不到。
  """
  rows = [{'name': f'D{i}部', 'count': 20 - i, 'prev': 1, 'delta': 19 - i,
           'pct': 5.0, 'approve_p50': 60, 'exec_p50': 120} for i in range(16)]
  got = _dept_facts({'classes': 16, 'rows': rows})
  assert len(got) == 1 + DEPT_TABLE_LIMIT, got
  assert got[0] == '部门维度共 16 个部门，按本期单量降序列出前 12 个', got[0]
  assert 'D12部' not in '\n'.join(got), got
  # 不超过上限时保持原句（周报以外的单园区场景逐字不变）
  small = _dept_facts({'classes': 3, 'rows': rows[:3]})
  assert small[0] == '部门维度共 3 个部门（按本期单量降序）', small[0]


def _assert_numbered(facts: list[dict]) -> str:
  assert [f['编号'] for f in facts] == [f'F{i}' for i in range(1, len(facts) + 1)], facts
  return '\n'.join(f['事实'] for f in facts)


def test_mom_decomp_facts_attribution_and_zero_delta():
  """月报「环比变化归因」：总量变化句 + 维度逐项增减/贡献占比（primary 维度排最前）。"""
  stats = {
    'window': {'period': 'monthly'},
    'mom_decomp': {
      'cur_total': 12, 'prev_total': 10, 'delta': 2, 'primary': '园区',
      'dims': {
        '级别': [{'项目': '2级', '本期': 6, '上一期': 5, '增减': 1, '贡献占比': 50.0}],
        '园区': [
          {'项目': '廊坊', '本期': 8, '上一期': 4, '增减': 4, '贡献占比': 200.0},
          {'项目': '平湖', '本期': 4, '上一期': 6, '增减': -2, '贡献占比': -100.0},
        ],
      },
    },
  }
  facts = build_facts(stats, EVENT_MONTHLY_SPEC, 'mom_decomp')
  text = _assert_numbered(facts)
  assert '本月共 12 起，上月 10 起（增加 2 起）' in text, text
  assert '贡献占比＝该项增减 ÷ 总变化量绝对值' in text, text
  assert '正号为增量贡献、负号为减量贡献' in text, text
  # primary 维度（园区）必须排在最前，即使它在 dims 字典里不是第一项
  assert text.index('园区对总量变化的归因') < text.index('级别对总量变化的归因'), text
  assert '园区「廊坊」：本期 8 起，上一期 4 起（增加 4 起，贡献占比 +200%）' in text, text
  assert '园区「平湖」：本期 4 起，上一期 6 起（减少 2 起，贡献占比 -100%）' in text, text
  assert '级别「2级」：本期 6 起，上一期 5 起（增加 1 起，贡献占比 +50%）' in text, text

  # 总变化量为 0：不计算贡献占比（不写 0%，避免被读成“贡献为零”）
  zero = {
    'window': {'period': 'monthly'},
    'mom_decomp': {
      'cur_total': 10, 'prev_total': 10, 'delta': 0, 'primary': '级别',
      'dims': {'级别': [{'项目': '1级', '本期': 4, '上一期': 4, '增减': 0,
                         '贡献占比': None}]},
    },
  }
  ztext = _assert_numbered(build_facts(zero, EVENT_MONTHLY_SPEC, 'mom_decomp'))
  assert '上月 10 起（持平）' in ztext, ztext
  assert '总变化量为 0 不计算贡献占比' in ztext, ztext
  assert '贡献占比 +0%' not in ztext and '贡献占比 -0%' not in ztext, ztext
  # 键缺失 → 不出事实
  assert build_facts({'window': {'period': 'monthly'}}, EVENT_MONTHLY_SPEC,
                     'mom_decomp') == []


def test_mix_shift_facts_monthly_vs_yearly_wording_and_no_prev():
  """结构占比迁移：月报写「本期/上一期」、年度写「本年/去年」；无上期数据写明而非差 0。"""
  ms = {
    'dims': {'级别': [
      {'项目': '1级', '本期': 2, '上期': 1, '本期占比': 20, '上期占比': 25,
       '占比变化': -5.0, '增减': 1},
      {'项目': '2级', '本期': 8, '上期': 3, '本期占比': 80, '上期占比': 75,
       '占比变化': 5.0, '增减': 5},
    ]},
    'movers': [
      {'维度': '专业', '项目': '制冷', '占比变化': -20.0},
      {'维度': '级别', '项目': '2级', '占比变化': 5.0},
    ],
  }
  mtext = _assert_numbered(build_facts(
    {'window': {'period': 'monthly'}, 'mix_shift': ms},
    EVENT_MONTHLY_SPEC, 'mix_shift'))
  assert '级别结构占比迁移（按本期单量降序）' in mtext, mtext
  assert ('级别「1级」：本期 2 起（占 20%），上一期 1 起（占 25%），'
          '单量增加 1 起，占比变化 -5 个百分点') in mtext, mtext
  assert ('级别「2级」：本期 8 起（占 80%），上一期 3 起（占 75%），'
          '单量增加 5 起，占比变化 +5 个百分点') in mtext, mtext
  assert ('占比变化最大的项：专业「制冷」-20 个百分点、级别「2级」+5 个百分点') in mtext, mtext

  # 年度：措辞换成 本年/去年；无去年数据 → 「无去年数据」（差值不给 0）
  yearly_ms = {
    'dims': {'级别': [
      {'项目': '3级', '本期': 1, '上期': None, '本期占比': 100, '上期占比': None,
       '占比变化': None, '增减': None},
    ]},
    'movers': [],
  }
  ytext = _assert_numbered(build_facts(
    {'window': {'period': 'yearly'}, 'mix_shift': yearly_ms},
    EVENT_YEARLY_SPEC, 'mix_shift'))
  assert '级别结构占比迁移（按本年单量降序）' in ytext, ytext
  assert '级别「3级」：本年 1 起（占 100%），无去年数据' in ytext, ytext
  assert '占比变化最大的项' not in ytext, ytext
  assert '上一期' not in ytext and '本期' not in ytext, ytext

  # 月报无上一期 → 写「无上一期数据」
  none_ms = {'dims': {'级别': [
    {'项目': '3级', '本期': 1, '上期': None, '本期占比': 100, '上期占比': None,
     '占比变化': None, '增减': None}]}, 'movers': []}
  ntext = _assert_numbered(build_facts(
    {'window': {'period': 'monthly'}, 'mix_shift': none_ms},
    EVENT_MONTHLY_SPEC, 'mix_shift'))
  assert '级别「3级」：本期 1 起（占 100%），无上一期数据' in ntext, ntext


def test_week_trend_facts_series_and_rates():
  """月内周次：逐周天数/单量/日均 + 各周关键率值（缺值写「—」）。"""
  stats = {
    'window': {'period': 'monthly'},
    'week_metrics': {
      'series': {
        'labels': ['第1周', '第2周'],
        'ranges': ['10-01~10-07', '10-08~10-14'],
        'days': [7, 7],
        'counts': [5, 3],
        'avg': [0.7, 0.4],
        'total': 8, 'total_days': 14,
      },
      'rates': {'验收超时率': [20.0, None], '驳回率': [0.0, 0.0]},
    },
  }
  text = _assert_numbered(build_facts(stats, EVENT_MONTHLY_SPEC, 'week_trend'))
  assert '月内按自然周分桶（从当月 1 日起每 7 天一段）' in text, text
  assert '比较各周只看日均、不比单量' in text, text
  assert '第1周（10-01~10-07，7 天）：5 起，日均 0.7 起' in text, text
  assert '第2周（10-08~10-14，7 天）：3 起，日均 0.4 起' in text, text
  assert '各周关键率值（按当周工单重新计算，各周不可相加）' in text, text
  assert '第1周：验收超时率 20%、驳回率 0%' in text, text
  assert '第2周：验收超时率 —、驳回率 0%' in text, text
  # 没有率值（全 None）→ 不出率值段
  no_rate = {'window': {'period': 'monthly'},
             'week_metrics': {**stats['week_metrics'],
                              'rates': {'验收超时率': [None, None]}}}
  ntext = _assert_numbered(build_facts(no_rate, EVENT_MONTHLY_SPEC, 'week_trend'))
  assert '各周关键率值' not in ntext, ntext


def test_month_trend_facts_yoy_rates_and_quarters():
  """年度规模与节奏：同比 + 12 月单量 + 峰谷/零单月 + 各月率值（重复率附口径）+ 季度汇总。"""
  ms = {
    'labels': ['1月', '2月', '3月', '4月'],
    'cur': [10, 0, 20, 5],
    'prev': [8, 4, 10, 5],
    'cur_total': 35, 'prev_total': 27,
    'peaks': [{'label': '3月', 'count': 20}],
    'troughs': [{'label': '2月', 'count': 0}],
    'zero_months': ['2月'],
    'rates': {'验收超时率': [10.0, None, 30.0, None],
              '重复率': [20.0, None, 50.0, None]},
  }
  qs = {'labels': ['Q1', 'Q2', 'Q3', 'Q4'],
        'cur': [30, 5, 0, 0], 'prev': [22, 5, 0, 0],
        'cur_total': 35, 'prev_total': 27}
  stats = {'window': {'period': 'yearly'},
           'month_series': ms, 'quarter_series': qs}
  text = _assert_numbered(build_facts(stats, EVENT_YEARLY_SPEC, 'month_trend'))
  assert '本年共 35 起，去年 27 起（同比增加 8 起）' in text, text
  assert '月度单量（12 个自然月）' in text, text
  assert '1月：本年 10 起，去年 8 起（增加 2 起）' in text, text
  assert '2月：本年 0 起，去年 4 起（减少 4 起）' in text, text
  assert '本年峰值月：3月（20 起）' in text, text
  assert '本年低谷月：2月（0 起）' in text, text
  assert '本年无单月份：2月（共 1 个月，均为 0 起）' in text, text
  assert '“重复率”分母＝当月单量，当月属于全年重复簇的单数 ÷ 当月单数' in text, text
  assert '1月：验收超时率 10%、重复率 20%' in text, text
  assert '2月：验收超时率 —、重复率 —' in text, text
  assert '季度汇总（Q1–Q4）' in text, text
  assert 'Q1：本年 30 起，去年 22 起（增加 8 起）' in text, text
  assert 'Q2：本年 5 起，去年 5 起（持平）' in text, text

  # 无去年数据：首句写明「去年无数据」，月/季只写本年、不写差值
  no_prev = {**ms, 'prev': [], 'prev_total': 0}
  nstats = {'window': {'period': 'yearly'}, 'month_series': no_prev,
            'quarter_series': {**qs, 'prev': [], 'prev_total': 0}}
  ntext = _assert_numbered(build_facts(nstats, EVENT_YEARLY_SPEC, 'month_trend'))
  assert '本年共 35 起（去年无数据）' in ntext, ntext
  assert '1月：本年 10 起' in ntext and '去年 8 起' not in ntext, ntext
  assert 'Q1：本年 30 起' in ntext, ntext


def test_year_repeat_facts_and_weekly_unchanged():
  """年度 repeat 章：长期反复（跨月 ≥3 且全年 ≥3 次）+ 重复集中度；周报无该键不产事实。"""
  yr = {
    'long_term': [
      {'name': 'X', 'count': 12, 'months': 5, 'parks': 2,
       'first': '2026-01-01', 'last': '2026-05-04'},
      {'name': 'Y', 'count': 4, 'months': 3, 'parks': 1,
       'first': '2026-02-02', 'last': '2026-04-01'},
    ],
    'long_term_n': 2, 'rate': 87.5, 'top10_share': 75.0, 'class_n': 2,
  }
  stats = {'window': {'period': 'yearly'}, 'year_repeat': yr,
           'repeat': [{'name': 'X', 'count': 12}, {'name': 'Y', 'count': 4}]}
  text = _assert_numbered(build_facts(stats, EVENT_YEARLY_SPEC, 'repeat'))
  assert '长期反复（跨月 ≥3 个月且全年 ≥3 次）共 2 类' in text, text
  assert ('X：全年 12 次，涉及 5 个月、2 个园区，首次 2026-01-01，'
          '末次 2026-05-04') in text, text
  assert '重复集中度：全年重复簇 2 类、涉及 16 单（占全年 87.5%）；' in text, text
  assert 'Top10 重复类目占全年单量 75%' in text, text
  assert '全年不同名称（聚类键）共 2 个' in text, text

  # 超过 10 类：只列前 10，并写明其余 N 类未列出
  many = [{'name': f'N{i}', 'count': 20 - i, 'months': 4, 'parks': 1,
           'first': '2026-01-01', 'last': '2026-06-01'} for i in range(12)]
  mstats = {'window': {'period': 'yearly'},
            'year_repeat': {'long_term': many, 'long_term_n': 12},
            'repeat': [{'name': r['name'], 'count': r['count']} for r in many]}
  mtext = _assert_numbered(build_facts(mstats, EVENT_YEARLY_SPEC, 'repeat'))
  assert '共 12 类' in mtext and '其余 2 类长期反复未列出（表仅展示前 10 类）' in mtext, mtext
  assert 'N10' not in mtext and 'N11' not in mtext, mtext
  assert 'Top10 重复类目' not in mtext, mtext   # top10_share 缺失 → 不出该句

  # 年度故障：长期反复只给类别计数（不列名称/时段、不出「表仅展示前 10 类」），
  # 逐类次数/时段/处置统一见「重复故障集中分析」；重复集中度照常出
  btext = _assert_numbered(build_facts(stats, BREAKDOWN_YEARLY_SPEC, 'repeat'))
  assert '长期反复（跨月 ≥3 个月且全年 ≥3 次）共 2 类' in btext, btext
  assert '见重复故障集中分析' in btext, btext
  assert 'X：全年 12 次' not in btext and 'Y：全年 4 次' not in btext, btext
  assert '表仅展示前 10 类' not in btext, btext
  assert '重复集中度：全年重复簇 2 类、涉及 16 单（占全年 87.5%）；' in btext, btext
  bmany = _assert_numbered(build_facts(mstats, BREAKDOWN_YEARLY_SPEC, 'repeat'))
  assert '共 12 类' in bmany and '其余 2 类长期反复未列出' not in bmany, bmany
  assert 'N0' not in bmany, bmany

  # 周报 stats 没有 year_repeat → repeat 角色零事实（输出逐字不变）
  weekly = {'window': {'period': 'weekly'},
            'repeat': [{'name': 'X', 'count': 3}]}
  assert build_facts(weekly, EVENT_SPEC, 'repeat') == []


def test_event_topic_facts_groups_types_and_details():
  """事件分类归类章：专业 / 事件类别 / 按类别对比原因与结果 / 三块建议事实（年度措辞转换）。"""
  groups = [
    {'name': '供配电', 'count': 60, 'share': 60.0, 'prev_count': 50,
     'delta_count': 10, 'delta_pp': 12.5,
     'levels': {'2级': 40, '3级': 20}, 'parks': [['A园区', 30]],
     'dcs': [['A1分部', 20]], 'top_types': [['蓄电池', 30]]},
    {'name': '制冷', 'count': 35, 'share': 35.0, 'prev_count': None,
     'delta_count': None, 'delta_pp': None,
     'levels': {'3级': 35}, 'parks': [], 'dcs': [], 'top_types': []},
  ]
  types = [
    {'name': '蓄电池', 'group': '供配电', 'count': 30, 'share': 30.0,
     'prev_count': 25, 'delta_count': 5, 'delta_pp': 3.5,
     'levels': {'2级': 20, '3级': 10}, 'top_names': [['蓄电池电压低', 12]]},
  ]
  stats = {'event_topics': {
    'total': 100, 'prev_total': 80, 'classified': 95, 'other_n': 4,
    'unclassified': 1, 'cov_pct': 95.0, 'groups': groups, 'types': types,
    'unclassified_top_names': [], 'other_top_names': [['无标题', 3]],
  }}
  details = {'event_topics': {
    'available': True, 'n_details': 90, 'failed_n': 2,
    'cause': {'items': [{'name': '环境因素', 'count': 40, 'share': 50.0}],
              '总数': 90, '未标注': 4, '可归类': 80, '未归类': 6,
              '未归类占比': 7.0, '未归类样例': [{'text': '不明原因', 'count': 2}]},
    'result': {'items': [{'name': '无需处置', 'count': 60, 'share': 75.0}],
               '总数': 90, '未标注': 2, '可归类': 78, '未归类': 10,
               '未归类占比': 11.4, '未归类样例': []},
    'rose': {
      'n': 90,
      'rows': ['冷通道温湿度传感器', '蓄电池'],
      'cause': {'cols': ['环境因素', '设备本体故障'],
                'matrix': [[45, 15], [0, 0]]},
      'result': {'cols': ['无需处置', '更换备件'],
                 'matrix': [[50, 10], [0, 0]]},
    },
    'scope_top': {'items': [{'name': 'A1机房', 'count': 20, 'share': 40.0}],
                  'n_with_scope': 50, 'n_tokens': 50},
    'desc': {'filled': 85, 'total': 90, 'fill_pct': 94.4, 'avg_len': 32.5},
    'topic_text': [{
      'name': '冷通道温湿度传感器', 'group': '温湿度', 'n': 30, 'total_count': 35,
      'causes': [{'name': '环境因素', 'count': 25, 'share': 83.3}],
      'results': [{'name': '无需处置', 'count': 20, 'share': 66.7}],
      'causes_rest': 2, 'results_rest': 1,
      'cause_unclassified': 3, 'cause_unclassified_pct': 10.0,
      'result_unclassified': 4, 'result_unclassified_pct': 13.3,
      'high_level': {'n': 2, 'pct': 6.7},
      'parks': [{'name': '廊坊园区', 'count': 18, 'share': 60.0}],
      'advice': ['主因「环境因素」占 83.3%，建议核查空调与温湿度阈值联动'],
      'case': {'编号': 'T-1', '事件名称': '冷通道温度过高', '级别': '2级',
               '园区': '廊坊园区', '原因摘要': '环境温度过高', '结果摘要': '已恢复'},
    }],
    'parks': [{
      'name': '廊坊园区', 'n': 50, 'share': 55.6,
      'type_mix': {'items': [{'name': '冷通道温湿度传感器', 'count': 25, 'share': 50.0}],
                   'rest_n': 25,
                   'all': [{'name': '冷通道温湿度传感器', 'count': 25, 'share': 50.0}]},
      'causes': [{'name': '环境因素', 'count': 30, 'share': 60.0}],
      'results': [{'name': '无需处置', 'count': 25, 'share': 50.0}],
      'high_level': {'n': 5, 'pct': 10.0},
      'cause_unclassified_pct': 8.0, 'result_unclassified_pct': 0.0,
      'top_diff': {'name': '冷通道温湿度传感器', 'pp': 12.5},
      'advice': ['主导类别「冷通道温湿度传感器」占 50%，建议空调专项排查'],
    }],
    'overall': {
      'analysis': ['主类别 Top3 占比 80%', '0–1 级 5 条（占 5.6%）'],
      'advice': ['整体重心：优先治理温湿度类事件'],
      'rule_advice': ['事件名称归「其他」4 条（占 4%），建议补充类别规则'],
      'cause_unclassified_samples': [{'text': '原因不明', 'count': 2}],
      'result_unclassified_samples': [{'text': '待观察', 'count': 1}],
    },
  }}
  text = _assert_numbered(build_facts(stats, EVENT_YEARLY_SPEC, 'event_topics', details))
  assert '事件分类归类（按专业 / 事件类别，全量 100 起）' in text, text
  assert '覆盖 95 起（占 95%）' in text, text
  assert '归「其他」4 起（无标题 3）' in text, text
  assert '事件名称为空（未标注）1 起' in text, text
  assert '事件等级表' not in text and '事件一级' not in text, text
  mtext = _assert_numbered(build_facts(
      stats, EVENT_MONTHLY_SPEC, 'event_topics', details))
  assert '增加 20 起（上一期 80 起）' in mtext and '本期' in mtext, mtext
  assert '本年' in text and '去年' in text and '上一期' not in text, text
  assert ('专业「供配电」：本年 60 起（占 60%），去年 50 起（增加 10 起），'
          '占比变化 +12.5 个百分点；主要级别 2级 40、3级 20；主要园区 A园区 30；'
          '主要部门 A1分部 20；Top 事件类别 蓄电池 30') in text, text
  assert '专业「制冷」：本年 35 起（占 35%），无去年数据；主要级别 3级 35' in text, text
  assert ('事件类别「蓄电池」（供配电）：本年 30 起（占 30%），去年 25 起（增加 5 起），'
          '占比变化 +3.5 个百分点；级别分布 2级 20、3级 10；高频事件名称 蓄电池电压低 12'
          ) in text, text
  assert '事件专业与事件类别构成（旭日图数据）：专业 供配电 60起（占 60%）' in text, text
  assert '事件类别共 1 类：蓄电池（供配电）30起（占 30%）' in text, text
  assert '事件类别 × 级别（Top10）：' in text, text
  assert '事件类别「蓄电池」（供配电）级别分布：2级 20、3级 10' in text, text
  assert '事件详情有效样本 90 条（另取数失败 2 条）' in text, text
  assert ('原因分类（全量事件详情 90 条，桶合计）：环境因素 45（占 75%）、'
          '设备本体故障 15（占 25%）') in text, text
  assert ('处理结果分类（全量事件详情 90 条，桶合计）：无需处置 50（占 83.3%）、'
          '更换备件 10（占 16.7%）') in text, text
  assert ('全部事件类别主因与主处理结果：'
          '冷通道温湿度传感器：主因 环境因素（45/60），主结果 无需处置（50/60）') in text, text
  assert '按事件类别对比原因与处理结果（Top10 事件类别，占比分母为该类别详情单数）' in text, text
  assert ('事件类别「冷通道温湿度传感器」（温湿度，详情 30 条 / 全量 35 起）；'
          '原因 Top5 环境因素 25（占 83.3%）；结果 Top5 无需处置 20（占 66.7%）；'
          '原因未归类/未标注 3 条（占 10%）；结果未归类/未标注 4 条（占 13.3%）；'
          '典型案例 T-1「冷通道温度过高」（2级，廊坊园区），'
          '原因摘要：环境温度过高，结果摘要：已恢复') in text, text
  assert ('事件类别针对性建议（平台按本章数据确定性规则触发）：\n'
          '事件类别「冷通道温湿度传感器」：主因「环境因素」占 83.3%') in text, text
  assert ('园区针对性分析（按详情行归属园区）：\n'
          '园区「廊坊园区」详情 50 条（占 55.6%）；主要类别 冷通道温湿度传感器 25（占 50%）；'
          '0–1 级 5 条（占 10%）；原因未归类 8%；结果未归类 0%；'
          '高于整体最多的类别 冷通道温湿度传感器（高 12.5 个百分点）；'
          '建议：主导类别「冷通道温湿度传感器」占 50%') in text, text
  assert '整体分析：主类别 Top3 占比 80%；0–1 级 5 条（占 5.6%）' in text, text
  assert '整体建议：整体重心：优先治理温湿度类事件' in text, text
  assert '填报改进建议：事件名称归「其他」4 条（占 4%），建议补充类别规则' in text, text
  assert '原因未归类高频样例：「原因不明」（2 次）' in text, text
  assert '处理结果未归类高频样例：「待观察」（1 次）' in text, text

  # 详情不可用：只出一句说明，仍保留主题归类事实
  un = _assert_numbered(build_facts(
      stats, EVENT_MONTHLY_SPEC, 'event_topics',
      {'event_topics': {'available': False, 'failed_n': 3}}))
  assert ('本期事件详情不可用，按事件类别的原因/结果对比与针对性分析不可用'
          '（取数失败 3 条）') in un, un
  assert '原因分析归类' not in un and '影响范围片段' not in un, un
  # 无主题统计 → 零事实
  assert build_facts({'window': {'period': 'yearly'}}, EVENT_YEARLY_SPEC,
                     'event_topics', details) == []


def test_breakdown_topic_facts_groups_types_and_details():
  """故障归因与处置汇总分析章：专业 / 设备类型 / 按类型对比原因与结果 / 建议（年度措辞转换）。"""
  groups = [
    {'name': '供配电', 'count': 60, 'share': 60.0, 'prev_count': 50,
     'delta_count': 10, 'delta_pp': 12.5,
     'levels': {'2级': 40, '3级': 20}, 'parks': [['A园区', 30]],
     'dcs': [['A1分部', 20]], 'top_types': [['冷水机组', 30]]},
    {'name': '制冷', 'count': 35, 'share': 35.0, 'prev_count': None,
     'delta_count': None, 'delta_pp': None,
     'levels': {'3级': 35}, 'parks': [], 'dcs': [], 'top_types': []},
  ]
  types = [
    {'name': '冷水机组', 'group': '制冷', 'count': 30, 'share': 30.0,
     'prev_count': 25, 'delta_count': 5, 'delta_pp': 3.5,
     'levels': {'2级': 20, '3级': 10}, 'top_names': [['M1-301', 12]]},
  ]
  stats = {'breakdown_topics': {
    'total': 100, 'prev_total': 80, 'classified': 95, 'other_n': 0,
    'unclassified': 1, 'cov_pct': 95.0, 'groups': groups, 'types': types,
    'unclassified_top_names': [['（空设备类型）', 1]], 'other_top_names': [],
  }}
  details = {'breakdown_topics': {
    'available': True, 'n_details': 90, 'failed_n': 2,
    'rose': {
      'n': 90,
      'rows': ['冷水机组'],
      'cause': {'cols': ['环境因素', '设备本体故障'],
                'matrix': [[45, 15]]},
      'result': {'cols': ['更换备件', '维修修复'],
                 'matrix': [[50, 10]]},
    },
    'topic_text': [{
      'name': '冷水机组', 'group': '制冷', 'n': 30, 'total_count': 35,
      'causes': [{'name': '环境因素', 'count': 25, 'share': 83.3}],
      'results': [{'name': '更换备件', 'count': 20, 'share': 66.7}],
      'causes_rest': 2, 'results_rest': 1,
      'cause_unclassified': 3, 'cause_unclassified_pct': 10.0,
      'result_unclassified': 4, 'result_unclassified_pct': 13.3,
      'high_level': {'n': 2, 'pct': 6.7},
      'parks': [{'name': '廊坊园区', 'count': 18, 'share': 60.0}],
      'advice': ['主因「环境因素」占 83.3%，建议核查制冷机组运行状态'],
      'case': {'编号': 'T-1', '故障名称': '冷水机组高温报警', '级别': '2级',
               '园区': '廊坊园区', '原因摘要': '冷却水温过高', '结果摘要': '已修复'},
    }],
    'parks': [{
      'name': '廊坊园区', 'n': 50, 'share': 55.6,
      'type_mix': {'items': [{'name': '冷水机组', 'count': 25, 'share': 50.0}],
                   'rest_n': 25,
                   'all': [{'name': '冷水机组', 'count': 25, 'share': 50.0}]},
      'causes': [{'name': '环境因素', 'count': 30, 'share': 60.0}],
      'results': [{'name': '更换备件', 'count': 25, 'share': 50.0}],
      'high_level': {'n': 5, 'pct': 10.0},
      'cause_unclassified_pct': 8.0, 'result_unclassified_pct': 0.0,
      'top_diff': {'name': '冷水机组', 'pp': 12.5},
      'advice': ['主导设备类型「冷水机组」占 50%，建议专项排查'],
    }],
    'overall': {
      'analysis': ['主设备类型 Top3 占比 80%', '0–1 级 5 条（占 5.6%）'],
      'advice': ['整体重心：优先治理冷水机组'],
      'rule_advice': ['原因未归类 6 条（占 7%），建议补充关键词规则'],
      'cause_unclassified_samples': [{'text': '原因不明', 'count': 2}],
      'result_unclassified_samples': [{'text': '待观察', 'count': 1}],
    },
    'cause': {
      '多原因单数': 10, '多原因占比': 11.1, '平均命中类数': 1.2,
      '次因分布': [{'name': '环境因素', 'count': 8, 'share': 8.9},
                   {'name': '设备本体故障', 'count': 4, 'share': 4.4}],
      '多标签样例': [{'text': '温度过高导致模块损坏', 'count': 2,
                      'hits': ['设备本体故障', '环境因素']}],
    },
  }}
  text = _assert_numbered(build_facts(stats, BREAKDOWN_YEARLY_SPEC, 'breakdown_topics', details))
  assert '故障分类归类（按专业 / 设备类型，全量 100 起）' in text, text
  assert '覆盖 95 起（占 95%）' in text, text
  assert '设备类型为空（未标注）1 起（（空设备类型） 1）' in text, text
  assert '归「其他」' not in text, text
  assert '增加 20 起（上一年度 80 起）' in text, text
  mtext = _assert_numbered(build_facts(
      stats, BREAKDOWN_MONTHLY_SPEC, 'breakdown_topics', details))
  assert '本期' in mtext, mtext
  assert '本年' in text and '本期' not in text, text
  assert ('专业「供配电」：本年 60 起（占 60%），上一年度 50 起（增加 10 起），'
          '占比变化 +12.5 个百分点；主要级别 2级 40、3级 20；主要园区 A园区 30；'
          '主要部门 A1分部 20；Top 设备类型 冷水机组 30') in text, text
  assert '专业「制冷」：本年 35 起（占 35%），无上一年度数据；主要级别 3级 35' in text, text
  assert ('设备类型「冷水机组」（制冷）：本年 30 起（占 30%），上一年度 25 起（增加 5 起），'
          '占比变化 +3.5 个百分点；级别分布 2级 20、3级 10；高发地点 M1-301 12'
          ) in text, text
  assert ('故障专业与设备类型构成（旭日图数据）：专业 供配电 60起（占 60%）、'
          '制冷 35起（占 35%）') in text, text
  assert '设备类型共 1 类：冷水机组（制冷）30起（占 30%）' in text, text
  assert '设备类型 × 故障级别（Top10）：' in text, text
  assert '设备类型「冷水机组」（制冷）级别分布：2级 20、3级 10' in text, text
  assert '故障详情有效样本 90 条（另取数失败 2 条）' in text, text
  assert ('原因分类（全量故障详情 90 条，桶合计）：环境因素 45（占 75%）、'
          '设备本体故障 15（占 25%）') in text, text
  assert ('处置结果分类（全量故障详情 90 条，桶合计）：更换备件 50（占 83.3%）、'
          '维修修复 10（占 16.7%）') in text, text
  assert ('全部设备类型主因与主处置结果：冷水机组：主因 环境因素（45/60），'
          '主结果 更换备件（50/60）') in text, text
  assert '按设备类型对比原因与处置结果（Top10 设备类型，占比分母为该类别详情单数）' in text, text
  assert ('设备类型「冷水机组」（制冷，详情 30 条 / 全量 35 起）；'
          '原因 Top5 环境因素 25（占 83.3%）；处置结果 Top5 更换备件 20（占 66.7%）；'
          '原因未归类/未标注 3 条（占 10%）；处置结果未归类/未标注 4 条（占 13.3%）；'
          '典型案例 T-1「冷水机组高温报警」（2级，廊坊园区），'
          '原因摘要：冷却水温过高，结果摘要：已修复') in text, text
  assert ('设备类型针对性建议（平台按本章数据确定性规则触发）：\n'
          '设备类型「冷水机组」：主因「环境因素」占 83.3%，建议核查制冷机组运行状态'
          ) in text, text
  assert ('园区针对性分析（按详情行归属园区）：\n'
          '园区「廊坊园区」详情 50 条（占 55.6%）；主要设备类型 冷水机组 25（占 50%）；'
          '0–1 级 5 条（占 10%）；原因未归类 8%；处置结果未归类 0%；'
          '高于整体最多的设备类型 冷水机组（高 12.5 个百分点）；'
          '建议：主导设备类型「冷水机组」占 50%，建议专项排查') in text, text
  assert '整体分析：主设备类型 Top3 占比 80%；0–1 级 5 条（占 5.6%）' in text, text
  assert '整体建议：整体重心：优先治理冷水机组' in text, text
  assert '填报改进建议：原因未归类 6 条（占 7%），建议补充关键词规则' in text, text
  assert '原因未归类高频样例：「原因不明」（2 次）' in text, text
  assert '处置结果未归类高频样例：「待观察」（1 次）' in text, text
  # 多标签（主因取首命中、次因取其余命中桶）事实句
  assert ('原因多标签归类：多原因（同一文本命中 ≥2 个原因桶）10 条（占 11.1%），'
          '平均每条命中 1.2 类；次因分布（占全量有效详情，一单可命中多个次因）：'
          '环境因素 8（占 8.9%）、设备本体故障 4（占 4.4%）') in text, text

  # 无上一年度（prev_total=0，不是 None）：首句写「无上一年度数据」，不写「上一年度 0 起」
  no_prev = {'breakdown_topics': {
    'total': 100, 'prev_total': 0, 'classified': 100, 'unclassified': 0,
    'cov_pct': 100.0, 'groups': [{'name': '供配电', 'count': 100, 'share': 100.0,
                                  'prev_count': None, 'levels': {}, 'parks': [],
                                  'dcs': [], 'top_types': []}],
    'types': [],
  }}
  npt = _assert_numbered(build_facts(
      no_prev, BREAKDOWN_YEARLY_SPEC, 'breakdown_topics', details))
  assert '；无上一年度数据' in npt and '上一年度 0 起' not in npt, npt

  # 详情不可用：只出一句说明，仍保留分类事实
  un = _assert_numbered(build_facts(
      stats, BREAKDOWN_YEARLY_SPEC, 'breakdown_topics',
      {'breakdown_topics': {'available': False, 'failed_n': 3}}))
  assert ('本年故障详情不可用，按设备类型的原因/处置结果对比与针对性分析不可用'
          '（取数失败 3 条）') in un, un
  assert '原因分类（' not in un and '处置结果分类（' not in un, un
  assert '原因多标签归类：' not in un, un
  # 无分类统计 → 零事实
  assert build_facts({'window': {'period': 'yearly'}}, BREAKDOWN_YEARLY_SPEC,
                     'breakdown_topics', details) == []


def test_recurrence_facts_clusters_and_degradation():
  """重复故障集中分析事实：簇 Top 的次数/跨度/主因/处置/优先级 + 台账缺口，缺键/空簇降级返回空。"""
  recur = {
    'available': True, '候选簇数': 3,
    '优先级判据': [{'name': '立即治理',
                    '判据': '次数 ≥5，或簇内含 0–1 级故障'}],
    '台账缺口': ['设备唯一标识 / 资产编号', '责任人 / 治理期限'],
    'clusters': [
      {'name': '廊坊园区｜UPS蓄电池（A101机房）', '园区': '廊坊园区', '次数': 5,
       '首次': '2026-01-05', '末次': '2026-10-20',
       '跨度天数': 288, '跨度月数': 9.5,
       '主因': '设备老化/磨损', '主因一致': True,
       '处置动作构成': [{'name': '更换备件', 'count': 3},
                       {'name': '复位重启', 'count': 2}],
       '更换备件': [{'name': '蓄电池组', 'count': 2}],
       '涉及部门': ['A1分部'],
       '建议优先级': '立即治理',
       '判断建议': '同根因反复（主因「设备老化/磨损」），建议列入专项治理'},
      {'name': '廊坊园区｜冷水机组（M1-301）', '园区': '廊坊园区', '次数': 3,
       '首次': None, '末次': None,
       '跨度天数': None, '跨度月数': None,
       '主因': '', '主因一致': False,
       '处置动作构成': [], '更换备件': [],
       '涉及部门': [], '建议优先级': '持续观察',
       '判断建议': '未触发升级条件，按现有措施持续观察'},
    ],
  }
  stats = {'window': {'period': 'yearly'},
           'breakdown_topics': {'available': True}}
  text = _assert_numbered(build_facts(
      stats, BREAKDOWN_YEARLY_SPEC, 'repeat',
      {'breakdown_topics': {'recurrence': recur}}))
  assert ('重复故障集中分析：次数 ≥ 3 的重复故障簇按次数降序取前 2 簇'
          '（共 3 个候选簇）') in text, text
  assert '建议优先级「立即治理」判据：次数 ≥5，或簇内含 0–1 级故障' in text, text
  assert '复发间隔' not in text, text
  first = ('重复故障簇「廊坊园区｜UPS蓄电池（A101机房）」：5 次；首次 2026-01-05，末次 2026-10-20；'
           '跨度 288 天（约 9.5 个月）；主因 设备老化/磨损（主因一致：是）；'
           '历史处置 更换备件 3、复位重启 2；更换备件 蓄电池组 2 次；涉及部门 A1分部；'
           '优先级 P0（立即治理）；判断建议：同根因反复（主因「设备老化/磨损」），'
           '建议列入专项治理')
  assert first in text, text
  second = ('重复故障簇「廊坊园区｜冷水机组（M1-301）」：3 次；'
            '优先级 P3（持续观察）；判断建议：未触发升级条件，按现有措施持续观察')
  assert second in text, text
  assert ('工单台账缺口（无独立字段，不做推断）：设备唯一标识 / 资产编号、'
          '责任人 / 治理期限') in text, text
  # 候选簇数 == 已取簇数 → 不写「（共 N 个候选簇）」
  recur2 = dict(recur, 候选簇数=1, clusters=recur['clusters'][:1])
  t2 = _assert_numbered(build_facts(
      stats, BREAKDOWN_YEARLY_SPEC, 'repeat',
      {'breakdown_topics': {'recurrence': recur2}}))
  assert '（共 ' not in t2 and '取前 1 簇' in t2, t2
  # 缺键 / 不可用 / 空簇 → 降级返回空（不报错）
  for d in (None, {}, {'breakdown_topics': {}},
            {'breakdown_topics': {'recurrence': None}},
            {'breakdown_topics': {'recurrence': {'available': False, 'clusters': []}}},
            {'breakdown_topics': {'recurrence': {'available': True, 'clusters': []}}}):
    assert build_facts(stats, BREAKDOWN_YEARLY_SPEC, 'repeat', d) == [], d


def test_change_yearly_change_type_facts_gated_by_mix_shift_chart():
  """年度变更「变更类型」章：有 mix_shift 图才出结构占比事实；周/月变更 spec 无该图 → 不出。"""
  from service.scheduled_task.report.spec import (
    MERGED_CHANGE_SPEC, MERGED_CHANGE_YEARLY_SPEC)
  ms = {'dims': {'变更类型': [
    {'项目': '计划型变更', '本期': 8, '上期': 6, '本期占比': 80, '上期占比': 75,
     '占比变化': 5.0, '增减': 2}]}, 'movers': []}
  stats = {'window': {'period': 'yearly'}, 'mix_shift': ms}
  text = '\n'.join(_facts(stats, 'change_type', spec=MERGED_CHANGE_YEARLY_SPEC))
  assert '变更类型结构占比迁移（按本年单量降序）' in text, text
  assert '变更类型「计划型变更」：本年 8 单（占 80%），去年 6 单（占 75%）' in text, text
  assert _facts(stats, 'change_type', spec=MERGED_CHANGE_SPEC) == []


def test_change_topic_facts_matrix_and_coverage():
  """年度变更归因章事实：覆盖率 + 事项分布 + 变更类型×事项矩阵（坐标写全）。"""
  from service.scheduled_task.report.change_topics import analyze
  from service.scheduled_task.report.spec import MERGED_CHANGE_YEARLY_SPEC
  rows = [{'ticketNo': 'P1', 'projectName': 'UPS季度维护', 'modifyTypeV2': '1'}]
  ct = analyze(rows)
  lines = [f['事实'] for f in build_facts(
    {'window': {'period': 'yearly'}}, MERGED_CHANGE_YEARLY_SPEC, 'change_topics',
    details={'change_topics': ct})]
  text = '\n'.join(lines)
  assert '变更事项归类覆盖：已归类 1/1（100%）' in text, text
  assert '变更事项「维护保养」1 单（占 100%）' in text, text
  assert '变更类型×变更事项分布' in text and '计划型变更 维护保养 1 单' in text, text
  assert build_facts({}, MERGED_CHANGE_YEARLY_SPEC, 'change_topics', details={}) == []


def test_change_risk_facts_two_roles():
  """年度变更紧急/高风险两章事实：子集规模、高频原因、复核汇总。"""
  from service.scheduled_task.report.change_risk import analyze
  from service.scheduled_task.report.spec import MERGED_CHANGE_YEARLY_SPEC
  ts = '1780243200000'   # 2026-06-01 08:00 CST（落在统计期内）
  rows = [{'ticketNo': 'A', 'modifyTypeV2': '3', 'ticketType': '3', 'specialty': '1',
           'companyName': '润泽科技发展有限公司', 'projectName': '机柜加电',
           'scheduledStartTime': ts},
          {'ticketNo': 'B', 'modifyTypeV2': '1', 'ticketType': '1', 'specialty': '2',
           'companyName': '润泽科技发展有限公司', 'projectName': '空调维护',
           'scheduledStartTime': ts}]
  det = [{'ticketNo': 'A', 'fields': {'变更方案': '按MOP执行', '风险识别': '风险',
                                      '变更原因': '客户上电'}}]
  cr = analyze(rows, det, {'window': {'cur': ['2026-01-01', '2026-12-31']}})
  u = '\n'.join(f['事实'] for f in build_facts(
    {'window': {'period': 'yearly'}}, MERGED_CHANGE_YEARLY_SPEC, 'urgent_change',
    details={'change_risk': cr}))
  assert '紧急变更共 1 单' in u and '高频变更原因原文「客户上电」1 单' in u, u
  h = '\n'.join(f['事实'] for f in build_facts(
    {'window': {'period': 'yearly'}}, MERGED_CHANGE_YEARLY_SPEC, 'high_risk_change',
    details={'change_risk': cr}))
  assert '高风险变更共 1 单' in h and '全量复核「风险评估已填写」' in h, h
  assert build_facts({}, MERGED_CHANGE_YEARLY_SPEC, 'urgent_change', details={}) == []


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
