"""变更通知合规判定自检（纯 assert、不连库）：三条规则的边界、无法判定、合规率、
0 事件降级、规则表可扩展、周报窗口/归属口径。"""

from datetime import datetime
from zoneinfo import ZoneInfo

from service.scheduled_task.change_notice import compliance, weekly_report

_TZ = ZoneInfo('Asia/Shanghai')


def _dt(hour, minute=0, day=20):
  return datetime(2026, 11, day, hour, minute, tzinfo=_TZ)


def _ts(dt):
  return int(dt.timestamp())


def _ev(**over):
  """默认一条「发过开始、有完成」的正常事件，按用例覆盖。"""
  base = {
    'park': '廊坊', 'planned_start': None, 'start_msg_time': None,
    'has_start': True, 'end_msg_time': None, 'actual_end': None, 'has_end': True,
  }
  base.update(over)
  return base


def assert_equal(actual, expected, label):
  assert actual == expected, f'{label}: {actual!r} != {expected!r}'


def test_late_start():
  """① 开始通知晚于计划开始：差值超过宽限才不合规，相等算合规。"""
  rule = compliance.RULES[0]
  assert_equal(rule.key, 'late_start_notice', '规则① key')

  # 宽限 5 分钟：准时 / 恰好 5 分 / 第 6 分
  cfg = compliance.Cfg(late_grace_minutes=5)
  assert_equal(rule.fn(_ev(planned_start=_dt(10), start_msg_time=_ts(_dt(10))), cfg),
               (True, ''), '准时合规')
  assert_equal(rule.fn(_ev(planned_start=_dt(10), start_msg_time=_ts(_dt(10, 5))), cfg)[0],
               True, '恰好等于宽限 → 合规')
  late = rule.fn(_ev(planned_start=_dt(10), start_msg_time=_ts(_dt(10, 6))), cfg)
  assert_equal(late[0], False, '超出宽限 → 不合规')
  assert '晚于计划开始' in late[1], '明细写明晚发'

  # 缺计划开始或开始通知时刻 → 无法判定（不臆造）
  assert_equal(rule.fn(_ev(planned_start=None, start_msg_time=1), cfg)[0], None,
               '缺计划开始 → 无法判定')
  assert_equal(rule.fn(_ev(planned_start=_dt(10), start_msg_time=None), cfg)[0], None,
               '缺开始通知 → 无法判定')


def test_missing_start():
  """② 当日未发送开始：has_start 为假即不合规（恒可判定）。"""
  rule = compliance.RULES[1]
  assert_equal(rule.key, 'missing_start_notice', '规则② key')
  cfg = compliance.Cfg()
  assert_equal(rule.fn(_ev(has_start=True), cfg)[0], True, '有开始 → 合规')
  miss = rule.fn(_ev(has_start=False), cfg)
  assert_equal(miss[0], False, '缺开始 → 不合规')
  assert '未发送变更开始通知' in miss[1], '明细写明缺开始'


def test_end_notice():
  """③ 当日 19:00 前未发送结束通知：未结束/进行中也判不合规，19:00 整点算合规。"""
  rule = compliance.RULES[2]
  assert_equal(rule.key, 'end_notice_missing_or_late', '规则③ key')
  cfg = compliance.Cfg()

  # 未结束（has_end=False）→ 不合规（当天开始变更却没发结束）
  miss = rule.fn(_ev(has_end=False, start_msg_time=_ts(_dt(10))), cfg)
  assert_equal(miss[0], False, '未结束 → 不合规')
  assert '未发送变更结束通知' in miss[1], '明细写明缺结束通知'

  # 锚点＝开始通知当天 10:00；结束通知 18:00 早于 19:00 → 合规
  assert_equal(rule.fn(_ev(start_msg_time=_ts(_dt(10)), end_msg_time=_ts(_dt(18))),
                       cfg)[0], True, '18:00 结束 → 合规')
  # 恰好 19:00 整点发送 → 合规（相等算合规）
  assert_equal(rule.fn(_ev(start_msg_time=_ts(_dt(10)), end_msg_time=_ts(_dt(19))),
                       cfg)[0], True, '恰好 19:00 → 合规')
  # 19:30 晚于 19:00 → 不合规
  late = rule.fn(_ev(start_msg_time=_ts(_dt(10)), end_msg_time=_ts(_dt(19, 30))), cfg)
  assert_equal(late[0], False, '19:30 结束 → 不合规')
  assert '晚于当日 19:00' in late[1], '明细写明晚于 19:00'

  # 无开始通知时回退计划开始作锚点：计划 10:00、结束 18:00 → 合规
  assert_equal(rule.fn(_ev(planned_start=_dt(10), end_msg_time=_ts(_dt(18))), cfg)[0],
               True, '回退计划开始作锚点 → 合规')

  # 有结束标记但缺完成通知时刻 → 无法判定
  assert_equal(rule.fn(_ev(start_msg_time=_ts(_dt(10)), end_msg_time=None), cfg)[0], None,
               '缺完成通知时刻 → 无法判定')
  # 无任何开始锚点 → 无法确定当日 19:00 边界
  assert_equal(rule.fn(_ev(planned_start=None, start_msg_time=None,
                           actual_start=None, end_msg_time=_ts(_dt(18))), cfg)[0], None,
               '缺开始锚点 → 无法判定')


