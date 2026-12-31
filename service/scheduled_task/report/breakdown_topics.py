"""故障「详情文本聚合」分析（年度全量详情，纯函数、零 LLM、零 I/O）。

只对**全量故障详情**做词面归类聚合：原因分析按 9 类原因桶、处置结果按 6 类处置动作桶
（+「无需处置」兜底）归类（桶定义与含义见 `BREAKDOWN_CAUSE_RULES` /
`BREAKDOWN_RESULT_RULES` / `BREAKDOWN_CAUSE_MEANINGS` / `BREAKDOWN_RESULT_MEANINGS`）。
**主因取词面首命中**（既有数字/图/建议沿用主桶、行为不变），**次因＝同文本其余命中桶**
（`_classify_all` 返回全部命中桶；`_aggregate` 追加「次因分布 / 多原因单数 / 多原因占比 /
平均命中类数 / 多标签样例」）。处置过程 + 处置总结 + 更换备件合并为「处置结果」文本；
按设备类型（Top10）汇总共性问题（原因/结果各 Top5 + 典型案例）并给出**确定性规则触发**的
类别 / 园区 / 整体分析与维护建议（不联网、不调模型）。`rose` 给两张热力图矩阵：
**详情单数前 N**的设备类型 × 原因桶 / 结果桶；并输出 `topic_appendix`——不在正文 Top10 的
其余设备类型，同 5 列结构进附录。`recurrence` 是**重复故障集中分析**
（`stats['repeat']` 中次数 ≥3 的簇，用全量详情逐簇算首次/末次、原因/处置/备件/品牌型号
聚合，并给出四档建议优先级与判据；治理对象为设备群 / 区域，非单台设备；工单无资产编号 /
责任人/期限/验收标准/治理状态字段，不做推断，`台账缺口` 如实列出）。

准确性边界：关键词归类只是词面启发式、不做语义理解；字段为空记「未标注」，
文本无命中记「未归类」（处理结果另有「无需处置」兜底），均如实计数展示、不强行归类。
「更换备件」属处置动作、不进原因桶；触发因素 / 预防措施工单无独立字段，不做推断。
形态照 `event_topics.py`：渲染与解读各自取用，0 条有效详情时降级为 `available=False`。
"""

import re
from datetime import datetime, timedelta, timezone

from service.scheduled_task.report.common import _human_minutes, _pct
from service.scheduled_task.report.impact import _TRUNC, _clip, _level_of, _park_name

TOPIC_TEXT_TOP = 10
TOPIC_EXTRA_TOP = 5
AGG_TOP = 8
ROSE_TOP_N = 20

# 建议触发阈值（确定性规则，常量单点定义、便于自检边界）
_ADVICE_UNCLASSIFIED_PCT = 20
_ADVICE_HIGH_LEVEL_PCT = 3
_ADVICE_PARK_CONCENTRATION_PCT = 40
_ADVICE_PARK_DIFF_PP = 5
_UNCLASSIFIED_SAMPLE_TOP = 5
_UNCLASSIFIED_SAMPLE_LEN = 40

# 重复故障集中分析（年度故障：stats['repeat'] 中 count ≥ _RECURRENCE_MIN_COUNT 的簇）
_RECURRENCE_MIN_COUNT = 3
_RECURRENCE_TOP_N = 10
_RECURRENCE_PRIORITY_DEFS = (
  ('立即治理', '次数 ≥5 或簇内含 0–1 级故障'),
  ('季度专项', '次数 ≥3 且原因一致（已归类原因单一），或更换备件后仍重复'),
  ('年度改造', '次数 ≥3 且处置以「更换备件」为主，或主因为设备老化 / 设计质量问题'),
  ('持续观察', '其余未触发上述条件的重复故障簇'),
)
_RECURRENCE_PRIORITY_CODES = {
  name: f'P{idx}' for idx, (name, _) in enumerate(_RECURRENCE_PRIORITY_DEFS)}


def recurrence_priority_code(cluster: dict) -> str:
  """簇的建议优先级代码（P0–P3）；缺 `优先级代码` 时按 `建议优先级` 名回退。"""
  code = cluster.get('优先级代码')
  if code:
    return code
  return _RECURRENCE_PRIORITY_CODES.get(cluster.get('建议优先级') or '', 'P3')


_RECURRENCE_CAUSE_TYPES = ('设备老化/磨损', '设计/质量问题')
_RECURRENCE_LEDGER_GAPS = (
  '设备唯一标识 / 资产编号',
  '责任人 / 治理期限',
  '验收标准',
  '当前治理状态',
  '治理后复发对比',
)
_RECURRENCE_LEDGER_GAP_NOTE = (
  '以上字段在故障工单中无独立字段，平台不做推断；'
  '工单与设备台账（mgmt.query_device_info）无稳定关联键，未做关联。'
)
_RECURRENCE_PART_SPLIT = re.compile(r'[；;、,，]+')
_RECURRENCE_NO_PART = {'无', '暂无', '不涉及', '-', '—', '/', 'n/a', 'none'}
_CST = timezone(timedelta(hours=8))
_EPOCH = datetime(1970, 1, 1, tzinfo=_CST)

# 原因类别 → 一句具体排查方向（无对应项则不出该句，不硬凑）
_CAUSE_ADVICE = {
  '设备老化/磨损': '建立老旧设备台账与预防性更换计划，加强重点部件状态监测',
  '备件/元件故障': '评估备件库存与易损件更换周期，提升关键元件可靠性',
  '供电异常': '核查供电回路与配电保护配置，完善电压/电流监测与告警',
  '环境因素': '核查设备运行环境温湿度与防护措施，完善环境监控联动',
  '人员操作/配置': '规范操作与配置变更审批流程，加强培训与复核',
  '维护不到位': '落实周期性维护保养计划并跟踪执行情况',
  '设计/质量问题': '反馈厂家评估设计/选型缺陷，加强进场验收与质量把关',
  '外部因素': '加强外部施工/供电等外部因素的沟通报备与预防措施',
  '原因不明': '规范故障原因填报，完善排查记录与故障复盘',
}

