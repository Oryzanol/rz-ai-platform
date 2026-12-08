"""变更预报自检（纯 assert、不联网不连库）：
明天/未来 N 天窗口边界（跨月/跨年）、日期锚定、本地过滤（stage 2/7 + 窗口交集）、
园区映射降级（档案不可用 → companyName）、分组结构与 0 条空结构、
推送子集过滤（filter_window）、飞书卡片渲染。"""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

from service.scheduled_task.change_forecast import config, render, service

_TZ = ZoneInfo('Asia/Shanghai')


def assert_equal(a, b, msg=''):
  assert a == b, f'{msg}：期望 {b!r}，实际 {a!r}'


def assert_true(cond, msg=''):
  assert cond, msg


def _ms(dt: datetime) -> int:
  return int(dt.timestamp() * 1000)


def _it(day: int, hour: int) -> datetime:
  return datetime(2026, 11, day, hour, 0, tzinfo=_TZ)


def test_tomorrow_window():
  win = service.tomorrow_window(now=datetime(2026, 11, 26, 14, 0, tzinfo=_TZ))
  assert_equal(win['date'], '2026-11-27')
  assert_equal(win['start_iso'], '2026-11-27 00:00:00')
  assert_equal(win['end_iso'], '2026-11-27 23:59:59')

  # 跨月
  win = service.tomorrow_window(now=datetime(2026, 11, 30, 23, 0, tzinfo=_TZ))
  assert_equal(win['date'], '2026-12-01')

  # 跨年
  win = service.tomorrow_window(now=datetime(2026, 12, 31, 8, 0, tzinfo=_TZ))
  assert_equal(win['date'], '2027-01-01')
  assert_equal(win['start_iso'], '2027-01-01 00:00:00')


def test_forecast_window():
  win = service.forecast_window(now=datetime(2026, 11, 26, 14, 0, tzinfo=_TZ), days=7)
  assert_equal(win['date'], '2026-11-26')
  assert_equal(win['start_date'], '2026-11-26')
  assert_equal(win['end_date'], '2026-12-02')
  assert_equal(win['label'], '2026-11-26 ~ 2026-12-02')
  assert_equal(win['days'], 7)
  assert_equal(win['start_iso'], '2026-11-26 00:00:00')
  assert_equal(win['end_iso'], '2026-12-02 23:59:59')

  # 跨月
  win = service.forecast_window(now=datetime(2026, 11, 30, 23, 0, tzinfo=_TZ), days=7)
  assert_equal(win['start_date'], '2026-11-30')
  assert_equal(win['end_date'], '2026-12-06')

  # 跨年
  win = service.forecast_window(now=datetime(2026, 12, 31, 8, 0, tzinfo=_TZ), days=7)
  assert_equal(win['start_date'], '2026-12-31')
  assert_equal(win['end_date'], '2027-01-06')

  # days=1：仅今天
  win = service.forecast_window(now=datetime(2026, 11, 26, 14, 0, tzinfo=_TZ), days=1)
  assert_equal(win['start_date'], '2026-11-26')
  assert_equal(win['end_date'], '2026-11-26')
  assert_equal(win['days'], 1)


def test_anchor_now():
  dt = service.anchor_now('2026-11-26')
  assert_true(dt is not None, '合法日期应解析')
  assert_equal(dt.strftime('%Y-%m-%d %H:%M'), '2026-11-26 12:00')
  assert_equal(dt.hour, 12)
  assert_true(service.anchor_now('') is None, '空串应为 None')
  assert_true(service.anchor_now('bad') is None, '非法应为 None')
  assert_true(service.anchor_now('2026-13-01') is None, '越界月份应为 None')


def test_overlaps():
  win = service.tomorrow_window(now=datetime(2026, 11, 26, 14, 0, tzinfo=_TZ))

  # 明天开始
  assert_true(service._overlaps(_it(27, 9), _it(27, 12), win), '明天开始应命中')
  # 跨过明天持续中（今晚->明晨）
  assert_true(service._overlaps(_it(26, 22), _it(27, 3), win), '跨天应命中')
  # 明天结束（昨晚->明晨）
  assert_true(service._overlaps(_it(26, 20), _it(27, 1), win), '明天结束应命中')
  # 全部在明天之前
  assert_true(not service._overlaps(_it(25, 1), _it(25, 5), win), '过去不应命中')
  # 全部在明天之后
  assert_true(not service._overlaps(_it(28, 1), _it(28, 5), win), '未来不应命中')
  # 结束缺失：开始落在明天内 → 命中
  assert_true(service._overlaps(_it(27, 10), None, win), '结束缺失+开始落在明天应命中')
  # 结束缺失：开始在今天 → 不命中
  assert_true(not service._overlaps(_it(26, 10), None, win), '结束缺失+开始在今天不应命中')
  # 开始缺失 → 不命中
  assert_true(not service._overlaps(None, _it(27, 5), win), '开始缺失不应命中')


