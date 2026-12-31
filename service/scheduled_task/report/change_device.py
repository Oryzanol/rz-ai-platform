"""年度变更「设备维度变更分析与重复变更治理」（纯标准库、确定性、0 LLM）。

口径（2026-12-30）：
- 变更单**没有唯一资产编号**（也没有与设备台账/告警/故障/工单/采购的关联键），因此只做
  **设备类型层**（按变更名称关键词归类）与 **设备/系统层**（部门/楼宇 × 设备类型 近似）两层；
  单台资产级重复、变更前后告警/工单/故障关联、设备老化/质保/维修成本 无法统计，报告不做推断。
- 设备类型规则表（`DEVICE_TYPE_RULES`）是内部统计逻辑，报告只展示类别含义。
- 重复变更：同一「部门｜设备类型」年内变更 ≥3 次记为重复系统；再单独看**非例行类**
  （扩容改造 / 配置调整 / 故障处置 / 安全消防类非例行变更）≥3 次的系统（疑似重复变更，需按唯一设备和根因核查）。
"""

from collections import Counter, defaultdict

from service.scheduled_task.report import change_topics
from service.scheduled_task.report.change_risk import _on_time, _parse_accept
from service.scheduled_task.report.common import _pct, filter_window_rows

DEVICE_TYPE_RULES = (
  ('消防', ('消防', '灭火', '消火栓', '火灾', '喷淋', '烟感', '排烟', '防烟', '可燃气体',
          '报警控制器')),
  ('低压柜/配电柜', ('低压柜', '低压受总', '低压进线', '低压母联', '配电柜', '抽屉柜', '列头柜',
                'pdu', '配电箱', '动力柜', '动力配电', '弱电配电', '防雷')),
  ('中压柜/变压器', ('中压柜', '高压柜', '变压器', '10kv', '110kv', '变电站', '母分', '开关柜',
                '综保')),
  ('UPS/电池', ('ups', '蓄电池', '电池', 'eps', '直流屏', '直流')),
  ('柴发', ('柴发', '柴油发电', '发电机', '输油', '储油')),
  ('冷却塔/冷源', ('冷却塔', '冷机', '冷水机组', '冷源', '冷冻', '冷却泵', '冷却水', '蓄冷',
              '制冷单元', '二次泵', '循环泵', 'cdu', '超滤', '补水系统', '蓄水池', 'xdu')),
  ('水泵/水处理', ('水泵', '补水泵', '水处理', '软化水', '纯水箱', '水质', '加药', '水系统',
              '管道及阀门')),
  ('精密空调/末端', ('精密空调', '空调', '风墙', '恒湿机', 'crac', 'crah', '冷板', '液冷', '末端',
               '新风')),
  ('动环/监控', ('动环', 'dcim', 'bms', '监控', '平台', 'ba', '楼控', '漏水绳', '温湿度')),
  ('安防/网络', ('门禁', '摄像头', '视频', 'cctv', '网络', '交换机', '链路', '光纤', '无线', 'ap')),
  ('机柜', ('机柜加电', '机柜下电', '机柜上电', '机柜', '上架')),
  ('照明/其他', ('照明', '疏散', '灯具')),
)
DEVICE_TYPE_MEANINGS = {
  '消防': '消防报警、灭火、防排烟、应急照明等消防设备设施',
  '低压柜/配电柜': '低压柜、列头柜、PDU、配电箱、动力柜等低压配电设备',
  '中压柜/变压器': '中压/高压开关柜、变压器、变电站、综保等中压设备',
  'UPS/电池': 'UPS、蓄电池、EPS、直流屏等不间断电源设备',
  '柴发': '柴油发电机、输油储油系统等后备电源设备',
  '冷却塔/冷源': '冷却塔、冷水机组、冷却泵、蓄冷、制冷单元、CDU 等冷源设备',
  '水泵/水处理': '水泵、补水、水处理、水质、加药、管路阀门等水系统设备',
  '精密空调/末端': '精密空调、风墙、恒湿机、液冷末端、新风等末端空调设备',
  '动环/监控': '动环监控平台、DCIM、BMS、BA、楼控、漏水绳、温湿度等监控设备',
  '安防/网络': '门禁、视频监控、网络交换机、链路、光纤等安防与网络设备',
  '机柜': '机柜上下电、上架等机柜侧操作',
  '照明/其他': '照明、疏散指示、灯具等',
  '其他': '不属于上述设备类型的变更',
  '未标注': '变更名称为空',
}
_NON_ROUTINE = ('扩容改造', '配置调整', '故障处置', '安全消防')
_REPEAT_MIN = 3
_TOP_SYS = 15
_TOP_NR = 12


def device_type_of(name) -> str:
  text = str(name or '').strip()
  if not text:
    return '未标注'
  low = text.lower()
  for label, keywords in DEVICE_TYPE_RULES:
    for kw in keywords:
      if kw in low:
        return label
  return '其他'


def _dept_of(row: dict) -> str:
  return str(row.get('dc') or '').strip() or '未标注'


def _is_high(row: dict) -> bool:
  try:
    return int(str(row.get('ticketType')).strip()) == 3
  except (TypeError, ValueError):
    return False


def _is_urgent(row: dict) -> bool:
  try:
    return int(str(row.get('modifyTypeV2')).strip()) == 3
  except (TypeError, ValueError):
    return False


def _approve_timeout(row: dict):
  # 与 change_compute._approve_block 同口径（timeOut 标记）
  return _parse_accept(row.get('checkBeginApprove'))[1]