# 处置结果类别 → 一句处置改进方向
_RESULT_ADVICE = {
  '更换备件': '评估备件库存与易损件更换周期，跟踪更换后运行状态',
  '更换设备': '评估设备老化与更换计划，做好整机更换后的验收与跟踪',
  '维修修复': '建立检修台账与修复后闭环验证',
  '复位重启': '固化复位/重启操作规范与复核，排查反复复位的根因',
  '参数调整': '固化参数调整操作规范与复核',
  '清洁保养': '将清洁保养纳入周期计划并跟踪效果',
  '无需处置': '复核故障恢复趋势，识别可优化的预警阈值或误报',
}

# 常见叙述前缀先剥掉，避免「人员」「现场」等字样影响首命中
_PREFIXES = (
  '现场人员', '值班人员', '运维人员', '维护人员', '检修人员', '维修人员', '现场查看',
  '现场排查', '现场检查', '现场确认', '现场判断', '经检查', '经排查', '经核实', '经确认',
  '检查发现', '排查发现', '现场发现',
)

# 有序规则表：首命中单标签（9 类原因桶）
BREAKDOWN_CAUSE_RULES = (
  ('供电异常', ('电压', '电流', '跳闸', '缺相', '失压', '欠压', '过压', '过载', '掉电', '停电',
    '断电', '市电', '供电', '相序', '闪络', '浪涌', '电源波动')),
  ('设备老化/磨损', ('老化', '磨损', '疲劳', '寿命', '年限', '锈蚀', '锈穿', '退化', '衰减',
    '长期运行', '超过使用')),
  ('备件/元件故障', ('损坏', '故障', '失效', '击穿', '烧毁', '烧坏', '断裂', '短路', '开路',
    '松动', '虚接', '脱落', '卡死', '卡阻', '堵塞', '破损', '漏油', '漏气', '泄漏', '不工作',
    '无输出', '无响应', '元件', '模块', '继电器', '接触器', '电容', '电源', '风机', '风扇',
    '轴承', '皮带', '阀门', '水泵', '压缩机', '传感器', '电池', '蓄电池')),
  ('环境因素', ('温度', '湿度', '结露', '积水', '渗水', '漏水', '进水', '潮湿', '灰尘', '积尘',
    '高温', '低温', '天气', '雷击', '水浸', '腐蚀', '油烟', '环境')),
  ('人员操作/配置', ('误操作', '误碰', '误触', '人为', '操作不当', '施工', '调试', '参数',
    '设定', '配置', '设置', '更改', '修改', '升级', '误关', '误停', '未恢复')),
  ('维护不到位', ('未保养', '未维护', '未清理', '未更换', '未及时', '未定期', '维护不到位',
    '保养不到位', '巡检', '保养', '长期未')),
  ('设计/质量问题', ('设计', '质量', '缺陷', '选型', '工艺', '安装', '不合格', '批次')),
  ('外部因素', ('外部', '客户', '外力', '第三方', '挖断', '市政', '台风', '动物', '鼠', '虫')),
  ('原因不明', ('原因不明', '原因不详', '未知', '无法确定', '待查', '排查中', '待进一步',
    '暂不明确', '不明确')),
)

# 有序规则表：6 类处置动作桶，首命中单标签
# 「无需处置」不是动作桶：动作桶全未命中时再由 NO_ACTION_RULES 判定（见 _aggregate）。
BREAKDOWN_RESULT_RULES = (
  ('更换设备', ('更换设备', '换设备', '更换整机', '更换主机', '更换机组', '更换新设备',
    '设备更换', '更换新机', '换新机')),
  ('更换备件', ('更换', '替换', '换新', '换装', '回装', '换件', '换板', '换掉', '换成')),
  ('维修修复', ('维修', '修复', '检修', '修理', '焊接', '补焊', '打磨', '紧固', '接线',
    '重新接线', '包扎', '临时处理')),
  ('复位重启', ('复位', '重启', '重新启动', '重新开机', '重新上电', '上电', '合闸', '送电',
    '重新插拔', '插拔', '重新拨码')),
  ('参数调整', ('调整', '调校', '校准', '标定', '整定', '设定', '修改参数', '参数', '阈值',
    '配置', '修改', '优化', '设置')),
  ('清洁保养', ('清洁', '清理', '清洗', '除尘', '吹扫', '清扫', '保养', '润滑', '加注',
    '除锈')),
)

# 无动作描述（设备正常/已恢复/误报等）→ 结果兜底桶「无需处置」（只在动作桶全未命中时判定）
NO_ACTION_RULES = ('运行正常', '已恢复', '恢复正常', '无异常', '自动恢复', '自动', '自行恢复',
                   '误报', '误告警', '设备正常', '正常', '持续观察', '观察运行', '已复归',
                   '复归', '无需处理', '无需处置', '暂未处理', '暂不处理', '报警消除', '已消除',
                   '未发现异常', '现场恢复', '临时恢复')
RESULT_NO_ACTION = '无需处置'
RESULT_UNKNOWN = '未归类'

# 两桶分类代表的含义（写入本章口径含义表）
BREAKDOWN_CAUSE_MEANINGS = {
  '设备老化/磨损': '设备或部件老化、磨损、疲劳、锈蚀、寿命衰减等本体劣化',
  '备件/元件故障': '元器件/模块/部件损坏、失效、烧毁、松动、卡阻等元件故障',
  '供电异常': '电压/电流波动、跳闸、缺相、失压、停电断电等供电侧异常',
  '环境因素': '温湿度、积水渗漏、灰尘、雷击等环境条件影响',
  '人员操作/配置': '误操作误碰、施工调试、参数配置改动等人员与配置原因',
  '维护不到位': '未按周期保养/维护/清理/更换，巡检与维护执行不到位',
  '设计/质量问题': '设计选型缺陷、施工安装工艺、批次质量等设计/质量问题',
  '外部因素': '外部施工、客户侧、外力破坏、市政及天气等外部因素',
  '原因不明': '原因不明、不详、未知或仍在排查中',
}

BREAKDOWN_RESULT_MEANINGS = {
  '更换备件': '更换、替换部件或备件',
  '更换设备': '更换整机/主机/机组等设备',
  '维修修复': '维修、修复、检修、焊接、紧固接线等修复作业',
  '复位重启': '复位、重启、重新上电、合闸送电等恢复操作',
  '参数调整': '调整参数、校准标定、修改阈值或配置',
  '清洁保养': '清洁清理、除尘吹扫、润滑保养等维护作业',
  RESULT_NO_ACTION: '处置结果未描述任何处置动作（设备正常、已恢复、误报/自动恢复等归此）',
  RESULT_UNKNOWN: '处置结果未说明具体处置措施（归「未归类」）',
}