def test_to_dt_fmt_and_labels():
  assert_equal(service._fmt(_ms(_it(27, 10))), '2026-11-27 10:00')
  assert_equal(service._fmt(0), '')             # 0 = 未填
  assert_equal(service._fmt(None), '')
  assert_equal(service._label(service._STAGE_LABEL, 2), '实施期')
  assert_equal(service._label(service._STAGE_LABEL, 99), '未标注')
  assert_equal(service._change_type({'modifyTypeV2': 1}), '计划型变更')
  assert_equal(service._change_type({'modifyType': 3}), '紧急变更')
  assert_equal(service._change_type({}), '未标注')


def _run_collect(records, truncated=False, parks_map=None, raises=False, days=None):
  async def fake_fetch(capability_id, params, user_id=None, max_rows=None):
    return records, truncated

  async def fake_parks():
    if raises:
      raise RuntimeError('档案不可用')
    return parks_map

  orig_fetch = service.fetch_all_pages
  import service.scheduled_task.report.alarm_link as alarm_link
  orig_parks = alarm_link._company_parks
  service.fetch_all_pages = fake_fetch
  alarm_link._company_parks = fake_parks
  try:
    return asyncio.run(
      service.collect(now=datetime(2026, 11, 26, 14, 0, tzinfo=_TZ), days=days))
  finally:
    service.fetch_all_pages = orig_fetch
    alarm_link._company_parks = orig_parks


def test_collect_grouping():
  records = [
    {'ticketNo': 'T-A', 'projectName': '冷塔维护', 'stage': 2, 'companyName': '润泽科技发展有限公司',
     'dcName': 'A1', 'modifyTypeV2': 1, 'specialty': 2, 'ticketType': 3,
     'scheduledStartTime': _ms(_it(27, 9)), 'scheduledEndTime': _ms(_it(27, 12))},
    {'ticketNo': 'T-B', 'projectName': 'UPS 更换', 'stage': 7, 'companyName': '润泽科技发展有限公司',
     'dcName': 'A1', 'modifyType': 2, 'specialty': 1,
     'scheduledStartTime': _ms(_it(26, 22)), 'scheduledEndTime': _ms(_it(27, 3))},
    {'ticketNo': 'T-C', 'projectName': '验收中', 'stage': 3, 'companyName': '润泽科技发展有限公司',
     'dcName': 'A1', 'scheduledStartTime': _ms(_it(27, 9)), 'scheduledEndTime': _ms(_it(27, 12))},
    {'ticketNo': 'T-D', 'projectName': '后天', 'stage': 2, 'companyName': '润泽科技发展有限公司',
     'dcName': 'A1', 'scheduledStartTime': _ms(_it(28, 9)), 'scheduledEndTime': _ms(_it(28, 12))},
  ]
  payload = _run_collect(records, parks_map={'润泽科技发展有限公司': '廊坊园区'})
  assert_equal(payload['date'], '2026-11-26', 'date = 窗口起始日')
  assert_equal(payload['start_date'], '2026-11-26')
  assert_equal(payload['end_date'], '2026-12-02')
  assert_equal(payload['label'], '2026-11-26 ~ 2026-12-02')
  assert_equal(payload['days'], 7)
  assert_equal(payload['total'], 3, '只留 stage 2/7 且窗口命中（T-D 落在 7 天内）')
  assert_equal(len(payload['parks']), 1)
  park = payload['parks'][0]
  assert_equal(park['park'], '廊坊园区')
  assert_equal(park['total'], 3)
  assert_equal(park['dcs'][0]['dc'], 'A1')
  items = park['dcs'][0]['items']
  assert_equal(len(items), 3)
  assert_equal(items[0]['scheduledStart'], '2026-11-26 22:00', '按开始时间升序')
  assert_equal(items[0]['stage'], '等待期')
  assert_equal(items[0]['specialty'], '供配电')
  assert_equal(items[0]['level'], '未标注', 'ticketType 缺失 → 未标注')
  assert_equal(items[1]['level'], '高风险', 'ticketType=3 → 高风险')


