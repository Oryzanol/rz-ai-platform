"""故障报告「超时工单」分析的自检（纯 Python，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_overdue`

**不连库、不调真模型**：`core.model_gateway` 用 sys.modules 桩替换。覆盖：

1. 接单人统计：按超时单数降序、≥10 单才入表，详情覆盖率 ≥90% 才给承办总数/超时率；
2. 详情取到但受理人为空 → 归「未标注」（≥10 单才入表）；详情根本没取到的**不**归因；
3. 超时集中度（园区短名 + 部门）+ 原因归类（首命中 / 未标注）+ 确定性结论 + 空降级；
4. 进展归纳（超时单 ≤10 条全量 / >10 条按超时时长分段抽检）：可归集样本 <3 条跳过不调模型；
   ≥3 条调一次模型并解析 JSON 为 `{rows, summary}`（解析失败降级为空 dict）；
   样本数封顶 10，且各时长段轮流入选；
5. 整段 analyze 对模型异常 fail-open（summary 退空 dict、handlers/breakdown 照出、available=True）。
"""

import asyncio
import sys
import types
from contextlib import contextmanager
from unittest import mock

from service.scheduled_task.report import overdue


def _stats(nos, minutes=None, extras=None):
  mins = minutes if minutes is not None else [600] * len(nos)
  allrows = []
  for i, (n, m) in enumerate(zip(nos, mins)):
    row = {'ticketNo': n, 'projectName': f'故障{n}', 'equipmentType': 'UPS蓄电池',
           'occurred': '2026-10-05 10:00', 'readable': '10 小时', 'minutes': m}
    if extras:
      row.update(extras[i])
    allrows.append(row)
  return {'overdue': {'all': allrows, 'severe': allrows[:5]}}


def _details(rows):
  return {'rows': rows}


@contextmanager
def _fake_model(reply='', exc=None):
  """把 `core.model_gateway.model_gateway.chat` 换成桩，返回调用记录列表。"""
  calls = []

  async def chat(**kw):
    calls.append(kw)
    if exc is not None:
      raise exc
    return reply

  mod = types.ModuleType('core.model_gateway')
  mod.model_gateway = types.SimpleNamespace(chat=chat)
  with mock.patch.dict(sys.modules, {'core.model_gateway': mod}):
    yield calls


def test_handlers_count_sort_and_coverage_gate():
  """覆盖率不足（<90%）：只给超时单数，不给承办总数/超时率；≥10 单才入表。"""
  stats = _stats([f'A{i}' for i in range(12)] + [f'B{i}' for i in range(10)]
                 + [f'C{i}' for i in range(8)])
  details = _details(
    [{'ticketNo': f'A{i}', 'fields': {'受理人': '张三'}} for i in range(12)]
    + [{'ticketNo': f'B{i}', 'fields': {'受理人': '李四'}} for i in range(10)]
    + [{'ticketNo': f'C{i}', 'fields': {'受理人': ''}} for i in range(8)])
  h = overdue.build_handlers(stats, details)
  assert h['overdue_n'] == 30, h
  assert h['coverage'] == round(22 / 30, 3) and h['annotated'] is False, h
  assert [(r['handler'], r['overdue_n'], r['total'], r['rate']) for r in h['rows']] == [
    ('张三', 12, None, None), ('李四', 10, None, None)], h['rows']


def test_handlers_annotated_gives_total_and_rate():
  """覆盖率达 90% 以上：补承办总数（该受理人全部详情单量）与超时率。"""
  stats = _stats([f'T{i}' for i in range(1, 11)])
  details = _details(
    [{'ticketNo': f'T{i}', 'fields': {'受理人': '张三'}} for i in range(1, 11)]
    + [{'ticketNo': 'T11', 'fields': {'受理人': '张三'}}])   # 非超时单，只进承办总数分母
  h = overdue.build_handlers(stats, details)
  assert h['annotated'] is True and h['coverage'] == 1.0, h
  assert h['rows'] == [{'handler': '张三', 'overdue_n': 10, 'total': 11, 'rate': 90.9}], h['rows']


