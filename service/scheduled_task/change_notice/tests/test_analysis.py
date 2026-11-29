"""六维分析自检（纯 assert、不连库、不调外部）：统计口径、分位样本数、缺数据降级
（`empty_fields` 命中且不出假数字）、上一周为空时环比不报错、无违规时改进项为空。"""

from datetime import datetime
from zoneinfo import ZoneInfo

from service.scheduled_task.change_notice import analysis, compliance

_TZ = ZoneInfo('Asia/Shanghai')


def _dt(hour, minute=0, day=20):
  return datetime(2026, 11, day, hour, minute, tzinfo=_TZ)


def _ts(dt):
  return int(dt.timestamp())


def _ev(**over):
  """默认一条「已配对、发过开始、有完成」的合规事件，按用例覆盖。"""
  base = {
    'park': '廊坊', 'dc': 'A1', 'type': '低风险变更', 'status': '已完成',
    'contact': '', 'contact_level': '', 'title': '测试变更',
    'planned_start': None, 'planned_end': None,
    'start_msg_time': None, 'end_msg_time': None,
    'actual_start': None, 'actual_end': None, 'has_start': True, 'has_end': True,
    'ticket_no': '', 'reason': '', 'scope': '', 'msg_time': None,
  }
  base.update(over)
  return base


def _compliant(**over):
  """一条完全合规的事件（准时发开始、完成通知与实际完成一致）。可用 over 覆盖字段。"""
  base = {
    'planned_start': _dt(10), 'start_msg_time': _ts(_dt(10)),
    'end_msg_time': _ts(_dt(12)), 'actual_end': _dt(12),
  }
  base.update(over)
  return _ev(**base)


def assert_equal(actual, expected, label):
  assert actual == expected, f'{label}: {actual!r} != {expected!r}'


def test_overview():
  """变更概况：总量 / 园区数 / 完成率 / 类型·状态分布 / 负责人工作量。"""
  events = [
    _compliant(park='廊坊', contact='张三', type='低风险变更', ticket_no='T1'),
    _compliant(park='平湖', contact='张三', type='中风险变更', ticket_no='T1'),
    _ev(park='廊坊', contact='李四', status='进行中', type='低风险变更',
        ticket_no='T2'),
  ]
  ov = analysis._overview(events)
  assert_equal(ov['total'], 3, '总量')
  assert_equal(ov['ticket_count'], 2, '通报涉及变更单按工单号去重（T1/T2）')
  assert_equal(ov['park_count'], 2, '园区数')
  assert_equal(ov['complete'], 2, '已完成 2')
  assert_equal(ov['complete_rate'], '66.7%', '完成率 2/3')
  by_status = {s['label']: s['count'] for s in ov['by_status']}
  assert_equal((by_status['已完成'], by_status['进行中'], by_status['已取消']),
               (2, 1, 0), '状态分布')
  by_type = {t['label']: t['count'] for t in ov['by_type']}
  assert_equal((by_type['低风险变更'], by_type['中风险变更']), (2, 1), '类型分布')
  contacts = {c['label']: c['count'] for c in ov['contact_top']}
  assert_equal(contacts['张三'], 2, '负责人工作量 张三 2')


def test_timing_percentiles():
  """通知时长分位：线性插值、样本数、分桶、跨日进行中计数。"""
  events = [
    # 通知时长 30 分钟（≤30 桶）
    _ev(start_msg_time=_ts(_dt(10)), end_msg_time=_ts(_dt(10, 30))),
    # 通知时长 90 分钟（1–2 小时桶）
    _ev(start_msg_time=_ts(_dt(10)), end_msg_time=_ts(_dt(11, 30))),
    # 进行中、无完成通知 → 不进时长样本，但计 open_now
    _ev(status='进行中', start_msg_time=_ts(_dt(10))),
  ]
  timing = analysis._timing(events, [], None)
  n = timing['notify']
  assert_equal(n['n'], 2, '有效样本 2（进行中无完成不计）')
  assert abs(n['p50'] - 60) < 1e-9, 'P50 = (30+90)/2 = 60'
  assert abs(n['p90'] - 84) < 1e-9, 'P90 线性插值 = 84'
  assert_equal(n['max'], 90, '最长 90 分钟')
  hist = {b['label']: b['count'] for b in timing['notify_hist']}
  assert_equal(hist['≤30 分钟'], 1, '30 分钟落 ≤30 桶')
  assert_equal(hist['1–2 小时'], 1, '90 分钟落 1–2 小时桶')
  assert_equal(timing['open_now'], 1, '进行中计数 1')