_SCOPE_SPLIT = re.compile(r'[、，,；;。\n]+')


def _clean_text(text) -> str:
  s = str(text or '').strip()
  for prefix in _PREFIXES:
    if s.startswith(prefix):
      s = s[len(prefix):].lstrip('，,：:；; ')
  return s.lower()


def _classify_all(text, rules) -> list[str]:
  """文本 → 按规则声明顺序命中的**全部**类别名（去重）；空串/全不命中返回 []。"""
  s = _clean_text(text)
  if not s:
    return []
  return [name for name, kws in rules if any(k in s for k in kws)]


def _classify_text(text, rules) -> str | None:
  """文本 → 首个命中的类别名；空串/全不命中返回 None（= `_classify_all(...)[0]`）。"""
  hits = _classify_all(text, rules)
  return hits[0] if hits else None


def _result_text(fields: dict) -> str:
  """故障处置结果文本 = 处置过程 + 处置总结 + 更换备件（非空用「；」拼接）。"""
  parts = []
  for key in ('处置过程', '处置总结', '更换备件'):
    s = str(fields.get(key) or '').strip()
    if s:
      parts.append(s)
  return '；'.join(parts)


def _action_text(fields: dict) -> str:
  """故障处置措施文本 = 处置过程 + 处置总结（非空用「；」拼接，不含更换备件）。"""
  parts = []
  for key in ('处置过程', '处置总结'):
    s = str(fields.get(key) or '').strip()
    if s:
      parts.append(s)
  return '；'.join(parts)


def _result_bucket(text, rules, no_action_rules) -> str | None:
  """处理结果单行归类：动作桶首命中优先，其次无动作关键词 →「无需处置」，否则 None。"""
  name = _classify_text(text, rules)
  if name is not None:
    return name
  s = _clean_text(text)
  if s and no_action_rules and any(k in s for k in no_action_rules):
    return RESULT_NO_ACTION
  return None


def _aggregate(texts: list, rules, no_action_rules=None) -> dict:
  """文本列表 → 归类计数。占比分母＝有值文本数（已归类 + 未归类）。

  主标签沿用首命中（既有键与数值不变）；追加多标签口径：`次因分布` 统计
  同文本非首位命中桶（占比分母同上，多项占比之和可超过 100%）、`多原因单数/占比`、
  `平均命中类数`、`多标签样例`。
  """
  order = [name for name, _ in rules]
  if no_action_rules is not None and RESULT_NO_ACTION not in order:
    order.append(RESULT_NO_ACTION)
  counts = {}
  secondary = {}
  multi_samples = {}
  multi_n = 0
  hit_total = 0
  empty = 0
  unclassified = 0
  unc_samples = {}
  for raw in texts:
    text = str(raw or '').strip()
    if not text:
      empty += 1
      continue
    hits = _classify_all(text, rules)
    hit_total += len(hits)
    if no_action_rules is not None:
      name = _result_bucket(text, rules, no_action_rules)
    else:
      name = hits[0] if hits else None
    if len(hits) >= 2:
      multi_n += 1
      key = re.sub(r'\s+', '', text)
      slot = multi_samples.setdefault(key, {'count': 0, 'hits': list(hits)})
      slot['count'] += 1
    for h in hits:
      if h != name:
        secondary[h] = secondary.get(h, 0) + 1
    if name is None:
      unclassified += 1
      key = re.sub(r'\s+', '', text)
      unc_samples[key] = unc_samples.get(key, 0) + 1
    else:
      counts[name] = counts.get(name, 0) + 1
  total = len(texts)
  classified = sum(counts.values())
  non_empty = classified + unclassified
  items = [{'name': name, 'count': counts[name], 'share': _pct(counts[name], non_empty)}
           for name in sorted(order, key=lambda n: (-counts.get(n, 0), order.index(n)))
           if counts.get(name, 0)]
  samples = [{'text': _clip(k, _UNCLASSIFIED_SAMPLE_LEN), 'count': c}
             for k, c in sorted(unc_samples.items(),
                                key=lambda kv: (-kv[1], kv[0]))[:_UNCLASSIFIED_SAMPLE_TOP]]
  secondary_items = [
    {'name': name, 'count': secondary[name], 'share': _pct(secondary[name], non_empty)}
    for name in sorted(secondary, key=lambda n: (-secondary[n], order.index(n)))
    if secondary[name]]
  multi_rows = [{'text': _clip(k, _UNCLASSIFIED_SAMPLE_LEN), 'count': v['count'],
                 'hits': v['hits']}
                for k, v in sorted(multi_samples.items(),
                                   key=lambda kv: (-kv[1]['count'], kv[0]))
                [:_UNCLASSIFIED_SAMPLE_TOP]]
  return {
    'items': items,
    '总数': total,
    '未标注': empty,
    '可归类': classified,
    '未归类': unclassified,
    '未归类占比': _pct(unclassified, non_empty) if non_empty else 0,
    '未归类样例': samples,
    '次因分布': secondary_items,
    '多原因单数': multi_n,
    '多原因占比': _pct(multi_n, non_empty) if non_empty else 0,
    '平均命中类数': round(hit_total / non_empty, 2) if non_empty else 0,
    '多标签样例': multi_rows,
  }


def _is_high_level(raw) -> bool:
  return _level_of(raw) in ('0级', '1级')


def _valid_rows(rows) -> tuple[list, int]:
  """跳过取数失败行，按 `ticketId` 去重（同编号多单各自计入；缺 id 时回退 `ticketNo`）。"""
  failed = 0
  seen = set()
  out = []
  for idx, item in enumerate(rows or []):
    if not isinstance(item, dict):
      continue
    if item.get('error'):
      failed += 1
      continue
    fields = item.get('fields') or {}
    if not fields:
      continue
    no = str(item.get('ticketNo') or fields.get('工单编号') or '').strip()
    tid = str(item.get('ticketId') or '').strip()
    key = f'id:{tid}' if tid else (f'no:{no}' if no else f'#{idx}')
    if key in seen:
      continue
    seen.add(key)
    out.append((no, fields, item))
  return out, failed