def test_collect_days_one_only_today():
  """days=1 时窗口只含今天（11-26），明天的单应被剔除。"""
  records = [
    {'ticketNo': 'T-TODAY', 'stage': 2, 'companyName': '润泽科技发展有限公司', 'dcName': 'A1',
     'scheduledStartTime': _ms(_it(26, 14)), 'scheduledEndTime': _ms(_it(26, 18))},
    {'ticketNo': 'T-TOMORROW', 'stage': 2, 'companyName': '润泽科技发展有限公司', 'dcName': 'A1',
     'scheduledStartTime': _ms(_it(27, 9)), 'scheduledEndTime': _ms(_it(27, 12))},
  ]
  payload = _run_collect(records, parks_map={'润泽科技发展有限公司': '廊坊园区'}, days=1)
  assert_equal(payload['end_date'], '2026-11-26')
  assert_equal(payload['total'], 1)
  assert_equal(payload['parks'][0]['dcs'][0]['items'][0]['ticketNo'], 'T-TODAY')


def test_collect_park_degrade():
  records = [
    {'ticketNo': 'T-A', 'stage': 2, 'companyName': '某某公司', 'dcName': 'A2',
     'scheduledStartTime': _ms(_it(27, 9)), 'scheduledEndTime': _ms(_it(27, 12))},
  ]
  payload = _run_collect(records, parks_map=None, raises=True)
  assert_equal(payload['parks'][0]['park'], '某某公司', '档案不可用降级用 companyName')


def test_collect_empty():
  payload = _run_collect([], parks_map={})
  assert_equal(payload['total'], 0)
  assert_equal(payload['parks'], [])


def test_filter_window():
  """7 天快照按「明天」筛子集：只留 11-27 重叠项，重算总量/结构，丢空园区。"""
  payload = {
    'date': '2026-11-26', 'start_date': '2026-11-26', 'end_date': '2026-12-02',
    'label': '2026-11-26 ~ 2026-12-02', 'days': 7, 'generated_at': 'g',
    'total': 4, 'truncated': False,
    'parks': [
      {'park': '廊坊园区', 'total': 3, 'dcs': [
        {'dc': 'A1', 'total': 2, 'items': [
          {'ticketNo': 'X1', 'scheduledStart': '2026-11-26 22:00', 'scheduledEnd': '2026-11-27 03:00'},
          {'ticketNo': 'X2', 'scheduledStart': '2026-11-28 09:00', 'scheduledEnd': '2026-11-28 12:00'},
        ]},
        {'dc': 'A2', 'total': 1, 'items': [
          {'ticketNo': 'X3', 'scheduledStart': '2026-11-27 09:00', 'scheduledEnd': '2026-11-27 12:00'},
        ]},
      ]},
      {'park': '空园区', 'total': 1, 'dcs': [
        {'dc': 'B1', 'total': 1, 'items': [
          {'ticketNo': 'X4', 'scheduledStart': '2026-12-01 09:00', 'scheduledEnd': '2026-12-01 12:00'},
        ]},
      ]},
    ],
  }
  tomorrow = service.tomorrow_window(now=datetime(2026, 11, 26, 14, 0, tzinfo=_TZ))
  sub = service.filter_window(payload, tomorrow)
  assert_equal(sub['date'], '2026-11-27', '子集 date = 明天')
  assert_equal(sub['total'], 2, '只留与 11-27 重叠的项')
  assert_equal(len(sub['parks']), 1, '空园区被丢弃')
  park = sub['parks'][0]
  assert_equal(park['park'], '廊坊园区')
  assert_equal(park['total'], 2)
  dcs = park['dcs']
  assert_equal([d['dc'] for d in dcs], ['A1', 'A2'], '总量相同按 dc 名排序')
  assert_equal(dcs[0]['total'], 1)
  assert_equal(dcs[0]['items'][0]['ticketNo'], 'X1')


