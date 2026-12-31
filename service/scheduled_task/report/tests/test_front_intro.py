"""首页导论自检（纯 assert，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_front_intro`

守住五件事：

1. **绝不硬编码**：导论里的数字全部来自入参 `stats` / `details`，改入参数字跟着变
   （示例里那些 2527 / 49.7% / 953 只是口径，绝不能出现在输出里）。
2. **缺数据就省略**：任一分句/面板的输入缺失（None / 空）整句不写，不编、不补 0；
   `build_intro({}, {}, spec)` 不报错。
3. **HTML 结构**：`_intro_block` 标题只印「导论」，整块浅蓝底 + 左色条的一个 `.intro-panel`，
   4 条 actions 的纯段落文本（无 `intro-no` 序号图标），文本一律转义；空字段不出空块。
4. **颜色渲染**：`RZ_CSS` 有 `.intro*` 全套 class 与 `print-color-adjust: exact`，
   旧的蓝/橙/绿分块与标签 class 已移除。
5. **门控**：仅 `BREAKDOWN_YEARLY_SPEC` 的 `front_intro` 为 True，其余 spec 全 False。
"""

import re
import types

from core.sandbox.report_style import RZ_CSS
from service.scheduled_task.report import render
from service.scheduled_task.report.intro import build_intro
from service.scheduled_task.report.spec import (
  _PERIOD_SPECS, _SPECS, get_report_spec,
)

_SPEC = get_report_spec('breakdown__nationwide__yearly')

_STATS = {
  'window': {'cur': ['2026-01-01', '2026-12-31'], 'prev': ['2025-01-01', '2025-12-31'],
             'period': 'yearly'},
  'total': 1200,
  'mom': {'prev_total': 1186, 'delta': 14, 'pct': 1.2},
  'quality': {'over_6h_rate': 49.7, 'over_6h_n': 596, 'repeat_n': 452,
              'repeat_rate': 37.7, 'repeat_classes': 9},
  'risk': {'open_n': 23, 'high_open_n': 40, 'long_n': 17},
  'repeat': [
    {'equipment': '冷却塔', 'count': 9},
    {'equipment': '冷水机组', 'count': 8},
    {'equipment': '冷却塔', 'count': 7},
    {'equipment': 'UPS 蓄电池', 'count': 6},
    {'equipment': '动环监控', 'count': 5},
    {'equipment': '精密空调', 'count': 4},
  ],
}
_DETAILS = {
  'overdue': {'breakdown': {'causes': {'rows': [
    # 故意不按单量降序，验证 intro 自己排序；「未标注」不得进瓶颈句
    {'bucket': '实际处置耗时较长', 'overdue_n': 60},
    {'bucket': '等待外部支持', 'overdue_n': 90},
    {'bucket': '处置完成未及时关单', 'overdue_n': 30},
    {'bucket': '未标注', 'overdue_n': 500},
  ]}}},
}


def test_uses_real_numbers_from_input():
  got = build_intro(_STATS, _DETAILS, _SPEC)
  assert got['title'] == '导论', got['title']
  ov = got['overview']
  assert '2026 年共受理故障工单 1200 起' in ov, ov
  assert '同比增加 1.2%' in ov, ov
  assert '总体故障规模基本稳定' in ov, ov
  assert '超 6 小时工单占比 49.7%' in ov, ov
  assert '重复故障涉及 452 单、占 37.7%' in ov, ov
  assert '未关闭故障 23 单，其中高风险未关闭 40 单' in ov, ov
  bn = got['bottleneck']
  # 按 overdue_n 降序取前 3 + repeat 前 4 个去重设备
  assert bn == ('主要瓶颈不是单纯现场修复，而是备件 / 厂家等待、外部施工配合、'
                '现场排查维修耗时较长、修复后验收关单滞后，以及冷却塔、冷水机组、'
                'UPS 蓄电池、动环监控等重复问题缺乏根治闭环。'), bn
  assert '未标注' not in bn
  acts = got['actions']
  assert len(acts) == 4, acts
  assert '高风险未关闭 40 单' in acts[0] and '超 3 天停滞 17 单' in acts[0], acts[0]
  assert '重复故障 452 单' in acts[1] and '涉及 9 类设备' in acts[1] \
    and '占 37.7%' in acts[1], acts[1]
  assert 'verdict' not in got, got