def _handling_minutes(item: dict) -> float | None:
  """故障处理时长（分钟）：优先列表行回填的 `minutes`，否则 `faultHandlingTime`（毫秒）。"""
  minutes = item.get('minutes')
  if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes >= 0:
    return float(minutes)
  raw = item.get('faultHandlingTime')
  if isinstance(raw, (int, float)) and not isinstance(raw, bool) and raw > 0:
    return float(raw) / 60000.0
  return None


def _case_of(no: str, fields: dict, item: dict) -> dict:
  park = _park_name(item.get('park'), no)
  return {
    '编号': no,
    '故障名称': _clip(fields.get('故障名称'), 60),
    '级别': _level_of(fields.get('故障级别')) or '—',
    '园区': park or '—',
    '原因摘要': _clip(fields.get('原因分析'), _TRUNC['原因摘要']),
    '结果摘要': _clip(_result_text(fields), _TRUNC['结果摘要']),
  }


def _pick_case(t_rows: list) -> dict | None:
  """挑描述/原因/结果最完整的一条作典型案例。"""
  best = None
  best_score = -1
  for no, fields, item in t_rows:
    score = sum(len(str(fields.get(k) or '').strip())
                for k in ('故障描述', '原因分析', '处置过程', '处置总结'))
    if score > best_score:
      best, best_score = _case_of(no, fields, item), score
  return best


def _park_top(t_rows: list, top: int = 3) -> list[dict]:
  """详情行按园区计数 Top N（映射不到记「未标注园区」），占比分母＝该类详情单数。"""
  counts = {}
  for no, _, item in t_rows:
    park = _park_name(item.get('park'), no) or '未标注园区'
    counts[park] = counts.get(park, 0) + 1
  n = len(t_rows)
  rows = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:top]
  return [{'name': k, 'count': c, 'share': _pct(c, n)} for k, c in rows]


def _category_advice(entry: dict) -> list[str]:
  """按数据信号确定性拼接该设备类型的针对性建议（至少 1 条、不硬凑）。"""
  out = []
  causes = entry.get('causes') or []
  if causes:
    top = causes[0]
    hint = _CAUSE_ADVICE.get(top['name'])
    if hint:
      out.append(f'主因「{top["name"]}」占 {top["share"]}%，建议{hint}')
  results = entry.get('results') or []
  if results:
    top = results[0]
    hint = _RESULT_ADVICE.get(top['name'])
    if hint:
      out.append(f'主要处置为「{top["name"]}」占 {top["share"]}%，建议{hint}')
  c_pct = entry.get('cause_unclassified_pct') or 0
  r_pct = entry.get('result_unclassified_pct') or 0
  if c_pct >= _ADVICE_UNCLASSIFIED_PCT or r_pct >= _ADVICE_UNCLASSIFIED_PCT:
    out.append(f'该类别原因/结果未说明占 {c_pct}%/{r_pct}%，'
               '建议完善该类别原因与处置结果填写')
  hl = entry.get('high_level') or {}
  if (hl.get('pct') or 0) >= _ADVICE_HIGH_LEVEL_PCT:
    out.append(f'0–1 级占 {hl["pct"]}%（{hl["n"]} 单），建议纳入重点管控与复盘')
  parks = entry.get('parks') or []
  if parks and (parks[0].get('share') or 0) >= _ADVICE_PARK_CONCENTRATION_PCT:
    out.append(f'主要发生于{parks[0]["name"]}（占 {parks[0]["share"]}%），建议园区级专项排查')
  if not out:
    out.append('持续跟踪该类别原因与处置结果填写情况，必要时完善填报规范')
  return out


def _type_name(fields: dict) -> str:
  return str(fields.get('设备类型') or '').strip()


def _by_topic(valid: list) -> dict:
  out = {}
  for no, fields, item in valid:
    name = _type_name(fields)
    if name:
      out.setdefault(name, []).append((no, fields, item))
  return out


def _type_entry(t: dict, t_rows: list) -> dict:
  """单个设备类型（stats 项 `t` + 该类型详情行）→ 原因/结果 Top5 + 典型案例 + 建议。"""
  name = str(t.get('name') or '')
  n = len(t_rows)
  cause = _aggregate([f.get('原因分析') for _, f, _ in t_rows], BREAKDOWN_CAUSE_RULES)
  result = _aggregate([_result_text(f) for _, f, _ in t_rows], BREAKDOWN_RESULT_RULES,
                      NO_ACTION_RULES)
  # 类别内占比分母＝该类详情单数，与堆叠图（Top5 + 其余 + 未归类 = n）口径一致
  cause_items = [{'name': i['name'], 'count': i['count'], 'share': _pct(i['count'], n)}
                 for i in cause['items']]
  result_items = [{'name': i['name'], 'count': i['count'], 'share': _pct(i['count'], n)}
                  for i in result['items']]
  cause_unc = cause['未归类'] + cause['未标注']
  result_unc = result['未归类'] + result['未标注']
  hl_n = sum(1 for _, f, _ in t_rows if _is_high_level(f.get('故障级别')))
  entry = {
    'name': name,
    'group': str(t.get('group') or ''),
    'n': n,
    'total_count': int(t.get('count') or 0),
    'causes': cause_items[:TOPIC_EXTRA_TOP],
    'results': result_items[:TOPIC_EXTRA_TOP],
    'causes_rest': sum(i['count'] for i in cause_items[TOPIC_EXTRA_TOP:]),
    'results_rest': sum(i['count'] for i in result_items[TOPIC_EXTRA_TOP:]),
    'cause_unclassified': cause_unc,
    'result_unclassified': result_unc,
    'cause_unclassified_pct': _pct(cause_unc, n),
    'result_unclassified_pct': _pct(result_unc, n),
    'high_level': {'n': hl_n, 'pct': _pct(hl_n, n)},
    'parks': _park_top(t_rows),
    'case': _pick_case(t_rows),
  }
  entry['advice'] = _category_advice(entry)
  return entry