def test_handlers_unannotated_bucket_only_when_detail_seen():
  """详情取到但受理人空 → 归「未标注」；详情没取到的单不归因、也不进未标注。"""
  stats = _stats([f'T{i}' for i in range(1, 13)])
  details = _details([{'ticketNo': f'T{i}', 'fields': {'受理人': ''}} for i in range(1, 12)])
  # T12 没有详情行 → 不计入未标注（那是没查，不是没填）
  h = overdue.build_handlers(stats, details)
  assert h['rows'] == [{'handler': '未标注', 'overdue_n': 11, 'total': None,
                        'rate': None}], h['rows']


def test_handlers_empty_overdue():
  h = overdue.build_handlers({}, {})
  assert h == {'rows': [], 'non_person': [], 'coverage': 0.0,
               'annotated': False, 'overdue_n': 0, 'person_n': 0, 'min_n': 10}, h


def test_handlers_split_multi_person_and_matched_by_ticket():
  """多人串按人各计 1；matched 按有受理人的超时工单数（不是人名计数和）。"""
  stats = _stats([f'T{i}' for i in range(1, 11)])
  details = _details([{'ticketNo': f'T{i}', 'fields': {'受理人': '张三、李四'}}
                      for i in range(1, 11)])
  h = overdue.build_handlers(stats, details)
  assert h['coverage'] == 1.0 and h['annotated'] is True, h   # 10/10 单，不是 20/10
  assert [(r['handler'], r['overdue_n'], r['total']) for r in h['rows']] == [
    ('张三', 10, 10), ('李四', 10, 10)], h['rows']
  assert h['person_n'] == 2, h


def test_handlers_trailing_digit_normalized():
  """尾随数字归一：张凯2 / 董瑞1 → 张凯 / 董瑞。"""
  stats = _stats([f'T{i}' for i in range(1, 13)])
  details = _details(
    [{'ticketNo': f'T{i}', 'fields': {'受理人': '张凯2'}} for i in range(1, 7)]
    + [{'ticketNo': f'T{i}', 'fields': {'受理人': '张凯'}} for i in range(7, 13)]
    + [{'ticketNo': 'T13', 'fields': {'受理人': '董瑞1'}}])   # 非超时单，只进承办总数
  h = overdue.build_handlers(stats, details)
  assert [(r['handler'], r['overdue_n']) for r in h['rows']] == [('张凯', 12)], h['rows']
  # 董瑞仅 1 单（< HANDLER_MIN_N=10）→ 不入表
  assert h['person_n'] == 1, h


def test_handlers_units_go_to_non_person():
  """值守单元（含机构字样）进 non_person，不进接单人 rows、不算个人归因。"""
  stats = _stats([f'T{i}' for i in range(1, 13)])
  details = _details(
    [{'ticketNo': f'T{i}', 'fields': {'受理人': 'A1数据中心监控大厅'}} for i in range(1, 12)]
    + [{'ticketNo': 'T12', 'fields': {'受理人': '张凯'}}])
  h = overdue.build_handlers(stats, details)
  # 张凯仅 1 单（< HANDLER_MIN_N=10）→ 不入表
  assert h['rows'] == [], h['rows']
  assert h['non_person'] == [{'unit': 'A1数据中心监控大厅', 'overdue_n': 11}], h['non_person']
  assert h['annotated'] is True and h['coverage'] == 1.0, h
  assert h['person_n'] == 1, h


def test_handlers_unannotated_coverage_gate_shape():
  """覆盖率不足时 rows 不带承办总数/超时率（annotated=False）。"""
  stats = _stats([f'T{i}' for i in range(1, 21)])
  details = _details([{'ticketNo': f'T{i}', 'fields': {'受理人': '张三'}}
                      for i in range(1, 13)])
  h = overdue.build_handlers(stats, details)
  assert h['annotated'] is False and h['coverage'] == 0.6, h
  assert h['rows'] == [{'handler': '张三', 'overdue_n': 12,
                        'total': None, 'rate': None}], h['rows']
  assert h['person_n'] == 1, h