def test_dc_natural_order():
  """数据中心按自然序 A1<A2<A10<A18，不被单量降序打乱。"""
  payload = {
    'date': '2026-11-26', 'start_date': '2026-11-26', 'end_date': '2026-12-02',
    'label': '2026-11-26 ~ 2026-12-02', 'days': 7, 'generated_at': 'g',
    'total': 4, 'truncated': False,
    'parks': [
      {'park': '廊坊园区', 'total': 4, 'dcs': [
        {'dc': 'A18', 'total': 3, 'items': [
          {'ticketNo': 'X1', 'scheduledStart': '2026-11-27 09:00', 'scheduledEnd': '2026-11-27 12:00'},
          {'ticketNo': 'X2', 'scheduledStart': '2026-11-27 13:00', 'scheduledEnd': '2026-11-27 15:00'},
          {'ticketNo': 'X3', 'scheduledStart': '2026-11-27 16:00', 'scheduledEnd': '2026-11-27 18:00'},
        ]},
        {'dc': 'A2', 'total': 1, 'items': [
          {'ticketNo': 'X4', 'scheduledStart': '2026-11-27 09:00', 'scheduledEnd': '2026-11-27 12:00'},
        ]},
        {'dc': 'A10', 'total': 2, 'items': [
          {'ticketNo': 'X5', 'scheduledStart': '2026-11-27 09:00', 'scheduledEnd': '2026-11-27 12:00'},
          {'ticketNo': 'X6', 'scheduledStart': '2026-11-27 13:00', 'scheduledEnd': '2026-11-27 15:00'},
        ]},
        {'dc': 'A1', 'total': 1, 'items': [
          {'ticketNo': 'X7', 'scheduledStart': '2026-11-27 09:00', 'scheduledEnd': '2026-11-27 12:00'},
        ]},
      ]},
    ],
  }
  tomorrow = service.tomorrow_window(now=datetime(2026, 11, 26, 14, 0, tzinfo=_TZ))
  sub = service.filter_window(payload, tomorrow)
  dcs = sub['parks'][0]['dcs']
  assert_equal([d['dc'] for d in dcs], ['A1', 'A2', 'A10', 'A18'],
               '数据中心按自然序而非单量/字典序')


def test_render():
  block = {
    'park': '廊坊园区', 'total': 1,
    'dcs': [{'dc': 'A1', 'total': 1, 'items': [{
      'ticketNo': 'T-A', 'projectName': '冷塔维护', 'modifyType': '计划型变更',
      'stage': '实施期', 'specialty': '制冷',
      'scheduledStart': '2026-11-27 09:00', 'scheduledEnd': '2026-11-27 12:00',
    }]}],
  }
  text = render.park_markdown(block, '2026-11-27')
  assert_true('T-A' in text, '应含工单号')
  assert_true('A1' in text, '应含数据中心标题')
  assert_true('2026-11-27 09:00' in text, '应含计划窗口')

  empty = render.park_markdown({'park': '平湖园区', 'total': 0, 'dcs': []}, '2026-11-27')
  assert_true('明日无计划变更' in empty, '空园区应写无变更')

  summary = render.summary_text({'date': '2026-11-27', 'total': 0, 'parks': []})
  assert_true('明日无计划变更' in summary, '空摘要')


def test_push_chat_ids():
  """推送群列表：中英文逗号分隔、去空白、保序去重、去空；空串返回 []；单群兼容取首个。"""
  from config.settings import settings
  orig = getattr(settings, 'CHANGE_FORECAST_PUSH_CHAT_ID', None)
  try:
    settings.CHANGE_FORECAST_PUSH_CHAT_ID = 'a,b，c , a'
    assert_equal(config.push_chat_ids(), ['a', 'b', 'c'], '中英文逗号/去空/去重')
    assert_equal(config.push_chat_id(), 'a', '兼容取首个')

    settings.CHANGE_FORECAST_PUSH_CHAT_ID = ''
    assert_equal(config.push_chat_ids(), [], '空串应返回 []')
    assert_equal(config.push_chat_id(), '', '空串兼容取空串')

    settings.CHANGE_FORECAST_PUSH_CHAT_ID = 'oc_1,oc_2'
    assert_equal(config.push_chat_ids(), ['oc_1', 'oc_2'], '两群保序')
  finally:
    settings.CHANGE_FORECAST_PUSH_CHAT_ID = orig if orig is not None else ''


def main():
  test_tomorrow_window()
  test_forecast_window()
  test_anchor_now()
  test_overlaps()
  test_to_dt_fmt_and_labels()
  test_collect_grouping()
  test_collect_days_one_only_today()
  test_collect_park_degrade()
  test_collect_empty()
  test_filter_window()
  test_dc_natural_order()
  test_render()
  test_push_chat_ids()
  print('变更预报自检通过')


if __name__ == '__main__':
  main()
