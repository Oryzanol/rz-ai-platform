"""设备维度变更分析与重复变更治理自检（纯 assert，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_change_device`
"""

from service.scheduled_task.report.change_device import analyze, device_type_of


def _row(no, name, dc='A1分部', *, lvl='1', v2='1', end=10, ee=9, approve=''):
  def ms(m, d, h):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return str(int(datetime(2026, m, d, h, tzinfo=ZoneInfo('Asia/Shanghai'))
                   .timestamp() * 1000))
  return {
    'ticketNo': no, 'projectName': name, 'dc': dc, 'ticketType': lvl, 'modifyTypeV2': v2,
    'scheduledStartTime': ms(3, 1, 8), 'scheduledEndTime': ms(3, 1, end),
    'executeStartTime': ms(3, 1, 8), 'executeEndTime': ms(3, 1, ee),
    'checkBeginApprove': approve,
  }


def test_device_type_rules_first_hit():
  assert device_type_of('A11低压进线柜电压继电器上下限电压修改') == '低压柜/配电柜'
  assert device_type_of('UPS季度维护') == 'UPS/电池'
  assert device_type_of('消防应急照明和疏散指示系统季度维护') == '消防'
  assert device_type_of('503机房机柜加电') == '机柜'
  assert device_type_of('冷却塔月度维护') == '冷却塔/冷源'
  assert device_type_of('某奇怪的项目Q') == '其他'
  assert device_type_of('') == '未标注'


def test_types_distribution_and_metrics():
  rows = [
    _row('A', 'A11低压进线柜定值修改', lvl='3', v2='3'),
    _row('B', '低压柜月度维护', lvl='1', v2='1'),
    _row('C', 'UPS季度维护', lvl='1', v2='1'),
    _row('D', '某奇怪的项目Q', lvl='1', v2='1'),
  ]
  dd = analyze(rows)
  assert dd['available'] and dd['total'] == 4
  t = {x['name']: x for x in dd['types']}
  assert t['低压柜/配电柜']['count'] == 2 and t['低压柜/配电柜']['high_n'] == 1
  assert t['低压柜/配电柜']['urgent_n'] == 1 and t['低压柜/配电柜']['high_rate'] == 50
  assert t['UPS/电池']['count'] == 1 and t['其他']['count'] == 1
  assert '未标注' not in t
  # 系统层不含「其他」类
  keys = [s['key'] for s in dd['systems']]
  assert 'A1分部｜低压柜/配电柜' in keys and all('其他' not in k for k in keys)


def test_repeat_systems_and_non_routine():
  rows = []
  # 同一部门+消防，改造类 3 次 → 非例行重复系统
  for i in range(3):
    rows.append(_row(f'F{i}', '消防报警系统改造', dc='A1分部'))
  # 同一部门+冷却塔，月度维护 4 次 → 重复系统但非例行 0
  for i in range(4):
    rows.append(_row(f'C{i}', '冷却塔月度维护', dc='A2分部'))
  dd = analyze(rows)
  rp = dd['repeat']
  assert rp['unique_sys'] == 2 and rp['repeat3_n'] == 2, rp
  assert rp['repeat3_rows'] == 7, rp
  assert rp['nr3_n'] == 1 and rp['nr3_nr_rows'] == 3, rp
  assert rp['nr_list'][0]['key'] == 'A1分部｜消防' and rp['nr_list'][0]['nr_n'] == 3
  assert dd['advice'], dd['advice']


def test_on_time_and_approve_timeout_basic():
  ok = "{'approveTime': 600000, 'timeOut': False}"
  to = "{'approveTime': 3600000, 'timeOut': True}"
  rows = [_row('X', 'UPS维护', end=10, ee=10, approve=ok),
          _row('Y', 'UPS维护', end=10, ee=11, approve=to)]
  t = {x['name']: x for x in analyze(rows)['types']}['UPS/电池']
  assert t['on_time_rate'] == 50 and t['approve_timeout_rate'] == 50, t


def test_empty_and_determinism():
  e = analyze([])
  assert e['available'] is False and e['types'] == [] and e['advice'] == []
  rows = [_row('A', 'UPS季度维护'), _row('B', '低压柜改造')]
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