def test_not_hardcoded():
  """改入参 → 输出跟着变；示例口径数字绝不出现。"""
  got = build_intro(_STATS, _DETAILS, _SPEC)
  blob = ''.join([got['overview'], got['bottleneck'], *got['actions']])
  for banned in ('2527', '49.7%', '953', '82 单'):
    if banned in blob:
      # 49.7% 只在入参恰为 49.7 时才出现（本测试入参就是 49.7）——排除它
      assert banned == '49.7%', banned
  other = {
    **_STATS,
    'window': {'cur': ['2030-01-01', '2030-12-31']},
    'total': 777,
    'mom': {'prev_total': 700, 'delta': 77, 'pct': 11.0},
    'quality': {'over_6h_rate': 12.5, 'repeat_n': 3, 'repeat_rate': 4.0},
    'risk': {'open_n': 2, 'high_open_n': 1, 'long_n': 0},
  }
  g2 = build_intro(other, _DETAILS, _SPEC)
  assert g2['title'] == '导论', g2['title']
  assert '777' in g2['overview'] and '1200' not in g2['overview'], g2['overview']
  assert '同比增加 11%' in g2['overview'] and '总体故障规模有所扩大' in g2['overview']
  assert '超 6 小时工单占比 12.5%' in g2['overview']
  assert '2527' not in ''.join([g2['overview'], g2['bottleneck']])


def test_mom_none_and_zero_and_negative():
  base = {'window': {'cur': ['2026-01-01', '2026-12-31']}, 'total': 50}
  g = build_intro(base, {}, _SPEC)
  assert g['overview'] == '2026 年共受理故障工单 50 起。', g['overview']
  assert '同比' not in g['overview'] and '稳定' not in g['overview']
  g0 = build_intro({**base, 'mom': {'pct': 0}}, {}, _SPEC)
  assert '同比持平' in g0['overview'] and '总体故障规模基本稳定' in g0['overview']
  gn = build_intro({**base, 'mom': {'pct': -8.0}}, {}, _SPEC)
  assert '同比减少 8%' in gn['overview'] and '总体故障规模有所下降' in gn['overview']
  gs = build_intro({**base, 'mom': {'pct': -2.0}}, {}, _SPEC)
  assert '同比减少 2%' in gs['overview'] and '总体故障规模基本稳定' in gs['overview']


def test_missing_details_degrades():
  """缺 overdue/breakdown/causes → 瓶颈只用设备；全缺整段省略；不报错、不编数字。"""
  g = build_intro(_STATS, {}, _SPEC)
  assert g['bottleneck'] == ('主要瓶颈在于冷却塔、冷水机组、UPS 蓄电池、动环监控'
                             '等重复问题缺乏根治闭环。'), g['bottleneck']
  g2 = build_intro(_STATS, {'overdue': {}}, _SPEC)
  assert g2['bottleneck'] == g['bottleneck'], g2['bottleneck']
  g3 = build_intro(_STATS, {'overdue': {'breakdown': {'available': False}}}, _SPEC)
  assert g3['bottleneck'] == g['bottleneck'], g3['bottleneck']
  # 只有原因、没有 repeat
  no_rep = {k: v for k, v in _STATS.items() if k != 'repeat'}
  g4 = build_intro(no_rep, _DETAILS, _SPEC)
  assert g4['bottleneck'].startswith('主要瓶颈不是单纯现场修复，而是') and '闭环' not in g4['bottleneck'][-10:]
  assert g4['bottleneck'].endswith('修复后验收关单滞后。')
  # 全空：不报错、空段、actions 仍 4 条且不编数字
  e = build_intro({}, {}, _SPEC)
  assert e['title'] == '导论', e['title']
  assert e['overview'] == '' and e['bottleneck'] == ''
  assert len(e['actions']) == 4
  # 数据缺失时不写数字（「超 3 天停滞」是固定建议文案的阈值，不是数据）
  assert all(not re.search(r'\d+\s*(单|类|%)', a) for a in e['actions'][:2]), e['actions']
  assert all('（当前' not in a and '（重复故障' not in a for a in e['actions'][:2]), e['actions']
  assert e['actions'][2] and e['actions'][3]