def _topic_text(valid: list, stats: dict | None) -> list[dict]:
  """设备类型 Top10：按详情「设备类型」归详情 → 原因/结果 Top5 + 典型案例 + 建议。"""
  topic_stats = (stats or {}).get('breakdown_topics') or {}
  top_types = [t for t in (topic_stats.get('types') or [])
               if t.get('count') and t.get('name') not in ('其他', '未标注')]
  top_types = top_types[:TOPIC_TEXT_TOP]
  if not top_types:
    return []
  by_topic = _by_topic(valid)
  out = []
  for t in top_types:
    name = str(t.get('name') or '')
    t_rows = by_topic.get(name) or []
    if not t_rows:
      continue
    out.append(_type_entry(t, t_rows))
  return out


def _topic_appendix(valid: list, stats: dict | None, top_names: set) -> list[dict]:
  """其余设备类型（有有效详情、不在正文 Top10）→ 同 5 列结构，按详情单数降序（稳定）。"""
  topic_stats = (stats or {}).get('breakdown_topics') or {}
  all_types = [t for t in (topic_stats.get('types') or [])
               if t.get('count') and t.get('name') != '未标注']
  by_topic = _by_topic(valid)
  items = []
  for t in all_types:
    name = str(t.get('name') or '')
    if name in top_names:
      continue
    t_rows = by_topic.get(name) or []
    if not t_rows:
      continue
    items.append((len(t_rows), t, t_rows))
  items.sort(key=lambda x: -x[0])
  return [_type_entry(t, t_rows) for _, t, t_rows in items]


def _park_advice(entry: dict) -> list[str]:
  out = []
  type_items = (entry.get('type_mix') or {}).get('items') or []
  causes = entry.get('causes') or []
  if type_items:
    top = type_items[0]
    if top['name'] not in ('其他', '未标注', '未标注设备类型'):
      hint = _CAUSE_ADVICE.get(causes[0]['name']) if causes else ''
      tail = f'，常见原因为「{causes[0]["name"]}」，建议{hint}' if hint else ''
      out.append(f'主导设备类型为「{top["name"]}」（占 {top["share"]}%）{tail}')
    else:
      out.append(f'主导分类为「{top["name"]}」（占 {top["share"]}%），'
                 '建议完善该园区设备类型填写')
  td = entry.get('top_diff')
  if td:
    out.append(f'{td["name"]}占比高于整体 {td["pp"]} 个百分点，建议作为该园区重点治理方向')
  hl = entry.get('high_level') or {}
  if (hl.get('pct') or 0) >= _ADVICE_HIGH_LEVEL_PCT:
    out.append(f'0–1 级占 {hl["pct"]}%（{hl["n"]} 单），建议园区级重点管控与复盘')
  c_pct = entry.get('cause_unclassified_pct') or 0
  r_pct = entry.get('result_unclassified_pct') or 0
  if c_pct >= _ADVICE_UNCLASSIFIED_PCT or r_pct >= _ADVICE_UNCLASSIFIED_PCT:
    out.append(f'原因/结果未说明占 {c_pct}%/{r_pct}%，建议完善原因与处置结果填写')
  if not out:
    out.append('持续跟踪，暂无突出集中问题')
  return out


def _park_block(valid: list, stats: dict | None) -> list[dict]:
  """全量详情行按园区聚合：设备类型构成、原因/结果 Top3、0–1 级占比、与整体差异、建议。"""
  topic_stats = (stats or {}).get('breakdown_topics') or {}
  overall_counts = {str(t.get('name') or ''): int(t.get('count') or 0)
                    for t in (topic_stats.get('types') or []) if t.get('name')}
  overall_total = int(topic_stats.get('total') or 0) or sum(overall_counts.values())
  by_park = {}
  for no, fields, item in valid:
    park = _park_name(item.get('park'), no) or '未标注'
    by_park.setdefault(park, []).append((no, fields, item))
  n_all = len(valid)
  out = []
  for park, rows in by_park.items():
    n = len(rows)
    fields_list = [f for _, f, _ in rows]
    type_counts = {}
    for f in fields_list:
      name = _type_name(f) or '未标注'
      type_counts[name] = type_counts.get(name, 0) + 1
    type_sorted = sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    type_items = [{'name': k, 'count': c, 'share': _pct(c, n)}
                  for k, c in type_sorted[:TOPIC_EXTRA_TOP]]
    type_all = [{'name': k, 'count': c, 'share': _pct(c, n)} for k, c in type_sorted]
    rest_n = sum(c for _, c in type_sorted[TOPIC_EXTRA_TOP:])
    cause = _aggregate([f.get('原因分析') for f in fields_list], BREAKDOWN_CAUSE_RULES)
    result = _aggregate([_result_text(f) for f in fields_list], BREAKDOWN_RESULT_RULES,
                        NO_ACTION_RULES)
    hl_n = sum(1 for f in fields_list if _is_high_level(f.get('故障级别')))
    c_unc = cause['未归类'] + cause['未标注']
    r_unc = result['未归类'] + result['未标注']
    best = None
    if overall_total:
      for name, c in type_counts.items():
        if name in ('其他', '未标注'):
          continue
        diff = c / n * 100 - overall_counts.get(name, 0) / overall_total * 100
        if diff >= _ADVICE_PARK_DIFF_PP and (best is None or diff > best[1]):
          best = (name, diff)
    entry = {
      'name': park,
      'n': n,
      'share': _pct(n, n_all),
      'type_mix': {'items': type_items, 'rest_n': rest_n, 'all': type_all},
      'causes': cause['items'][:3],
      'results': result['items'][:3],
      'high_level': {'n': hl_n, 'pct': _pct(hl_n, n)},
      'cause_unclassified_pct': _pct(c_unc, n),
      'result_unclassified_pct': _pct(r_unc, n),
      'top_diff': ({'name': best[0], 'pp': round(best[1], 1)} if best else None),
      'advice': [],
    }
    entry['advice'] = _park_advice(entry)
    out.append(entry)
  out.sort(key=lambda e: (-e['n'], e['name']))
  return out