def test_breakdown_concentration_short_names():
  """园区短名 + 部门聚合；占比分母=超时单总数；单园区无 company 回退 scope/未标注。"""
  stats = _stats(['T1', 'T2', 'T3', 'T4'], extras=[
    {'company': '润泽科技发展有限公司', 'dc': 'A1分部'},
    {'company': '润泽科技发展有限公司', 'dc': 'A1分部'},
    {'company': '广东润惠科技发展有限公司', 'dc': 'A2分部'},
    {'company': '', 'dc': ''},
  ])
  stats['window'] = {'period': 'yearly', 'scope': '平湖园区'}
  bd = overdue.build_breakdown(stats, _details([]))
  assert bd['available'] is True and bd['overdue_n'] == 4, bd
  assert bd['by_park']['rows'] == [
    {'park': '廊坊园区', 'overdue_n': 2, 'pct': 50},
    {'park': '佛山园区', 'overdue_n': 1, 'pct': 25},
    {'park': '平湖园区', 'overdue_n': 1, 'pct': 25},
  ], bd['by_park']
  assert bd['by_park']['top_pct'] == 100, bd['by_park']
  assert bd['by_dept']['rows'] == [
    {'dept': 'A1分部', 'overdue_n': 2, 'pct': 50},
    {'dept': 'A2分部', 'overdue_n': 1, 'pct': 25},
    {'dept': '未标注', 'overdue_n': 1, 'pct': 25},
  ], bd['by_dept']
  # 园区 → 部门层级：一张表，园区汇总行 + 其下部门子行；占比分母均为超时单总数
  assert bd['by_park_dept']['rows'] == [
    {'park': '廊坊园区', 'overdue_n': 2, 'pct': 50,
     'depts': [{'dept': 'A1分部', 'overdue_n': 2, 'pct': 50}]},
    {'park': '佛山园区', 'overdue_n': 1, 'pct': 25,
     'depts': [{'dept': 'A2分部', 'overdue_n': 1, 'pct': 25}]},
    {'park': '平湖园区', 'overdue_n': 1, 'pct': 25,
     'depts': [{'dept': '未标注', 'overdue_n': 1, 'pct': 25}]},
  ], bd['by_park_dept']
  assert (sum(r['overdue_n'] for r in bd['by_park_dept']['rows'])
          == sum(d['overdue_n'] for r in bd['by_park_dept']['rows']
                 for d in r['depts'])
          == sum(r['overdue_n'] for r in bd['by_dept']['rows'])
          == bd['overdue_n']), bd['by_park_dept']
  assert bd['causes']['attributed_n'] == 0, bd['causes']
  assert bd['causes']['rows'] == [{'bucket': '未标注', 'overdue_n': 4, 'pct': 100,
                                   'note': overdue._CAUSE_NOTES['未标注'],
                                   'samples': ['T1', 'T2', 'T3']}], bd['causes']


def test_breakdown_cause_first_hit_and_unannotated():
  """原因按规则首命中归类（桶固定顺序）；无文本/未命中归「未标注」。"""
  stats = _stats(['T1', 'T2', 'T3', 'T4', 'T5'], extras=[
    {'company': '润泽科技发展有限公司', 'dc': 'A1分部'}] * 5)
  details = _details([
    {'ticketNo': 'T1', 'fields': {'处置总结': '更换备件后恢复，未及时关单'}},   # 流程桶（优先于更换/备件）
    {'ticketNo': 'T2', 'fields': {'处置过程': '等待厂家到货'}},            # 外部等待
    {'ticketNo': 'T3', 'fields': {'处置过程': '逐个点位排查接线'}},        # 现场处置
    {'ticketNo': 'T4', 'fields': {'处置过程': '已通知厂家，至今未关单'}},   # 至今未关单（先于外部等待）
    {'ticketNo': 'T5', 'fields': {'处置过程': '现场情况复杂'}},            # 未命中 → 未标注
  ])
  bd = overdue.build_breakdown(stats, details)
  got = {r['bucket']: r['overdue_n'] for r in bd['causes']['rows']}
  assert got == {'实际处置耗时较长': 1, '等待外部支持': 1, '处置完成未及时关单': 1,
                 '至今未关单': 1, '未标注': 1}, got
  assert [r['bucket'] for r in bd['causes']['rows']] == list(overdue._CAUSE_ORDER), bd['causes']
  assert bd['causes']['attributed_n'] == 4 and bd['causes']['attributed_pct'] == 80, bd['causes']
  by_bucket = {r['bucket']: r for r in bd['causes']['rows']}
  assert by_bucket['等待外部支持']['samples'] == ['T2'], by_bucket['等待外部支持']
  assert by_bucket['至今未关单']['samples'] == ['T4'], by_bucket['至今未关单']


