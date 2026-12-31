"""年度变更「紧急变更分析 / 高风险变更分析」自检（纯 assert，可直接跑）。

跑法：`python -m service.scheduled_task.report.tests.test_change_risk`

守住：紧急（modifyTypeV2=3）/ 高风险（ticketType=3）子集识别、按时边界（相等算按时、倒挂剔除）、
审批超时解析、未关闭与超期、高风险全量复核 8 项条件与未通过排序、文本字段统计、空输入降级、确定性。
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from service.scheduled_task.report.change_risk import analyze, is_high, is_urgent

_TZ = ZoneInfo('Asia/Shanghai')
_WIN = {'window': {'cur': ['2026-01-01', '2026-12-31'],
                   'prev': ['2025-01-01', '2025-12-31'], 'period': 'yearly'}}


def _ms(m, d, h=8, mi=0):
  return int(datetime(2026, m, d, h, mi, tzinfo=_TZ).timestamp() * 1000)


def _row(no, *, v2='1', lvl='1', sp='1', park='廊坊',
         start=None, end=None, es=None, ee=None, ct=None,
         stage='5', status='1', approve='', accept=''):
  return {
    'ticketNo': no, 'modifyTypeV2': v2, 'ticketType': lvl, 'specialty': sp,
    'companyName': park, 'projectName': f'项目{no}',
    'scheduledStartTime': str(start if start is not None else _ms(3, 1)),
    'scheduledEndTime': str(end if end is not None else _ms(3, 1, 10)),
    'executeStartTime': str(es if es is not None else _ms(3, 1)),
    'executeEndTime': str(ee if ee is not None else _ms(3, 1, 9)),
    'createTime': str(ct if ct is not None else _ms(2, 20)),
    'stage': stage, 'status': status,
    'checkBeginApprove': approve, 'checkEndApprove': accept,
  }


def _det(no, **fields):
  base = {'变更方案': '按MOP执行', '风险识别': '风险点说明', '风险控制措施': '控制措施',
          '回退方案': '异常即停止并回退', '变更原因': '客户上电', '执行内容': '已完成'}
  base.update(fields)
  return {'ticketNo': no, 'fields': base}


def test_subsets_and_ratios():
  rows = [
    _row('A', v2='3', lvl='3', sp='1'),
    _row('B', v2='3', lvl='1', sp='2'),
    _row('C', v2='1', lvl='3', sp='4'),
    _row('D', v2='2', lvl='2', sp='1'),
  ]
  cr = analyze(rows, [])
  assert cr['available'] and cr['total'] == 4
  u, h = cr['urgent'], cr['high']
  assert u['n'] == 2 and u['pct'] == 50, u
  assert h['n'] == 2 and h['pct'] == 50, h
  assert {r['name']: r['count'] for r in u['specialty']} == {'供配电': 1, '制冷': 1}
  assert {r['name']: r['count'] for r in h['types']} == {'计划型变更': 1, '紧急变更': 1}
  assert is_urgent(rows[0]) and is_high(rows[0]) and is_high(rows[2])


def test_on_time_boundaries_and_dirty_rows():
  rows = [
    _row('EQ', v2='3', end=_ms(3, 1, 10), ee=_ms(3, 1, 10)),      # 相等 → 按时
    _row('LATE', v2='3', end=_ms(3, 1, 10), ee=_ms(3, 1, 11)),    # 晚 1 小时 → 延迟
    _row('NONE', v2='3', ee=''),                                   # 未回填 → 不进分母
    _row('INV', v2='3', es=_ms(3, 1, 12), ee=_ms(3, 1, 9)),       # 倒挂 → 不进分母
  ]
  m = analyze(rows, [], _WIN)['urgent']['metrics']
  assert m['on_time_base'] == 2 and m['on_time_n'] == 1, m
  assert m['on_time_rate'] == 50 and m['late_n'] == 1, m
  assert m['actual_p50'] is not None, m


def test_approve_timeout_reject_open_overdue():
  rows = [
    _row('T', v2='3', approve="{'approveTime': 3600000, 'timeOut': True}"),
    _row('N', v2='3', approve="{'approveTime': 1800000, 'timeOut': False}"),
    _row('R', v2='3', stage='-1', status='2'),
    _row('O', v2='3', stage='2', end=_ms(12, 30, 10)),    # 未关闭且已过计划结束（窗口末 12-31）
    _row('OK', v2='3', stage='5', end=_ms(12, 30, 10)),   # 已关闭不算超期
  ]
  m = analyze(rows, [], _WIN)['urgent']['metrics']
  assert m['approve_timeout_n'] == 1 and m['approve_timeout_rate'] == 50, m
  assert m['reject_n'] == 1 and m['reject_rate'] == 20, m
  # 驳回单（stage=-1）同样算未关闭且已过计划结束时间
  assert m['open_n'] == 2 and m['overdue_open_n'] == 2, m
  assert m['closed_n'] == 3, m


def test_text_stats_and_std_ref():
  rows = [_row('A', v2='3'), _row('B', v2='3'), _row('C', v2='3')]
  det = [
    _det('A', 变更方案='按MOP执行' + '甲' * 20, 风险识别='风险'),
    _det('B', 变更方案='按标准操作流程执行', 风险识别=''),
    _det('C', 变更方案='普通方案', 回退方案=''),
  ]
  txt = analyze(rows, det)['urgent']['text']
  assert txt['with_detail'] == 3
  assert txt['std_ref_n'] == 2 and txt['std_ref_rate'] == 66.7, txt
  assert txt['fields']['风险识别'] == {'filled': 2, 'fill_rate': 66.7, 'chars_p50': 3.5}, \
    txt['fields']['风险识别']
  assert txt['fields']['变更方案']['chars_p50'] is not None
  assert txt['fields']['回退方案']['filled'] == 2


def test_urgent_reasons_verbatim_top():
  rows = [_row('A', v2='3'), _row('B', v2='3'), _row('C', v2='3')]
  det = [_det('A', 变更原因='  客户上电  需求 '), _det('B', 变更原因='客户上电 需求'),
         _det('C', 变更原因='')]
  u = analyze(rows, det)['urgent']
  assert u['reasons'] == [{'name': '客户上电 需求', 'count': 2, 'pct': 66.7}], u['reasons']
  assert u['reason_filled_n'] == 2


def test_high_scenes_and_full_review():
  ok_app = "{'approveTime': 600000, 'timeOut': False}"
  ok_acc = "{'approveTime': 600000, 'timeOut': False}"
  rows = [
    _row('H1', lvl='3', v2='3', sp='1', accept=ok_acc,
         approve="{'approveTime': 3600000, 'timeOut': True}"),       # 审批超时
    _row('H2', lvl='3', v2='1', sp='2', stage='2', accept=ok_acc, approve=ok_app),  # 未关闭
    _row('H3', lvl='3', v2='1', sp='4', ee=_ms(3, 1, 11), accept=ok_acc, approve=ok_app),  # 延迟
  ]
  det = [
    _det('H1', 风险识别=''),      # 缺风险评估
    _det('H2'),                   # 只有未关闭
    _det('H3', 变更方案=''),       # 缺变更方案
  ]
  h = analyze(rows, det)['high']
  items = {it['label']: it for it in h['review']['items']}
  assert items['风险评估已填写']['fail'] == 1, items
  assert items['变更方案已填写']['fail'] == 1, items
  assert items['审批未超时']['fail'] == 1 and items['审批未超时']['pass_rate'] == 66.7
  assert items['按时完成']['fail'] == 1, items
  assert items['已关闭']['fail'] == 1, items
  assert items['未驳回']['fail'] == 0, items
  assert items['已验收']['fail'] == 0, items
  assert set(h['review']) == {'items'}, h['review']
  scenes = {s['name']: s for s in h['scenes']}
  assert set(scenes) == {'供配电', '制冷', '智能化'}, scenes
  assert scenes['供配电']['count'] == 1 and scenes['供配电']['top_names'], scenes


def test_empty_and_determinism():
  empty = analyze([], [])
  assert empty['available'] is False and empty['urgent']['available'] is False
  rows = [_row('A', v2='3', lvl='3')]
  det = [_det('A')]
  assert analyze(rows, det, _WIN) == analyze(rows, det, _WIN)


def test_personnel_level_match():
  from service.scheduled_task.report.change_risk import analyze, match_person_level, split_names
  assert split_names('张三；李四、张三 , 王五') == ['张三', '李四', '王五']
  lm = {('张三', '廊坊'): '初级', ('李四', '廊坊'): '中级', ('王五', '廊坊'): '高级'}
  assert match_person_level(['张三', '李四'], lm, '廊坊') == '符合'
  assert match_person_level(['张三'], lm, '廊坊') == '不符合'
  assert match_person_level(['赵六'], lm, '廊坊') == '无法判定'
  assert match_person_level([], lm) == '未注明'
  rows = [_row('M1', lvl='2'), _row('H1', lvl='3'), _row('H2', lvl='3'),
          _row('H3', lvl='3'), _row('L1', lvl='1')]
  det = [_det('M1', 实施人='张三'), _det('H1', 实施人='张三；李四'),
         _det('H2', 实施人='王五'), _det('H3')]
  p = analyze(rows, det, level_map=lm)['personnel']
  assert p['available'], p
  by = {b['name']: b for b in p['by_level']}
  assert by['中风险']['n'] == 1 and by['中风险']['不符合'] == 1, by
  assert by['高风险']['n'] == 3 and by['高风险']['符合'] == 2, by
  assert by['高风险']['未注明'] == 1 and by['高风险']['covered'] == 2, by
  assert by['高风险']['符合率'] == 100, by
  assert p['total']['n'] == 4 and p['total']['不符合'] == 1, p['total']
  issues = p['issues']
  assert len(issues) == 2 and issues[0]['ticketNo'] == 'M1', issues
  assert issues[0]['match'] == '不符合' and '张三（初级）' in issues[0]['people']
  assert issues[1]['match'] == '未注明' and issues[1]['people'] == '未填写', issues


def test_scope_and_time_caliber_consistent_with_stats():
  """统计期归属过滤 + 超期/按时口径与 change_compute 一致（2026-12-30 口径审计）。"""
  rows = [
    _row('IN1', v2='3', lvl='3'),                         # 期外（计划开始 2025-12-31）
    _row('IN2', v2='3', lvl='3', end=_ms(12, 31, 23)),    # 计划结束在统计期末当天：不算超期
    _row('IN3', v2='3', lvl='3', end=_ms(12, 30, 23), stage='1'),   # 期前结束且未关闭：超期
    _row('IN4', v2='3', lvl='3', start=_ms(5, 1), end=0, es=0, ee=0),  # 计划窗口无效：不进按时分母
    _row('IN5', v2='3', lvl='3', stage=None, end=_ms(12, 31, 23)),  # 阶段缺失按未关闭计
  ]
  rows[0]['scheduledStartTime'] = str(
    int(datetime(2025, 12, 31, 8, tzinfo=_TZ).timestamp() * 1000))
  res = analyze(rows, [], _WIN)
  assert res['total'] == 4, res['total']                # 期外 1 单被剔除
  rng = res['urgent']
  assert rng['n'] == 4, rng['n']
  assert rng['metrics']['on_time_base'] == 3, rng['metrics']   # IN4 计划窗口无效不计
  assert rng['metrics']['overdue_open_n'] == 1, rng['metrics']  # 仅 IN3（当天结束不算超期）
  assert rng['metrics']['open_n'] == 2, rng['metrics']  # IN3 + IN5（stage=None）；IN2/IN4 关闭
  # 审批解析与 common._parse_accept 一致：timeOut 非 bool 不算标记、approveTime=0 不算有效时长
  rows2 = [_row('T1', v2='3', approve="{'approveTime': 60000, 'timeOut': True}"),
           _row('T2', v2='3', approve="{'approveTime': 0, 'timeOut': True}"),
           _row('T3', v2='3', approve="{'approveTime': 60000, 'timeOut': 'true'}")]
  m = analyze(rows2, [], _WIN)['urgent']['metrics']
  assert m['approve_timeout_n'] == 2 and m['approve_timeout_rate'] == 100, m
  assert m['approve_p50'] == 1.0, m                    # 仅 T1（60000ms=1min）计入时长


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