def _overall_block(valid: list, stats: dict | None, cause: dict, result: dict,
                   parks: list) -> dict:
  """整体结构分析 + 整体建议 + 归类规则维护建议（确定性规则触发）。"""
  n = len(valid)
  topic_stats = (stats or {}).get('breakdown_topics') or {}
  total = int(topic_stats.get('total') or 0) or n
  types = [t for t in (topic_stats.get('types') or []) if int(t.get('count') or 0) > 0]
  analysis = []
  if types:
    top3 = '、'.join(f'{t["name"]}（{t.get("share", 0)}%）' for t in types[:3])
    analysis.append(f'设备类型前三位：{top3}')
  if cause.get('items'):
    top = cause['items'][0]
    analysis.append(f'主要原因「{top["name"]}」占 {top["share"]}%')
  if result.get('items'):
    top = result['items'][0]
    analysis.append(f'主要处置结果「{top["name"]}」占 {top["share"]}%')
  hl_n = sum(1 for _, f, _ in valid if _is_high_level(f.get('故障级别')))
  analysis.append(f'0–1 级重点单 {hl_n} 条（占 {_pct(hl_n, n)}%）')

  advice = []
  if cause.get('items'):
    top = cause['items'][0]
    hint = _CAUSE_ADVICE.get(top['name'])
    if hint:
      advice.append(f'主因「{top["name"]}」占 {top["share"]}%，建议{hint}')
  if result.get('items'):
    top = result['items'][0]
    hint = _RESULT_ADVICE.get(top['name'])
    if hint:
      advice.append(f'主要处置为「{top["name"]}」占 {top["share"]}%，建议{hint}')
  diff_parks = [p for p in parks if p.get('top_diff')]
  if diff_parks:
    best = max(diff_parks, key=lambda p: (p['top_diff']['pp'], p['name']))
    td = best['top_diff']
    advice.append(f'{best["name"]}的「{td["name"]}」占比高于整体 {td["pp"]} 个百分点，'
                  '建议作为园区级重点治理方向')
  if not advice:
    advice.append('整体分布未见明显集中问题，持续跟踪')

  rule_advice = []
  unclassified = int(topic_stats.get('unclassified') or 0)
  if unclassified > 0:
    names = '、'.join(f'{k}（{c}）'
                     for k, c in (topic_stats.get('unclassified_top_names') or [])[:5])
    tail = f'，高频名称：{names}' if names else ''
    rule_advice.append(f'设备类型为空 {unclassified} 条（占 {_pct(unclassified, total)}%）{tail}，'
                       '建议补全填写')
  else:
    rule_advice.append('设备类型填写完整，无空设备类型的单')
  c_unc = int(cause.get('未归类') or 0)
  if c_unc > 0:
    samples = '、'.join(f'{s["text"]}（{s["count"]}）'
                       for s in (cause.get('未归类样例') or []))
    rule_advice.append(f'原因分析未说明 {c_unc} 条（占 {cause.get("未归类占比", 0)}%），'
                       f'高频文本：{samples}，建议规范原因填写')
  else:
    rule_advice.append('原因分析填写完整，无未归类文本')
  r_unc = int(result.get('未归类') or 0)
  if r_unc > 0:
    samples = '、'.join(f'{s["text"]}（{s["count"]}）'
                       for s in (result.get('未归类样例') or []))
    rule_advice.append(f'处置结果未说明 {r_unc} 条（占 {result.get("未归类占比", 0)}%），'
                       f'高频文本：{samples}，建议规范处置结果填写')
  else:
    rule_advice.append('处置结果填写完整，无未归类文本')

  return {
    'cause_unclassified_samples': cause.get('未归类样例') or [],
    'result_unclassified_samples': result.get('未归类样例') or [],
    'analysis': analysis,
    'advice': advice,
    'rule_advice': rule_advice,
  }


def _rose_matrices(valid: list, stats: dict | None) -> dict:
  """详情单数前 `ROSE_TOP_N` 的设备类型 × 原因桶 / 结果桶的热力图矩阵。

  有详情的类型按详情单数降序（稳定排序：同数保持 stats 顺序）取前 `ROSE_TOP_N` 入图，
  其余进 `rest`（`name/group/n/cause/result`，主桶取该类型最多的一桶；附录走
  `topic_appendix` 的 5 列明细）；
  原因图空文本并入「未归类」、结果图空文本另列「未标注」；可选列按全部有详情类型判定。
  """
  topic_stats = (stats or {}).get('breakdown_topics') or {}
  all_types = [t for t in (topic_stats.get('types') or [])
               if t.get('count') and t.get('name') != '未标注']
  by_topic = {}
  for _, fields, _ in valid:
    name = _type_name(fields)
    if name:
      by_topic.setdefault(name, []).append(fields)

  items = []
  for t in all_types:
    name = str(t.get('name') or '')
    t_fields = by_topic.get(name) or []
    if not t_fields:
      continue
    c_cnt, r_cnt = {}, {}
    for f in t_fields:
      c_txt = _clean_text(f.get('原因分析'))
      c_hit = (_classify_text(c_txt, BREAKDOWN_CAUSE_RULES) if c_txt else None) or RESULT_UNKNOWN
      c_cnt[c_hit] = c_cnt.get(c_hit, 0) + 1
      r_txt = _clean_text(_result_text(f))
      if not r_txt:
        r_hit = '未标注'
      else:
        r_hit = _result_bucket(r_txt, BREAKDOWN_RESULT_RULES, NO_ACTION_RULES) or RESULT_UNKNOWN
      r_cnt[r_hit] = r_cnt.get(r_hit, 0) + 1
    items.append({
      'name': name,
      'group': str(t.get('group') or ''),
      'n': len(t_fields),
      'c_cnt': c_cnt,
      'r_cnt': r_cnt,
    })

  items.sort(key=lambda it: -it['n'])
  shown, omitted = items[:ROSE_TOP_N], items[ROSE_TOP_N:]

  cause_cols = [name for name, _ in BREAKDOWN_CAUSE_RULES]
  if any(it['c_cnt'].get(RESULT_UNKNOWN) for it in items):
    cause_cols.append(RESULT_UNKNOWN)
  result_cols = [name for name, _ in BREAKDOWN_RESULT_RULES] + [RESULT_NO_ACTION]
  for extra in (RESULT_UNKNOWN, '未标注'):
    if any(it['r_cnt'].get(extra) for it in items):
      result_cols.append(extra)

  def _top_bucket(cols: list, cnt: dict) -> str:
    return max(cols, key=lambda c: cnt.get(c, 0)) if cols else ''

  return {
    'n': len(shown),
    'total_n': len(items),
    'omitted_n': len(omitted),
    'rows': [it['name'] for it in shown],
    'cause': {
      'cols': cause_cols,
      'matrix': [[int(it['c_cnt'].get(c, 0)) for c in cause_cols] for it in shown],
    },
    'result': {
      'cols': result_cols,
      'matrix': [[int(it['r_cnt'].get(c, 0)) for c in result_cols] for it in shown],
    },
    'rest': [{
      'name': it['name'],
      'group': it['group'],
      'n': it['n'],
      'cause': _top_bucket(cause_cols, it['c_cnt']),
      'result': _top_bucket(result_cols, it['r_cnt']),
    } for it in omitted],
  }