def test_start_delay_and_planned():
  """开始通知延迟分桶、计划时长分位。"""
  events = [
    # 计划 10:00、通知 10:20 → 迟到 20 分钟（15–30 桶）
    _ev(planned_start=_dt(10), start_msg_time=_ts(_dt(10, 20)),
        planned_end=_dt(12)),
    # 计划 9:00、通知 9:00 → 按时
    _ev(planned_start=_dt(9), start_msg_time=_ts(_dt(9)),
        planned_end=_dt(11)),
  ]
  timing = analysis._timing(events, [], None)
  delay = timing['start_delay']
  assert_equal(delay['sample'], 2, '可判定延迟样本 2')
  assert_equal(delay['late'], 1, '迟到 1')
  buckets = {b['label']: b['count'] for b in delay['buckets']}
  assert_equal(buckets['按时/提前'], 1, '按时 1')
  assert_equal(buckets['15–30 分钟'], 1, '迟到 20 分钟落 15–30 桶')
  assert_equal(timing['planned']['n'], 2, '计划时长样本 2')
  assert abs(timing['planned']['p50'] - 120) < 1e-9, '计划时长均为 120 分钟'


def test_empty_fields_no_false_numbers():
  """全缺数据：命中 empty_fields、分位为 None（不出假数字）、矩阵不崩。"""
  events = [_ev()]  # 只有 has_start，其它全空
  result = analysis.build_report(events)
  empty = set(result['meta']['empty'])
  for key in ('notify_duration', 'planned_duration', 'reason', 'scope', 'ticket_link'):
    assert key in empty, f'{key} 应命中 empty_fields'
  assert result['timing']['notify']['n'] == 0, '通知时长样本 0'
  assert result['timing']['notify']['p50'] is None, '无样本 P50 为 None（非 0）'
  assert result['timing']['planned']['p50'] is None, '无计划样本 P50 为 None'
  assert_equal(result['bottleneck']['reason']['sample'], 0, '原因样本 0')
  assert_equal(result['ticket_link']['available'], False, '工单关联不可用')


def test_wow_prev_empty():
  """上一周为空：不报错、has_prev 假、p50_delta 为 None、cur_total 已回填。"""
  events = [_compliant()]
  result = analysis.build_report(events, prev_events=[])
  wow = result['timing']['wow']
  assert_equal(wow['has_prev'], False, '无上一期')
  assert_equal(wow['prev_total'], 0, '上一期 0')
  assert_equal(wow['cur_total'], 1, '本期总量回填')
  assert wow['p50_delta'] is None, '无上一期 P50 → 差值 None（非 0）'


def test_wow_prev_data():
  """上一周有数据：prev_total 正确、P50 差值为真实变化量。"""
  cur = [_ev(start_msg_time=_ts(_dt(10)), end_msg_time=_ts(_dt(11)))]  # 60 分钟
  prev = [_ev(start_msg_time=_ts(_dt(10)), end_msg_time=_ts(_dt(10, 30)))]  # 30 分钟
  result = analysis.build_report(cur, prev_events=prev)
  wow = result['timing']['wow']
  assert_equal(wow['has_prev'], True, '有上一期')
  assert_equal(wow['prev_total'], 1, '上一期总量 1')
  assert abs(wow['cur_p50'] - 60) < 1e-9, '本期 P50 60'
  assert abs(wow['prev_p50'] - 30) < 1e-9, '上一期 P50 30'
  assert abs(wow['p50_delta'] - 30) < 1e-9, 'P50 差值 +30'


def test_scorecard():
  """综合评分：有上一期 → has_prev 真、各维在 0–100；无上一期 → has_prev 假、仅本期。"""
  cur = [
    _compliant(park='廊坊'),
    _ev(planned_start=_dt(10), start_msg_time=_ts(_dt(10, 30)),
        end_msg_time=_ts(_dt(12)), actual_end=_dt(12)),
  ]
  sc = analysis.build_report(cur, prev_events=[_compliant()])['scorecard']
  assert_equal(sc['has_prev'], True, '有上一期')
  assert len(sc['rows']) >= 3, '至少 3 个评分维度'
  assert_equal(len(sc['cur']), len(sc['rows']), 'cur 与 rows 等长')
  for row in sc['rows']:
    for key in ('本期', '上一期'):
      assert 0 <= float(row[key]) <= 100, f'分值越界: {row}'
    assert row['含义'], '每个维度带含义'

  sc2 = analysis.build_report(cur)['scorecard']
  assert_equal(sc2['has_prev'], False, '无上一期')
  assert_equal(len(sc2['cur']), 5, '五个评分维度')
  for v in sc2['cur']:
    assert 0 <= float(v) <= 100, f'无上一期分值越界: {v}'