def test_intro_block_html():
  got = build_intro(_STATS, _DETAILS, _SPEC)
  html = render._intro_block(got)
  assert 'class="intro" id="sec-intro"' in html
  assert html.count('class="intro-panel"') == 1, html
  assert '<h2 class="intro-title">导论</h2>' in html
  assert '一页纸结论' not in html
  for gone in ('intro-blue', 'intro-orange', 'intro-green', 'intro-tag',
               'intro-actions', 'intro-head'):
    assert gone not in html, gone
  assert 'intro-no' not in html, html
  assert 'intro-row' not in html, html
  for act in got['actions']:
    assert f'<p>{act}</p>' in html, act
  # 转义：文本里的尖括号必须被转义
  xhtml = render._intro_block({'title': '<b>t</b>', 'overview': 'a<b>c',
                               'bottleneck': '', 'actions': []})
  assert '&lt;b&gt;t&lt;/b&gt;' in xhtml and 'a&lt;b&gt;c' in xhtml
  assert 'intro-orange' not in xhtml and 'intro-actions' not in xhtml
  assert 'intro-green' not in xhtml and 'intro-blue' not in xhtml, xhtml
  assert xhtml.count('class="intro-panel"') == 1, xhtml
  # 空 dict：只有外框 + </div>，不出空面板
  assert render._intro_block({}) == '<div class="intro" id="sec-intro"></div>'


def test_css_colors_and_print():
  for token in ('.intro ', '.intro-title', '.intro-panel'):
    assert token.strip() in RZ_CSS, token
  assert 'print-color-adjust: exact' in RZ_CSS
  assert '-webkit-print-color-adjust: exact' in RZ_CSS
  # 关键底色都在（深蓝标题、浅蓝底、左色条）
  for color in ('#134b70', '#eaf1fa', '#2d7fb9'):
    assert color in RZ_CSS, color
  # 旧分块/标签 class 与序号图标 class 已移除
  for gone in ('.intro-head', '.intro-blue', '.intro-orange', '.intro-green',
               '.intro-tag', '.intro-actions', '.intro-row', '.intro-no'):
    assert gone not in RZ_CSS, gone
  # 导论单独占一页（目录另起页）
  assert re.search(r'\.intro\s*\{[^}]*break-after:\s*page', RZ_CSS, re.S)


def test_spec_flag_gate():
  from service.scheduled_task.report.spec import MERGED_CHANGE_YEARLY_SPEC
  assert _SPEC.front_intro is True
  assert MERGED_CHANGE_YEARLY_SPEC.front_intro is True
  for key, sp in _SPECS.items():
    assert sp.front_intro is False, key
  for (ticket, period), sp in _PERIOD_SPECS.items():
    assert sp.front_intro == (ticket == 'breakdown' and period == 'yearly'), \
      (ticket, period, sp.front_intro)
  for ticket in ('event', 'breakdown', 'question', 'threshold'):
    for period in ('monthly', 'yearly'):
      sp = get_report_spec(f'{ticket}__nationwide__{period}')
      assert sp.front_intro == (ticket == 'breakdown' and period == 'yearly'), \
        (ticket, period, sp.front_intro)


def _stub_spec(front_intro: bool):
  """最小 spec 桩：只验 build_html 的门控与插入位置，不跑真实章节渲染器。"""
  return types.SimpleNamespace(
    title='故障工单分析报告（年度）',
    sections=('规模与趋势', '结论'),
    roles=('', ''),
    charts=(),
    ticket='breakdown',
    front_intro=front_intro,
    notes_appendix=False,
  )