def test_evaluate_empty():
  """0 事件：total 0、合规率 None、规则清单完整且全 0、无明细。"""
  result = compliance.evaluate_events([])
  assert_equal(result['total'], 0, '0 事件')
  assert_equal(result['compliance_rate'], None, '合规率 None（分母为 0）')
  assert_equal(result['compliant_events'], 0, '合规事件 0')
  assert_equal(result['detail_rows'], [], '无明细')
  assert_equal(len(result['rules']), len(compliance.RULES), '规则条数与 RULES 一致')
  for slot in result['rules']:
    assert_equal((slot['violations'], slot['undetermined'], slot['compliant']),
                 (0, 0, 0), f'{slot["key"]} 全 0')


def test_evaluate_stats():
  """逐事件跑全部规则 → 统计 + 合规率 + 园区分布 + 明细条数。"""
  cfg = compliance.Cfg(late_grace_minutes=0)
  events = [
    # 事件1：晚发（计划 10:00 / 开始 10:30）→ 仅规则① 不合规；结束 12:00 早于 19:00 合规
    _ev(park='廊坊', planned_start=_dt(10), start_msg_time=_ts(_dt(10, 30)),
        end_msg_time=_ts(_dt(12)), actual_end=_dt(11)),
    # 事件2：缺开始、无任何开始锚点 → 规则② 不合规；①③ 均无法判定
    _ev(park='平湖', has_start=False, end_msg_time=_ts(_dt(9)), actual_end=_dt(9)),
    # 事件3：完全合规
    _ev(park='廊坊', planned_start=_dt(10), start_msg_time=_ts(_dt(10)),
        end_msg_time=_ts(_dt(12)), actual_end=_dt(12)),
  ]
  result = compliance.evaluate_events(events, cfg)
  assert_equal(result['total'], 3, '总事件数')
  assert_equal(result['compliant_events'], 1, '仅事件3合规')
  assert abs(result['compliance_rate'] - 1 / 3) < 1e-9, '合规率 = 1/3'

  rules = {r['key']: r for r in result['rules']}
  assert_equal(rules['late_start_notice']['violations'], 1, '规则① 违规 1（事件1）')
  assert_equal(rules['late_start_notice']['compliant'], 1, '规则① 合规 1（事件3）')
  assert_equal(rules['late_start_notice']['undetermined'], 1, '规则① 无法判定 1（事件2）')
  assert_equal(rules['missing_start_notice']['violations'], 1, '规则② 违规 1（事件2）')
  assert_equal(rules['end_notice_missing_or_late']['violations'], 0,
               '规则③ 违规 0（事件1/3 结束早于 19:00 合规，事件2 无法判定）')

  # 详情：事件1 命中规则① + 事件2 命中规则② = 2 行
  assert_equal(len(result['detail_rows']), 2, '不合规明细行数')
  assert all({'园区', '数据中心', '工单号', '维护事项', '规则', '明细',
              '计划开始', '实际结束', '消息时间'} <= set(row) for row in result['detail_rows']), \
    '明细行列齐全'

  # 园区分布按总量降序
  parks = [p['park'] for p in result['by_park']]
  assert_equal(parks[0], '廊坊', '园区按总量降序（廊坊 2 > 平湖 1）')
  by_park = {p['park']: p for p in result['by_park']}
  assert_equal((by_park['廊坊']['compliant'], by_park['廊坊']['violation']), (1, 1),
               '廊坊 合规1/不合规1')


def test_rule_table_extensible():
  """规则表是唯一扩展点：key 唯一、标题非空、evaluate 按 RULES 全量跑。"""
  keys = [r.key for r in compliance.RULES]
  assert_equal(len(keys), len(set(keys)), '规则 key 唯一')
  assert all(r.title for r in compliance.RULES), '每条规则都有标题'
  # 临时追加一条“永远合规”的规则 → 统计里自动多出这一项（零代码改动验证）
  extra = compliance.Rule('__demo__', '示例规则', lambda ev, cfg: (True, ''))
  original = compliance.RULES
  compliance.RULES = original + (extra,)
  try:
    result = compliance.evaluate_events([_ev()])
    assert '__demo__' in {r['key'] for r in result['rules']}, '追加规则自动进入汇总'
  finally:
    compliance.RULES = original


def test_week_window():
  """周报窗口 = 上一个完整自然周（7 天）。"""
  win = weekly_report.week_window()
  assert_equal((win['end_s'] - win['start_s']) // 86400, 7, '恰好 7 天')
  # 起点是周一 00:00 Asia/Shanghai
  start = datetime.fromtimestamp(win['start_s'], _TZ)
  assert start.weekday() == 0 and (start.hour, start.minute) == (0, 0), '起点周一 00:00'


def test_attribution_ts():
  """事件归属时刻优先级：完成通知 > 开始通知 > 消息时间。"""
  assert_equal(weekly_report._attribution_ts(
    {'end_msg_time': 300, 'start_msg_time': 200, 'msg_time': 100}), 300, '完成通知优先')
  assert_equal(weekly_report._attribution_ts(
    {'end_msg_time': None, 'start_msg_time': 200, 'msg_time': 100}), 200, '退开始通知')
  assert_equal(weekly_report._attribution_ts({'msg_time': 100}), 100, '再退消息时间')
  assert_equal(weekly_report._attribution_ts({}), 0, '全空 → 0')


def main():
  test_late_start()
  test_missing_start()
  test_end_notice()
  test_evaluate_empty()
  test_evaluate_stats()
  test_rule_table_extensible()
  test_week_window()
  test_attribution_ts()
  print('变更通知合规判定自检通过')


if __name__ == '__main__':
  main()