def test_breakdown_conclusion_main_cause_and_concentration():
  """确定性结论：主因（排除未标注的最大桶）+ 最集中部门 + 多园区时园区。"""
  stats = _stats([f'W{i}' for i in range(1, 7)] + [f'R{i}' for i in range(1, 5)], extras=(
    [{'company': '润泽科技发展有限公司', 'dc': 'A1分部'}] * 6
    + [{'company': '广东润惠科技发展有限公司', 'dc': 'A2分部'}] * 4))
  details = _details(
    [{'ticketNo': f'W{i}', 'fields': {'处置过程': '等待厂家到货'}} for i in range(1, 7)]
    + [{'ticketNo': f'R{i}', 'fields': {'处置过程': '更换模块'}} for i in range(1, 5)])
  bd = overdue.build_breakdown(stats, details)
  text = bd['conclusion']
  assert '等待外部支持' in text and '60%' in text and 'A1分部' in text, text
  assert '廊坊园区' in text, text
  assert '未标注' not in text, text


def test_breakdown_empty_overdue_degrades():
  assert overdue.build_breakdown({}, {}) == {'available': False}


def test_summarize_skips_when_samples_below_three():
  stats = _stats(['T1', 'T2'])
  details = _details([
    {'ticketNo': 'T1', 'fields': {'处置过程': '排查线路'}},
    {'ticketNo': 'T2', 'fields': {'原因分析': '电池老化'}},
  ])
  with _fake_model(exc=AssertionError('不应调用模型')) as calls:
    out = asyncio.run(overdue.summarize(stats, details))
  assert out == {} and calls == [], (out, calls)


def test_summarize_calls_model_with_three_samples():
  stats = _stats(['T1', 'T2', 'T3'])
  details = _details([
    {'ticketNo': 'T1', 'fields': {'处置过程': '排查线路', '原因分析': '接头松动', '处置总结': '已紧固'}},
    {'ticketNo': 'T2', 'fields': {'处置过程': '更换模块'}},
    {'ticketNo': 'T3', 'fields': {'原因分析': '软件告警'}},
  ])
  reply = ('{"rows":[{"工单编号":"T1","故障名称":"故障T1",'
           '"关键过程":"处置及时","超时情况":"实际处置耗时较长"}],"总结":"接线不良。"}')
  with _fake_model(reply=reply) as calls:
    out = asyncio.run(overdue.summarize(stats, details))
  assert out == {'rows': [{'ticketNo': 'T1', 'projectName': '故障T1',
                           'process': '处置及时', 'status': '实际处置耗时较长'}],
                 'summary': '接线不良。'}, out
  assert len(calls) == 1 and calls[0]['caller'] == 'breakdown_overdue', calls
  assert calls[0].get('json_mode') is True, calls


def test_parse_summary_robust():
  """JSON 解析：直接对象、代码围栏、字段别名 拖延原因→关键过程、垃圾串→空。"""
  import json
  good = json.dumps({'rows': [{'工单编号': 'T1', '故障名称': 'F1',
                              '拖延原因': '等备件', '超时情况': '等待外部支持'}],
                     '总结': '多为等备件'}, ensure_ascii=False)
  assert overdue._parse_summary(f'```json\n{good}\n```') == {
    'rows': [{'ticketNo': 'T1', 'projectName': 'F1',
              'process': '等备件', 'status': '等待外部支持'}], 'summary': '多为等备件'}
  assert overdue._parse_summary('不是 JSON') == {}
  assert overdue._parse_summary('{"rows":[],"总结":""}') == {}


def test_summarize_caps_samples_at_ten():
  """超过 10 条超时单：载荷只取前 10 单（`all` 已按时长降序）。"""
  import json
  nos = [f'T{i:02d}' for i in range(1, 13)]        # 12 单
  stats = _stats(nos)
  details = _details([{'ticketNo': n, 'fields': {'处置过程': f'处置{n}'}} for n in nos])
  with _fake_model(reply='总结：测试。') as calls:
    asyncio.run(overdue.summarize(stats, details))
  payload = json.loads(calls[0]['messages'][1]['content'])
  assert len(payload) == 10, len(payload)
  assert [s['工单编号'] for s in payload] == nos[:10], payload