def test_improvements_empty_when_clean():
  """全合规、无风险信号 → 改进项为空（不硬凑动作）。"""
  events = [_compliant(ticket_no='T1'), _compliant(park='平湖', ticket_no='T2')]
  result = analysis.build_report(events)
  assert_equal(result['improvements'], [], '无违规/风险 → 改进项为空')


def test_improvements_when_violation():
  """命中规则① → 生成带数据依据的改进项；标题/依据/动作齐全。"""
  # 计划 10:00、通知 10:30、宽限 0 → 迟到 30 分钟 → 规则① 不合规
  events = [_ev(planned_start=_dt(10), start_msg_time=_ts(_dt(10, 30)),
                end_msg_time=_ts(_dt(12)), actual_end=_dt(12), ticket_no='T1')]
  cfg = compliance.Cfg(late_grace_minutes=0)
  result = analysis.build_report(events, cfg=cfg)
  imps = result['improvements']
  assert len(imps) >= 1, '有违规 → 至少一条改进项'
  first = imps[0]
  assert '发送时间晚于计划开始' in first['title'], '改进项针对命中的规则'
  assert '1 次' in first['basis'], '依据带违规次数'
  assert first['action'], '有建议动作'


def test_risks():
  """风险维度：紧急变更、取消率、非工作时段、长期进行中。"""
  window = {'end': _dt(0, day=23)}
  events = [
    _compliant(type='临时新增紧急变更', park='廊坊'),
    _ev(status='已取消', type='低风险变更'),
    # 周六计划 → 非工作时段
    _compliant(planned_start=_dt(10, day=21), start_msg_time=_ts(_dt(10, day=21))),
    # 进行中、计划结束已过 → 长期进行中
    _ev(status='进行中', planned_end=_dt(10, day=18), type='低风险变更'),
    # 进行中、高风险、计划结束未过 → 高风险未完成
    _ev(status='进行中', type='高风险变更', planned_end=_dt(10, day=25)),
  ]
  risks = analysis._risks(events, window)
  assert_equal(risks['emergency']['count'], 1, '紧急变更 1')
  assert_equal(risks['cancel']['count'], 1, '取消 1')
  assert risks['off_hours']['count'] >= 1, '非工作时段 ≥1（周六）'
  assert_equal(risks['long_running_open']['count'], 1, '长期进行中 1')
  assert_equal(risks['high_risk_open']['count'], 1, '高风险未完成 1')


def test_ticket_link():
  """工单关联：覆盖率 = 命中/有工单号；专业/部门分布。"""
  events = [
    _compliant(ticket_no='T1'),
    _compliant(ticket_no='T2'),
    _compliant(ticket_no=''),  # 无工单号，不进分母
  ]
  meta = {'T1': {'specialty': '供配电', 'dept': 'A1'}}
  link = analysis._ticket_link(events, meta)
  assert_equal(link['with_ticket'], 2, '有工单号 2')
  assert_equal(link['hit'], 1, '命中 1')
  assert_equal(link['coverage'], '50.0%', '覆盖率 1/2')
  assert_equal(link['available'], True, '可用')
  assert_equal(link['by_specialty'][0]['label'], '供配电', '专业分布')


def test_prev_week_window():
  """上一周窗口 = 7 天、起点周一 00:00。"""
  win = analysis.prev_week_window()
  assert_equal((win['end_s'] - win['start_s']) // 86400, 7, '恰好 7 天')
  start = datetime.fromtimestamp(win['start_s'], _TZ)
  assert start.weekday() == 0 and (start.hour, start.minute) == (0, 0), '起点周一 00:00'


def main():
  test_overview()
  test_timing_percentiles()
  test_start_delay_and_planned()
  test_empty_fields_no_false_numbers()
  test_wow_prev_empty()
  test_wow_prev_data()
  test_scorecard()
  test_improvements_empty_when_clean()
  test_improvements_when_violation()
  test_risks()
  test_ticket_link()
  test_prev_week_window()
  print('变更合规周报六维分析自检通过')


if __name__ == '__main__':
  main()