def test_build_html_inserts_intro_before_toc():
  """门控生效：front_intro=True 时导论在封面之后、目录之前；False（周报）不出现。"""
  stats = {
    **_STATS,
    'trend': {'labels': ['2026-01'], 'cur': [1], 'prev': [0]},
  }
  html = render.build_html(stats, _DETAILS, {}, _stub_spec(True), set(),
                           generated_at='2026-12-26 10:00',
                           scope_label='全国', period_label='2026 年度')
  assert 'class="intro"' in html and 'id="sec-intro"' in html
  assert html.index('class="intro"') > html.index('class="cover"')
  assert html.index('class="intro"') < html.index('<nav class="toc">')
  assert '<h2 class="intro-title">导论</h2>' in html
  assert '一页纸结论' not in html
  # 无编号前言：目录条目不含导论、章节号不变
  toc = html.split('<nav class="toc">', 1)[1].split('</nav>', 1)[0]
  assert '导论' not in toc, toc
  assert '<li><a href="#sec-1">1. ' in toc
  # front_intro=False（周报等）→ 不出导论
  html_w = render.build_html(stats, {}, {}, _stub_spec(False), set())
  assert 'class="intro"' not in html_w


def test_change_yearly_intro():
  """年度变更导论：数字取自 stats（规模/同比/时效/积压），缺键整句省略，{} 不报错。"""
  from service.scheduled_task.report.spec import MERGED_CHANGE_YEARLY_SPEC
  stats = {
    'window': {'cur': ['2026-01-01', '2026-12-31'],
               'prev': ['2025-01-01', '2025-12-31'], 'period': 'yearly'},
    'total': 11368, 'mom': {'prev_total': 9048, 'delta': 2320, 'pct': 25.6},
    'flow': {
      'approve': {'timeout_rate': 37.2},
      'accept': {'timeout_rate': 38.9},
      'open': {'n': 356, 'rate': 3.1, 'overdue_n': 192, 'rows': [
        {'园区': '廊坊园区', '阶段': '驳回', '超期天数': 360},
        {'园区': '廊坊园区', '阶段': '驳回', '超期天数': 355},
        {'园区': '平湖园区', '阶段': '驳回', '超期天数': 120},
        {'园区': '廊坊园区', '阶段': '实施期', '超期天数': 30},
      ]},
    },
    'schedule': {'on_time_rate': 93.7},
    'change_type': {'emergency_rate': 13.3, 'unplanned_rate': 7.7},
    'quality': {'reject_n': 123, 'reject_rate': 1.1},
  }
  got = build_intro(stats, {}, MERGED_CHANGE_YEARLY_SPEC)
  ov = got['overview']
  assert '2026 年共受理变更工单 11368 单' in ov and '同比增加 25.6%' in ov, ov
  assert '总体变更规模有所扩大' in ov, ov
  assert '审批超时率 37.2%' in ov and '验收超时率 38.9%' in ov, ov
  assert '按时完成率 93.7%' in ov and '紧急变更占比 13.3%' in ov, ov
  assert '未关闭变更 356 单（其中已过计划结束时间 192 单）' in ov, ov
  bn = got['bottleneck']
  assert '审批超时率 37.2%' in bn and '廊坊园区' in bn and '驳回' in bn and '123 单' in bn, bn
  acts = got['actions']
  assert len(acts) == 4 and any('357' not in a for a in acts)
  assert any('已超期未关闭 192 单' in a and '驳回单 123 单' in a for a in acts), acts
  assert any('审批超时率 37.2%' in a for a in acts), acts
  # 缺键降级：只剩规模句；空入参不报错且建议仍 4 条
  deg = build_intro({'total': 10}, {}, MERGED_CHANGE_YEARLY_SPEC)
  assert '共受理变更工单 10 单' in deg['overview'], deg
  assert '同比' not in deg['overview'] and '超时率' not in deg['overview'], deg
  assert deg['bottleneck'] == '', deg
  empty = build_intro({}, {}, MERGED_CHANGE_YEARLY_SPEC)
  assert empty['overview'] == '' and empty['bottleneck'] == '' and len(empty['actions']) == 4
  # 不把「变更单量扩大」写成恶化
  assert '恶化' not in (ov + bn + ''.join(acts)), '变更单量定性不得写恶化'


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
    except Exception as e:                        # noqa: BLE001 — 自检脚本要报告一切异常
      failed.append(name)
      print(f'  ERROR {name}: {type(e).__name__}: {e}')
  print(f'\n{len(tests) - len(failed)}/{len(tests)} 通过'
        + (f'，失败：{failed}' if failed else ''))
  return 1 if failed else 0


if __name__ == '__main__':
  raise SystemExit(main())