def test_summarize_stratifies_across_bands():
  """9 条 >72h + 3 条 6-12h（共 12 条）：分段抽检覆盖各量级，3 条短时长全部入选。

  纯「取最长 10」会把 3 条短时长丢掉 2 条；分段轮流则各段都有人选。
  """
  import json
  long_nos = [f'L{i:02d}' for i in range(1, 10)]        # 9 条 >72h
  short_nos = ['S1', 'S2', 'S3']                        # 3 条 6-12h
  nos = long_nos + short_nos                            # `all` 按时长降序：长的在前
  minutes = [5000] * len(long_nos) + [480] * len(short_nos)
  stats = _stats(nos, minutes)
  details = _details([{'ticketNo': n, 'fields': {'处置过程': f'处置{n}'}} for n in nos])
  with _fake_model(reply='总结：测试。') as calls:
    asyncio.run(overdue.summarize(stats, details))
  got = [s['工单编号'] for s in json.loads(calls[0]['messages'][1]['content'])]
  assert len(got) == 10, len(got)
  assert all(s in got for s in short_nos), got           # 短时长段全部入选
  assert any(s in got for s in long_nos), got            # 长时长段也覆盖


def test_analyze_fail_open_on_model_error():
  stats = _stats([f'T{i}' for i in range(1, 11)])
  details = _details([
    {'ticketNo': f'T{i}', 'fields': {'受理人': '张三', '处置过程': f'处置{i}'}}
    for i in range(1, 11)])
  with _fake_model(exc=RuntimeError('上游超时')):
    out = asyncio.run(overdue.analyze(stats, details))
  assert out['summary'] == {} and out['available'] is True, out
  assert out['handlers']['rows'], out     # 接单人统计照出（确定性，不受模型影响）
  assert out['breakdown']['available'] is True, out   # 集中度/归类照出


def test_analyze_breakdown_fail_open():
  stats = _stats(['T1', 'T2', 'T3'])
  with mock.patch.object(overdue, 'build_breakdown', side_effect=RuntimeError('boom')):
    out = asyncio.run(overdue.analyze(stats, _details([])))
  assert out['breakdown'] == {'available': False} and out['available'] is True, out


def test_park_dept_merged_table():
  from service.scheduled_task.report.render import _park_dept_table
  rows = [
    {'park': '廊坊园区', 'overdue_n': 4, 'pct': 50.0, 'depts': [
      {'dept': 'A1分部', 'overdue_n': 2, 'pct': 25.0},
      {'dept': 'A2分部', 'overdue_n': 1, 'pct': 12.5},
      {'dept': 'A3分部', 'overdue_n': 1, 'pct': 12.5},
    ]},
    {'park': '佛山园区', 'overdue_n': 2, 'pct': 25.0, 'depts': [
      {'dept': 'A1分部', 'overdue_n': 2, 'pct': 25.0},
    ]},
  ]
  html = _park_dept_table(rows)
  assert '<th>园区</th>' in html and '<th>部门</th>' in html, html
  assert '<th>超时单数</th>' in html and '<th>占比</th>' in html, html
  assert '<td class="grp" rowspan="3">' in html, html
  assert '<td class="grp" rowspan="1">' in html, html
  assert 'grp-start' in html, html
  assert '合计 4 单（50.0%）' in html, html
  assert '　└' not in html and '└' not in html, html
  # 园区名在合并格里只出现一次（非每个部门行重复）
  body = html.split('<tbody>', 1)[1]
  assert body.count('廊坊园区') == 1 and body.count('佛山园区') == 1, body
  assert body.count('<td>A1分部</td>') == 2, body  # 两园区各一行
  assert body.count('<td>A2分部</td>') == 1, body


def test_park_dept_empty_depts_fallback():
  from service.scheduled_task.report.render import _park_dept_table
  html = _park_dept_table([
    {'park': '平湖园区', 'overdue_n': 1, 'pct': 100.0, 'depts': []},
  ])
  assert '<td class="grp" rowspan="1">' in html, html
  assert '<td>—</td><td>1</td><td>100.0%</td>' in html, html
  assert '合计 1 单（100.0%）' in html, html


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