def _top_names(names: Counter, n: int = 2) -> list[dict]:
  return [{'name': k, 'count': int(v)} for k, v in names.most_common(n)]


def analyze(list_rows, stats: dict | None = None) -> dict:
  rows = filter_window_rows(list_rows, stats)
  total = len(rows)
  if not total:
    return {'available': False, 'total': 0, 'types': [], 'systems': [],
            'repeat': {}, 'advice': []}

  type_rows = defaultdict(list)
  for r in rows:
    type_rows[device_type_of(r.get('projectName'))].append(r)

  types = []
  for name, rs in type_rows.items():
    n = len(rs)
    highs = sum(1 for r in rs if _is_high(r))
    urgents = sum(1 for r in rs if _is_urgent(r))
    ot = [_on_time(r) for r in rs]
    ot = [x for x in ot if x is not None]
    to = [_approve_timeout(r) for r in rs]
    to = [x for x in to if x is not None]
    types.append({
      'name': name, 'count': n, 'pct': _pct(n, total),
      'high_n': highs, 'high_rate': _pct(highs, n),
      'urgent_n': urgents, 'urgent_rate': _pct(urgents, n),
      'on_time_rate': _pct(sum(1 for x in ot if x), len(ot)) if ot else None,
      'approve_timeout_rate': _pct(sum(1 for x in to if x), len(to)) if to else None,
    })
  order = {n: i for i, (n, _) in enumerate(DEVICE_TYPE_RULES)}
  types.sort(key=lambda t: (-t['count'], order.get(t['name'], len(order))))

  # ---- 设备/系统层：部门（楼宇）× 设备类型（排除 其他/未标注）----
  sysd: dict[str, dict] = {}
  covered = 0
  for r in rows:
    dt = device_type_of(r.get('projectName'))
    if dt in ('其他', '未标注'):
      continue
    key = f'{_dept_of(r)}｜{dt}'
    s = sysd.setdefault(key, {'key': key, 'dept': _dept_of(r), 'type': dt, 'n': 0,
                              'high_n': 0, 'urgent_n': 0, 'nr_n': 0,
                              'names': Counter(), 'nr_names': Counter()})
    s['n'] += 1
    covered += 1
    s['high_n'] += 1 if _is_high(r) else 0
    s['urgent_n'] += 1 if _is_urgent(r) else 0
    nm = ' '.join(str(r.get('projectName') or '').split())
    if nm:
      s['names'][nm] += 1
    if change_topics._item_of(r) in _NON_ROUTINE:
      s['nr_n'] += 1
      if nm:
        s['nr_names'][nm] += 1

  def _sys_out(s: dict) -> dict:
    return {'key': s['key'], 'dept': s['dept'], 'type': s['type'], 'count': s['n'],
            'high_n': s['high_n'], 'urgent_n': s['urgent_n'], 'nr_n': s['nr_n'],
            'top_names': _top_names(s['names']),
            'nr_top_names': _top_names(s['nr_names'])}

  systems_sorted = sorted(sysd.values(), key=lambda s: (-s['n'], s['key']))
  systems = [_sys_out(s) for s in systems_sorted[:_TOP_SYS]]
  repeat_sys = [s for s in systems_sorted if s['n'] >= _REPEAT_MIN]
  nr_sys = sorted((s for s in sysd.values() if s['nr_n'] >= _REPEAT_MIN),
                  key=lambda s: (-s['nr_n'], s['key']))
  repeat = {
    'covered_rows': covered,
    'unique_sys': len(sysd),
    'repeat_min': _REPEAT_MIN,
    'repeat3_n': len(repeat_sys),
    'repeat3_rows': sum(s['n'] for s in repeat_sys),
    'repeat3_share': _pct(sum(s['n'] for s in repeat_sys), covered) if covered else None,
    'nr3_n': len(nr_sys),
    'nr3_rows': sum(s['n'] for s in nr_sys),
    'nr3_nr_rows': sum(s['nr_n'] for s in nr_sys),
    'nr_list': [_sys_out(s) for s in nr_sys[:_TOP_NR]],
  }

  advice = []
  hi_types = sorted((t for t in types if t['high_n'] > 0 and t['count'] >= 50),
                    key=lambda t: (-t['high_n'], t['name']))[:3]
  for t in hi_types:
    advice.append(
      f'{t["name"]}：高风险变更 {t["high_n"]} 单（占该类 {t["high_rate"]}%）、'
      f'紧急变更 {t["urgent_n"]} 单（{t["urgent_rate"]}%），建议列为重点管控设备类型，'
      '高风险操作从严审批、关键变更加强复核')
  if nr_sys:
    top = nr_sys[0]
    advice.append(
      f'「{top["key"]}」（{top["dept"]} 的{top["type"]}类设备，非单台设备）改造/配置/故障/安全类变更 '
      f'{top["nr_n"]} 次（全年变更 {top["n"]} 次），疑似重复变更，建议按唯一设备和根因核查、'
      '复盘原方案是否根治，并评估是否需要更新改造')
  if len(nr_sys) > 1:
    advice.append(
      f'改造/配置/故障/安全类重复 ≥{_REPEAT_MIN} 次的「部门 × 设备类型」组合共 '
      f'{len(nr_sys)} 个，建议纳入下一年度重点设备治理与更新改造评估清单')

  return {
    'available': True,
    'total': total,
    'types': types,
    'systems': systems,
    'repeat': repeat,
    'advice': advice,
  }