def _parse_dt(value) -> datetime | None:
  """时间值 → 北京时间 datetime；支持毫秒/秒时间戳与常见日期串，解析不到返回 None。"""
  if value is None or isinstance(value, bool):
    return None
  if isinstance(value, (int, float)):
    if value <= 0:
      return None
    ts = float(value)
    if ts > 1e11:
      ts = ts / 1000.0
    try:
      return datetime.fromtimestamp(ts, tz=_CST)
    except (OverflowError, OSError, ValueError):
      return None
  s = str(value).strip()
  if not s:
    return None
  if re.fullmatch(r'\d{10,13}(\.\d+)?', s):
    return _parse_dt(float(s))
  try:
    dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
  except ValueError:
    dt = None
  if dt is None:
    m = re.search(r'(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})', s)
    if not m:
      return None
    try:
      dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
      return None
  if dt.tzinfo is None:
    return dt.replace(tzinfo=_CST)
  return dt.astimezone(_CST)


def _norm_ws(text) -> str:
  return re.sub(r'\s+', '', str(text or '')).lower()


def _recurrence_priority(count: int, has_high: bool, cause_ok: bool,
                         result_top: str, main_cause: str, has_parts: bool) -> str:
  """重复故障簇 → 四档建议优先级（判据见 `_RECURRENCE_PRIORITY_DEFS`）。"""
  if has_high or count >= 5:
    return '立即治理'
  if count >= _RECURRENCE_MIN_COUNT and (cause_ok or has_parts):
    return '季度专项'
  if count >= _RECURRENCE_MIN_COUNT and (
      result_top == '更换备件' or main_cause in _RECURRENCE_CAUSE_TYPES):
    return '年度改造'
  return '持续观察'


def _recurrence_advice(cluster: dict) -> str:
  """按簇信号确定性拼接一句判断 / 建议（至少 1 句、不硬凑）。"""
  out = []
  main_cause = cluster.get('主因') or ''
  if cluster.get('主因一致') and main_cause not in ('', '—'):
    out.append(f'同根因反复（主因「{main_cause}」），建议列入专项治理')
  parts = cluster.get('更换备件') or []
  if parts and int(parts[0].get('count') or 0) >= 2:
    names = '、'.join(str(p.get('name')) for p in parts[:2] if p.get('name'))
    out.append(f'重复更换备件（{names}）后仍重复，建议排查根因并评估更换品牌 / 型号')
  if (cluster.get('原因未归类占比') or 0) >= _ADVICE_UNCLASSIFIED_PCT:
    out.append(f'原因未归类占 {cluster.get("原因未归类占比")}%，建议补全根因分析')
  if not out:
    out.append('未触发升级条件，按现有措施持续观察')
  return '；'.join(out)


def _recurrence_cluster(valid: list, it: dict) -> dict | None:
  """单个重复故障簇（stats['repeat'] 项 + 匹配的详情行）→ 集中分析行。"""
  name = str(it.get('name') or '')
  rtype = str(it.get('equipment') or '').strip()
  site = str(it.get('site') or '').strip()
  park = str(it.get('park') or '').strip()
  if not rtype and not site:                # 旧数据只有 `设备类型 @ 地点` 名
    rtype, _, site = name.partition(' @ ')
  type_key, site_key, park_key = _norm_ws(rtype), _norm_ws(site), _norm_ws(park)
  matched = [(i, no, f, item) for i, (no, f, item) in enumerate(valid)
             if _norm_ws(_type_name(f)) == type_key
             and (not site_key or _norm_ws(f.get('发生地点')) == site_key)
             and (not park_key or _norm_ws(_park_name(item.get('park'), no)) == park_key)]
  if not matched:
    return None
  count = int(it.get('count') or 0)
  n_match = len(matched)
  recs = []
  for i, no, f, item in matched:
    dt = _parse_dt(f.get('发生时间')) or _parse_dt(item.get('occurred'))
    recs.append((dt is None, dt or _EPOCH, i, no, f, item))
  recs.sort(key=lambda r: (r[0], r[1], r[2]))
  dts = [r[1] for r in recs if not r[0]]
  f_list = [r[4] for r in recs]
  cause = _aggregate([f.get('原因分析') for f in f_list], BREAKDOWN_CAUSE_RULES)
  result = _aggregate([_result_text(f) for f in f_list], BREAKDOWN_RESULT_RULES,
                      NO_ACTION_RULES)
  cause_items = [{'name': i['name'], 'count': i['count'], 'share': _pct(i['count'], n_match)}
                 for i in cause['items']]
  result_items = [{'name': i['name'], 'count': i['count'], 'share': _pct(i['count'], n_match)}
                  for i in result['items']]
  cause_unc = cause['未归类'] + cause['未标注']
  result_unc = result['未归类'] + result['未标注']
  main_cause = cause_items[0]['name'] if cause_items else ''
  cause_ok = len(cause_items) <= 1 and int(cause['可归类'] or 0) > 0
  part_counts = {}
  for f in f_list:
    raw = str(f.get('更换备件') or '').strip()
    if not raw:
      continue
    seen = set()
    for tok in _RECURRENCE_PART_SPLIT.split(raw):
      k = tok.strip()
      if not k or k.lower() in _RECURRENCE_NO_PART or k in seen:
        continue
      seen.add(k)
      part_counts[k] = part_counts.get(k, 0) + 1
  parts = [{'name': k, 'count': c, 'share': _pct(c, n_match)}
           for k, c in sorted(part_counts.items(), key=lambda kv: (-kv[1], kv[0]))][:3]
  brands = []
  for f in f_list:
    brand = ' '.join(x for x in (str(f.get('设备品牌') or '').strip(),
                                 str(f.get('设备型号') or '').strip()) if x)
    if brand and brand not in brands:
      brands.append(brand)
  depts = []
  for d in (it.get('dcs') or []):
    s = str(d or '').strip()
    if s and s not in depts:
      depts.append(s)
  hl_n = sum(1 for f in f_list if _is_high_level(f.get('故障级别')))
  result_top = result_items[0]['name'] if result_items else ''
  priority = _recurrence_priority(count, hl_n > 0, cause_ok, result_top,
                                  main_cause, bool(parts))
  first_txt = dts[0].strftime('%Y-%m-%d %H:%M') if dts else '—'
  last_txt = dts[-1].strftime('%Y-%m-%d %H:%M') if dts else '—'
  if len(dts) >= 2:
    span_days = round((dts[-1] - dts[0]).total_seconds() / 86400.0, 1)
    span_months = round(span_days / 30.0, 1)
  elif len(dts) == 1:
    span_days, span_months = 0.0, 0.0
  else:
    span_days, span_months = None, None
  occurrences = []
  for is_none, dt, _, no, f, item in recs:
    minutes = _handling_minutes(item)
    c_raw = str(f.get('原因分析') or '').strip()
    r_raw = _result_text(f).strip()
    a_raw = _action_text(f).strip()
    brand = ' '.join(x for x in (str(f.get('设备品牌') or '').strip(),
                                 str(f.get('设备型号') or '').strip()) if x)
    occurrences.append({
      '工单编号': no or '—',
      '发生时间': '—' if is_none else dt.strftime('%Y-%m-%d %H:%M'),
      '级别': _level_of(f.get('故障级别')) or '—',
      '园区': _park_name(item.get('park'), no) or '—',
      '处理时长': _human_minutes(minutes) if minutes is not None else '—',
      '型号': brand or '—',
      '主因': ('未标注' if not c_raw
             else (_classify_text(c_raw, BREAKDOWN_CAUSE_RULES) or RESULT_UNKNOWN)),
      '处置动作': ('未标注' if not r_raw
               else (_result_bucket(r_raw, BREAKDOWN_RESULT_RULES, NO_ACTION_RULES)
                     or RESULT_UNKNOWN)),
      '根因原文': _clip(c_raw, 120) or '—',
      '处置措施原文': _clip(a_raw, 120) or '—',
      '更换备件': _clip(f.get('更换备件'), 60) or '—',
      '受理人': _clip(f.get('受理人'), 40) or '—',
    })
  cluster = {
    'name': name,
    '园区': park or '—',
    '设备类型': rtype.strip() or '—',
    '发生地点': site.strip() or '—',
    '次数': count,
    '匹配详情单数': n_match,
    '首次': first_txt,
    '末次': last_txt,
    '跨度天数': span_days,
    '跨度月数': span_months,
    '原因构成': cause_items,
    '原因未归类': cause_unc,
    '原因未归类占比': _pct(cause_unc, n_match),
    '主因': main_cause or '—',
    '主因一致': cause_ok,
    '处置动作构成': result_items,
    '结果未归类': result_unc,
    '更换备件': parts,
    '品牌型号': brands,
    '涉及设备型号数': len(brands),
    '高等级单数': hl_n,
    '涉及部门': depts,
    '建议优先级': priority,
    '优先级代码': _RECURRENCE_PRIORITY_CODES.get(priority, 'P3'),
    'occurrences': occurrences,
  }
  cluster['判断建议'] = _recurrence_advice(cluster)
  return cluster


def _recurrence_block(valid: list, stats: dict | None) -> dict:
  """重复故障集中分析：`stats['repeat']` 中次数 ≥`_RECURRENCE_MIN_COUNT` 的簇取 Top N。

  簇次数以 `stats['repeat']` 为准（详情只作明细与覆盖说明）；无有效详情、无可分析的
  簇（0 匹配详情行）→ `available=False`，判据与台账缺口口径仍照常输出。
  """
  base = {
    'available': False,
    'n_clusters': 0,
    'clusters': [],
    '优先级判据': [{'name': name, '判据': desc}
                for name, desc in _RECURRENCE_PRIORITY_DEFS],
    '台账缺口': list(_RECURRENCE_LEDGER_GAPS),
    '台账缺口说明': _RECURRENCE_LEDGER_GAP_NOTE,
  }
  repeat = [it for it in ((stats or {}).get('repeat') or [])
            if isinstance(it, dict) and int(it.get('count') or 0) >= _RECURRENCE_MIN_COUNT]
  if not valid or not repeat:
    return base
  ordered = sorted(repeat,
                   key=lambda it: (-int(it.get('count') or 0), str(it.get('name') or '')))
  clusters = []
  for it in ordered[:_RECURRENCE_TOP_N]:
    cluster = _recurrence_cluster(valid, it)
    if cluster is None:
      continue
    clusters.append(cluster)
  if not clusters:
    return base
  return {**base, 'available': True, 'n_clusters': len(clusters),
          'clusters': clusters, '候选簇数': len(ordered)}


def analyze(rows, stats: dict | None = None, spec=None) -> dict:
  """全量详情行 → 原因/结果归类、分设备类型共性、园区与整体分析。

  `rows` = `fetch_row_details` 返回的 rows（含可能失败的行）。
  0 条有效详情 → `available=False`，渲染与解读据此退化成一句说明。
  """
  valid, failed = _valid_rows(rows)
  n = len(valid)
  if n == 0:
    return {'available': False, 'n_details': 0, 'failed_n': failed,
            'recurrence': _recurrence_block([], stats)}
  fields_list = [f for _, f, _ in valid]
  cause = _aggregate([f.get('原因分析') for f in fields_list], BREAKDOWN_CAUSE_RULES)
  result = _aggregate([_result_text(f) for f in fields_list], BREAKDOWN_RESULT_RULES,
                      NO_ACTION_RULES)
  topic_text = _topic_text(valid, stats)
  topic_appendix = _topic_appendix(valid, stats, {e['name'] for e in topic_text})
  parks = _park_block(valid, stats)
  return {
    'available': True,
    'n_details': n,
    'failed_n': failed,
    'cause': cause,
    'result': result,
    'topic_text': topic_text,
    'topic_appendix': topic_appendix,
    'parks': parks,
    'rose': _rose_matrices(valid, stats),
    'recurrence': _recurrence_block(valid, stats),
    'overall': _overall_block(valid, stats, cause, result, parks),
  }
