"""事件「详情文本聚合」分析（月度 / 年度全量详情，纯函数、零 LLM、零 I/O）。

只对**全量事件详情**做词面归类聚合：原因分析按 10 类原因桶、处理结果按 8 类处置动作桶
（+「无需处置」兜底）首命中单标签归类（2026-12-23 细化，桶定义与含义见
`EVENT_CAUSE_RULES` / `EVENT_RESULT_RULES` / `EVENT_CAUSE_MEANINGS` / `EVENT_RESULT_MEANINGS`），
影响范围按标点切分计数，事件描述给出填写率与平均字数；再按事件类别（Top10）汇总
共性问题（原因/结果各 Top5 + 典型案例）并给出**确定性规则触发**的类别 / 园区 / 整体
分析与维护建议（不联网、不调模型）。整体聚合统计照常计算保留，只是渲染层不展示
整体表。`rose` 给两张玫瑰图矩阵：**全部事件类别**（非 Top10）× 原因桶 / 结果桶。
**「处理过程」不做归类**（时间轴长文，用户 2026-12-22 明确不要）。

准确性边界：关键词归类只是词面启发式、不做语义理解；字段为空记「未标注」，
文本无命中记「未归类」（处理结果另有「无需处置」兜底：未命中动作桶但命中无动作描述），
均如实计数展示、不强行归类（部分「处理结果」填的其实是原因/告警内容）。
形态照 `impact.py`：渲染与解读各自取用，0 条有效详情时降级为 `available=False`。
"""

import re

from service.scheduled_task.report.common import (
    EVENT_TOPIC_GROUPS, EVENT_TOPIC_RULES, _pct, event_topic_of,
)
from service.scheduled_task.report.impact import _TRUNC, _clip, _level_of, _park_name

TOPIC_TEXT_TOP = 10
TOPIC_EXTRA_TOP = 5
SCOPE_TOP = 10
AGG_TOP = 8

# 建议触发阈值（确定性规则，常量单点定义、便于自检边界）
_ADVICE_UNCLASSIFIED_PCT = 20
_ADVICE_HIGH_LEVEL_PCT = 3
_ADVICE_PARK_CONCENTRATION_PCT = 40
_ADVICE_PARK_DIFF_PP = 5
_UNCLASSIFIED_SAMPLE_TOP = 5
_UNCLASSIFIED_SAMPLE_LEN = 40

# 原因类别 → 一句具体排查方向（无对应项则不出该句，不硬凑）
_CAUSE_ADVICE = {
  '人员作业/维护': '规范作业前风险评估与审批，加强现场监督与防误操培训',
  '市电/外部': '关注外部供电计划与客户侧变更，完善市电切换与应急演练',
  '漏水/水系统': '排查管路/阀门/冷凝水渗漏点，核查水浸告警覆盖',
  '环境因素': '核查该区域空调与温湿度传感阈值联动，排查温湿度波动点位',
  '负载/容量变化': '核查负载分配与电流电压波动，评估容量裕度与三相平衡',
  '通讯链路故障': '检查网络链路与接口连接，补齐通讯中断告警覆盖',
  '采集/监控异常': '检查采集模块/板卡/采集程序，排查瞬时波动与数据跳变',
  '运行调节/参数配置': '复核运行模式与阈值参数设置，固化变更审批与核对流程',
  '设备本体故障': '评估设备老化与故障率，提前安排预防性维护与备件',
  '误报/原因不明': '复核告警阈值与策略，减少无效告警',
}

# 处理结果类别 → 一句处置改进方向
_RESULT_ADVICE = {
  '无需处置': '复核恢复后趋势与告警阈值策略，防止同类告警反复与无效告警',
  '参数调整': '固化参数调整操作规范与复核',
  '重启/复位': '固化复位/重启操作规范与复核',
  '更换备件': '评估备件库存与设备老化更换计划',
  '紧固/接线/封闭': '排查接线松动隐患，强化施工工艺与巡检',
  '隔离/切换': '规范隔离切换操作流程与恢复确认',
  '清理/维护': '将清理维护纳入周期计划并跟踪效果',
  '维修/检修': '建立检修台账与闭环验证',
  '上报/待跟进': '跟进处理进度与闭环验证',
}

# 常见叙述前缀（「现场人员查看…」「动环查看…」「调取历史曲线…」）先剥掉，
# 否则「人员」二字会把源头是设备接线松动的单子全归到「人员/作业」。
_PREFIXES = (
  '现场人员', '值班人员', '应急人员', '运维人员', '慧运维人员', 'IT代维人员', '代维人员',
  '客户侧人员', '现场查看', '现场排查', '现场检查', '现场确认', '现场判断', '动环查看',
  '动环平台', '调取动环监控曲线', '调取动环监控', '调取历史曲线', '调取动环曲线', '查看动环',
)

# 有序规则表：首命中单标签（2026-12-23 冻结，10 类原因桶，预览已确认）
EVENT_CAUSE_RULES = (
  ('通讯链路故障', ('网线', '水晶头', '配线架', '交换机', '通讯线', '采集线', '接地线',
    '干扰通讯', '地址编码', '地址错误', '通讯不稳定', '接口松动', '布线碰撞',
    '光纤收发器', '端口故障', '网口', '网络波动', '通讯中断')),
  ('采集/监控异常', ('采集波动', '采集瞬时', '采集异常', '采集问题', '采集口', '采集通道',
    '采集中断', '瞬时异常', '瞬时波动', '瞬时值', '传感器', '巡检仪', '采集程序',
    '采集进程', '升级程序', '平台更新', '系统回退', '主平台掉线', '寄存器', '采集设备',
    '数据跳变', '轮巡', '误采集', '动环更新', '动环平台', '服务重启', '重新触发')),
  ('负载/容量变化', ('负载', '电流波动', '电流变化', '电流上升', '电流低', '电流过低',
    '小电流', '功率', '带载', '满载', '热负荷', '冷量不足', '用电激增', '负载率',
    '服务器加载', '突然加载', '业务量上升', '业务较少')),
  ('运行调节/参数配置', ('均充', '浮充', '切换', '轮转', '回油', '阈值', '自然冷', '设定值',
    '节能降耗', '转速', '开度', '风速设置', '参数', '配置')),
  ('人员作业/维护', ('盲板', '施工', '误碰', '误触', '未关闭', '门未关', '冷通道门', '打扫',
    '遮挡', '下架', '上架', '布线', '未报备', '调试', '盘点', '吸尘器', '拆除', '封堵',
    '清洗', '加药', '置换', '客户操作', '维修', '更换')),
  ('设备本体故障', ('损坏', '故障', '失效', '未吸合', '不吸合', '短路', '松动', '虚接',
    '锈蚀', '卡死', '卡住', '卡顿', '堵塞', '掉落', '倾斜', '落后', '板卡', '电源模块',
    '继电器', '接触器', '蓄电池', '电池组', '电池', '互感器', '仪表', '机封', '水泵',
    '内阻', '模块故障', '模块损坏', '制热异常', '融冰', '断路器', '空开', '压缩机',
    '风扇', '风机', '电源线', '接线', '面板', '驱动板', '充电器', '浮球', '浮子',
    '阀门', '水位计', '液位计')),
  ('漏水/水系统', ('漏水', '渗水', '积水', '溢水', '结露', '滴落', '水阀', '水浸', '管道',
    '冷冻水', '环网温度', '排水', '冷凝水', '冷却水', '水系统', '地漏', '漏水绳', '滴水',
    '水箱', '补水', '喷溅', '水龙带')),
  ('环境因素', ('室外', '环境影响', '受环境', '环境因素', '湿球', '卸货平台', '气流', '气温',
    '天气', '环境温度', '环境低温', '环境高温', '室内温度', '室外湿度', '除湿机出风口',
    '湿度突降', '湿度降低')),
  ('市电/外部', ('市电', '市政', '停电', '外部供电', '客户业务', '变电站', '上级站', '输出电压')),
  ('误报/原因不明', ('无异常', '正常范围', '告警等级', '原因不明', '原因不详', '误报',
    '设备运行正常', '运行正常', '备机', '关机状态', '持续观察', '重新开机', '无报警',
    '核对一致', '报警产生', '设备无异常')),
)

# 有序规则表：8 类处置动作桶，首命中单标签（2026-12-23 冻结，预览已确认）
# 「无需处置」不是动作桶：动作桶全未命中时再由 NO_ACTION_RULES 判定（见 _aggregate）。
EVENT_RESULT_RULES = (
  ('更换备件', ('更换', '替换', '换新', '换装', '回装', '换板', '换件')),
  ('隔离/切换', ('隔离', '撤出', '停用', '单机', '开启备用', '启用备用', '备用空调',
    '切换为', '切换至', '关闭制冷', '关闭m1', '关闭m2', '关闭m3', '关闭m4', '关停')),
  ('参数调整', ('调整', '上调', '下调', '调高', '调低', '调至', '调为', '设定', '开度',
    '风速', '转速', '送风温度', '干管温度', '温差值', 'vrv', '百叶', '通风地板', '风口',
    '制热', '阈值', '屏蔽', '取消', '温度设定', '回风温度', '风阀', '水阀', '自然冷', '地址')),
  ('紧固/接线/封闭', ('紧固', '压接', '直连', '接线', '端子', '插紧', '重插', '接地线', '固定',
    '加固', '粘贴', '闭合', '封闭', '封堵', '盲板', '冷通道门', '通道门', '天窗', '关上',
    '重新安装', '补装', '布放')),
  ('重启/复位', ('重启', '复位', '重新启动', '重新开机', '重新采集', '重新插拔', '插拔',
    '重新轮巡', '轮巡完成', '轮巡后', '手动轮巡', '进行轮巡', '电池轮巡', '重新校位',
    '重新触发', '数据同步', '升级')),
  ('清理/维护', ('清理', '清洗', '清洁', '擦拭', '排水', '除湿', '加湿', '积水', '地漏',
    '漏水绳', '排污泵', '冷凝水', '置换', '加药', '吸尘器', '打扫')),
  ('维修/检修', ('维修',)),
  ('上报/待跟进', ('上报', '通知厂家', '联系厂家', '通知南瑞', '联系南瑞', '通知慧运维', '报备',
    '厂家', '驻场', '等待', '待审批', '待腾讯', '待全量', '审批', '跟进', '故障单', '故障工单',
    '返厂', '无法处理', '报修', '待处理', '待厂家', '待施工', '后续施工', '提交故障',
    '联系厂家到场')),
)

# 无动作描述（设备正常/已恢复/误报等）→ 结果兜底桶「无需处置」（只在动作桶全未命中时判定）
NO_ACTION_RULES = ('运行正常', '已恢复', '恢复正常', '无异常', '已解除', '自动', '均充', '备机',
                   '关机状态', '误触', '误碰', '自然恢复', '自行', '告警已消除', '设备正常',
                   '持续关注', '现场已处理', '已处理', '无报警', '正常', '持续观察', '核对',
                   '处理及时', '采集程序', '市电电压波动', '负载波动', '短路导致', '通讯中断告警',
                   '负载上升', '半年度维护', '电导率', '冷却水循环', '备用柜', '分闸位', '下架',
                   '初步判断', '导致', '改造')
RESULT_NO_ACTION = '无需处置'
RESULT_UNKNOWN = '未归类'

# 两桶分类代表的含义（写入本章口径含义表）
EVENT_CAUSE_MEANINGS = {
  '通讯链路故障': '网线、交换机、采集线、接口松动或地址错误等通讯链路与网络层问题',
  '采集/监控异常': '采集程序/设备、传感器、动环平台或数据瞬时波动引起的异常',
  '负载/容量变化': '负载、电流、功率波动或容量不足（冷量不足、热负荷高等）',
  '运行调节/参数配置': '运行模式切换、阈值/参数设定、节能调节等配置类原因',
  '人员作业/维护': '施工、维护、误碰误触、改动遮挡等人员作业与维护操作',
  '设备本体故障': '设备/部件损坏、失效、老化、卡阻、虚接等本体故障',
  '漏水/水系统': '漏水、渗水、积水、结露及水管路/水阀/排水等水系统问题',
  '环境因素': '室外天气、气温、湿度、气流等环境条件影响',
  '市电/外部': '市电、市政停电、外部供电、客户业务等外部因素',
  '误报/原因不明': '现场核查设备正常、无异常、误报或原因不明确',
}

EVENT_RESULT_MEANINGS = {
  '更换备件': '更换、替换、换装部件或备件',
  '隔离/切换': '隔离故障设备、切换到备用/单机运行或关停',
  '参数调整': '调整设定值、阈值、风速、转速、温度等运行参数',
  '紧固/接线/封闭': '紧固接线端子、重新插拔接地、封堵/关闭门窗盲板',
  '重启/复位': '重启设备、复位、重新采集或重新轮巡',
  '清理/维护': '清理清洁、排水除湿、加药置换等维护作业',
  '维修/检修': '现场维修或检修',
  '上报/待跟进': '通知厂家/驻场报备、提交故障工单、等待或跟进处理',
  RESULT_NO_ACTION: '处理结果未描述任何处置动作（设备正常、已恢复、误报/自动恢复等归此）',
  RESULT_UNKNOWN: '处理结果未说明具体处置措施（归「未归类」）',
}

_SCOPE_SPLIT = re.compile(r'[、，,；;。\n]+')


def _clean_text(text) -> str:
  s = str(text or '').strip()
  for prefix in _PREFIXES:
    if s.startswith(prefix):
      s = s[len(prefix):].lstrip('，,：:；; ')
  return s.lower()


def _classify_text(text, rules) -> str | None:
  """文本 → 首个命中的类别名；空串/全不命中返回 None。"""
  s = _clean_text(text)
  if not s:
    return None
  for name, kws in rules:
    if any(k in s for k in kws):
      return name
  return None


def _result_bucket(text, rules, no_action_rules) -> str:
  """处理结果单行归类：动作桶首命中优先，其次无动作关键词 →「无需处置」，否则 None。"""
  name = _classify_text(text, rules)
  if name is not None:
    return name
  s = _clean_text(text)
  if s and no_action_rules and any(k in s for k in no_action_rules):
    return RESULT_NO_ACTION
  return None


def _aggregate(texts: list, rules, no_action_rules=None) -> dict:
  """文本列表 → 单标签归类计数。占比分母＝有值文本数（已归类 + 未归类）。

  传了 `no_action_rules`（结果桶专用）时：动作桶首命中优先，未命中动作但命中
  无动作关键词归「无需处置」（仍算可归类，不占「未归类」）。
  """
  order = [name for name, _ in rules]
  if no_action_rules is not None and RESULT_NO_ACTION not in order:
    order.append(RESULT_NO_ACTION)
  counts = {}
  empty = 0
  unclassified = 0
  unc_samples = {}
  for raw in texts:
    text = str(raw or '').strip()
    if not text:
      empty += 1
      continue
    if no_action_rules is not None:
      name = _result_bucket(text, rules, no_action_rules)
    else:
      name = _classify_text(text, rules)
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
  return {
    'items': items,
    '总数': total,
    '未标注': empty,
    '可归类': classified,
    '未归类': unclassified,
    '未归类占比': _pct(unclassified, non_empty) if non_empty else 0,
    '未归类样例': samples,
  }


def _is_high_level(raw) -> bool:
  return _level_of(raw) in ('0级', '1级')


def _scope_top(texts: list, limit: int = SCOPE_TOP) -> dict:
  """影响范围按标点切分 → 计数 Top N。"""
  counts = {}
  non_empty = 0
  total_tokens = 0
  for raw in texts:
    s = str(raw or '').strip()
    if not s:
      continue
    non_empty += 1
    for tok in _SCOPE_SPLIT.split(s):
      tok = tok.strip()
      if not tok:
        continue
      counts[tok] = counts.get(tok, 0) + 1
      total_tokens += 1
  items = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
  return {
    'items': [{'name': k, 'count': c, 'share': _pct(c, total_tokens)} for k, c in items],
    'n_with_scope': non_empty,
    'n_tokens': total_tokens,
  }


def _desc_stats(texts: list) -> dict:
  filled = [str(t or '').strip() for t in texts if str(t or '').strip()]
  total = len(texts)
  avg = round(sum(len(t) for t in filled) / len(filled), 1) if filled else 0
  return {
    'filled': len(filled), 'total': total,
    'fill_pct': _pct(len(filled), total), 'avg_len': avg,
  }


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


def _case_of(no: str, fields: dict, item: dict) -> dict:
  park = _park_name(item.get('park'), no)
  return {
    '编号': no,
    '事件名称': _clip(fields.get('事件名称'), 60),
    '级别': _level_of(fields.get('级别')) or '—',
    '园区': park or '—',
    '原因摘要': _clip(fields.get('原因分析'), _TRUNC['原因摘要']),
    '结果摘要': _clip(fields.get('处理结果'), _TRUNC['结果摘要']),
  }


def _pick_case(t_rows: list) -> dict | None:
  """挑描述/原因/结果最完整的一条作典型案例。"""
  best = None
  best_score = -1
  for no, fields, item in t_rows:
    score = sum(len(str(fields.get(k) or '').strip())
                for k in ('事件描述', '原因分析', '处理结果'))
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
  """按数据信号确定性拼接该事件类别的针对性建议（至少 1 条、不硬凑）。"""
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


def _topic_text(valid: list, stats: dict | None) -> list[dict]:
  """事件类别 Top10：用同一 event_topic_of 归详情 → 原因/结果 Top5 + 典型案例 + 建议。"""
  topic_stats = (stats or {}).get('event_topics') or {}
  top_types = [t for t in (topic_stats.get('types') or [])
               if t.get('count') and t.get('name') not in ('其他', '未标注')]
  top_types = top_types[:TOPIC_TEXT_TOP]
  if not top_types:
    return []
  by_topic = {}
  for no, fields, item in valid:
    _, topic = event_topic_of(fields.get('事件名称'))
    by_topic.setdefault(topic, []).append((no, fields, item))
  out = []
  for t in top_types:
    name = str(t.get('name') or '')
    t_rows = by_topic.get(name) or []
    if not t_rows:
      continue
    n = len(t_rows)
    cause = _aggregate([f.get('原因分析') for _, f, _ in t_rows], EVENT_CAUSE_RULES)
    result = _aggregate([f.get('处理结果') for _, f, _ in t_rows], EVENT_RESULT_RULES,
                        NO_ACTION_RULES)
    # 类别内占比分母＝该类详情单数，与堆叠图（Top5 + 其余 + 未归类 = n）口径一致
    cause_items = [{'name': i['name'], 'count': i['count'], 'share': _pct(i['count'], n)}
                   for i in cause['items']]
    result_items = [{'name': i['name'], 'count': i['count'], 'share': _pct(i['count'], n)}
                    for i in result['items']]
    cause_unc = cause['未归类'] + cause['未标注']
    result_unc = result['未归类'] + result['未标注']
    hl_n = sum(1 for _, f, _ in t_rows if _is_high_level(f.get('级别')))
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
    out.append(entry)
  return out


def _park_advice(entry: dict) -> list[str]:
  out = []
  type_items = (entry.get('type_mix') or {}).get('items') or []
  causes = entry.get('causes') or []
  if type_items:
    top = type_items[0]
    if top['name'] not in ('其他', '未标注'):
      hint = _CAUSE_ADVICE.get(causes[0]['name']) if causes else ''
      tail = f'，常见原因为「{causes[0]["name"]}」，建议{hint}' if hint else ''
      out.append(f'主导事件类别为「{top["name"]}」（占 {top["share"]}%）{tail}')
    else:
      out.append(f'主导分类为「{top["name"]}」（占 {top["share"]}%），'
                 '建议完善该园区常见事件名称填写')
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
  """全量详情行按园区聚合：类别构成、原因/结果 Top3、0–1 级占比、与整体差异、建议。"""
  topic_stats = (stats or {}).get('event_topics') or {}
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
      _, topic = event_topic_of(f.get('事件名称'))
      type_counts[topic] = type_counts.get(topic, 0) + 1
    type_sorted = sorted(type_counts.items(), key=lambda kv: (-kv[1], kv[0]))
    type_items = [{'name': k, 'count': c, 'share': _pct(c, n)}
                  for k, c in type_sorted[:TOPIC_EXTRA_TOP]]
    type_all = [{'name': k, 'count': c, 'share': _pct(c, n)} for k, c in type_sorted]
    rest_n = sum(c for _, c in type_sorted[TOPIC_EXTRA_TOP:])
    cause = _aggregate([f.get('原因分析') for f in fields_list], EVENT_CAUSE_RULES)
    result = _aggregate([f.get('处理结果') for f in fields_list], EVENT_RESULT_RULES,
                        NO_ACTION_RULES)
    hl_n = sum(1 for f in fields_list if _is_high_level(f.get('级别')))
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
  topic_stats = (stats or {}).get('event_topics') or {}
  total = int(topic_stats.get('total') or 0) or n
  types = [t for t in (topic_stats.get('types') or []) if int(t.get('count') or 0) > 0]
  analysis = []
  if types:
    top3 = '、'.join(f'{t["name"]}（{t.get("share", 0)}%）' for t in types[:3])
    analysis.append(f'事件类别前三位：{top3}')
  if cause.get('items'):
    top = cause['items'][0]
    analysis.append(f'主要原因「{top["name"]}」占 {top["share"]}%')
  if result.get('items'):
    top = result['items'][0]
    analysis.append(f'主要处理结果「{top["name"]}」占 {top["share"]}%')
  hl_n = sum(1 for _, f, _ in valid if _is_high_level(f.get('级别')))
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
  other_n = int(topic_stats.get('other_n') or 0)
  if other_n > 0:
    names = '、'.join(f'{k}（{c}）' for k, c in (topic_stats.get('other_top_names') or [])[:5])
    tail = f'，高频名称：{names}' if names else ''
    rule_advice.append(f'事件名称归「其他」{other_n} 条（占 {_pct(other_n, total)}%）{tail}，'
                       '建议评估是否新增事件类别或规范事件名称填写')
  else:
    rule_advice.append('事件名称填写完整，无归「其他」的单')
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
    rule_advice.append(f'处理结果未说明 {r_unc} 条（占 {result.get("未归类占比", 0)}%），'
                       f'高频文本：{samples}，建议规范处理结果填写')
  else:
    rule_advice.append('处理结果填写完整，无未归类文本')

  return {
    'cause_unclassified_samples': cause.get('未归类样例') or [],
    'result_unclassified_samples': result.get('未归类样例') or [],
    'analysis': analysis,
    'advice': advice,
    'rule_advice': rule_advice,
  }


def _rose_matrices(valid: list, stats: dict | None) -> dict:
  """全量事件类别（非 Top10、无「其余」）× 原因桶 / 结果桶的玫瑰图矩阵。

  行顺序固定：专业顺序（EVENT_TOPIC_GROUPS）→ 规则表顺序（EVENT_TOPIC_RULES）→ 名称；
  原因图未标注并入「未归类」、结果图空文本另列「未标注」；可选列有值才追加（按 dict 汇总后统一补齐）。
  """
  topic_stats = (stats or {}).get('event_topics') or {}
  g_order = list(EVENT_TOPIC_GROUPS)
  rule_order = {t: k for k, (t, _, _) in enumerate(EVENT_TOPIC_RULES)}
  topic_group = {t: g for t, g, _ in EVENT_TOPIC_RULES}

  def _topic_idx(t):
    name = str(t.get('name') or '')
    g = str(t.get('group') or topic_group.get(name) or '')
    gi = g_order.index(g) if g in g_order else len(g_order)
    return (gi, rule_order.get(name, len(rule_order)), name)

  all_types = [t for t in (topic_stats.get('types') or [])
               if t.get('count') and t.get('name') != '未标注']
  all_types.sort(key=_topic_idx)
  by_topic = {}
  for _, fields, _ in valid:
    _, topic = event_topic_of(fields.get('事件名称'))
    by_topic.setdefault(topic, []).append(fields)

  rows_, cause_rows, result_rows = [], [], []
  for t in all_types:
    name = str(t.get('name') or '')
    t_fields = by_topic.get(name) or []
    if not t_fields:
      continue
    rows_.append(name)
    c_cnt, r_cnt = {}, {}
    for f in t_fields:
      c_txt = _clean_text(f.get('原因分析'))
      c_hit = (_classify_text(c_txt, EVENT_CAUSE_RULES) if c_txt else None) or RESULT_UNKNOWN
      c_cnt[c_hit] = c_cnt.get(c_hit, 0) + 1
      r_txt = _clean_text(f.get('处理结果'))
      if not r_txt:
        r_hit = '未标注'
      else:
        r_hit = _result_bucket(r_txt, EVENT_RESULT_RULES, NO_ACTION_RULES) or RESULT_UNKNOWN
      r_cnt[r_hit] = r_cnt.get(r_hit, 0) + 1
    cause_rows.append(c_cnt)
    result_rows.append(r_cnt)

  cause_cols = [name for name, _ in EVENT_CAUSE_RULES]
  if any(r.get(RESULT_UNKNOWN) for r in cause_rows):
    cause_cols.append(RESULT_UNKNOWN)
  result_cols = [name for name, _ in EVENT_RESULT_RULES] + [RESULT_NO_ACTION]
  for extra in (RESULT_UNKNOWN, '未标注'):
    if any(r.get(extra) for r in result_rows):
      result_cols.append(extra)
  return {
    'n': len(rows_),
    'rows': rows_,
    'cause': {
      'cols': cause_cols,
      'matrix': [[int(r.get(c, 0)) for c in cause_cols] for r in cause_rows],
    },
    'result': {
      'cols': result_cols,
      'matrix': [[int(r.get(c, 0)) for c in result_cols] for r in result_rows],
    },
  }


def analyze(rows, stats: dict | None = None, spec=None) -> dict:
  """全量详情行 → 原因/结果归类、影响范围 Top、描述填写率、分事件类别共性、园区与整体分析。

  `rows` = `fetch_row_details` 返回的 rows（含可能失败的行）。
  0 条有效详情 → `available=False`，渲染与解读据此退化成一句说明。
  """
  valid, failed = _valid_rows(rows)
  n = len(valid)
  if n == 0:
    return {'available': False, 'n_details': 0, 'failed_n': failed}
  fields_list = [f for _, f, _ in valid]
  cause = _aggregate([f.get('原因分析') for f in fields_list], EVENT_CAUSE_RULES)
  result = _aggregate([f.get('处理结果') for f in fields_list], EVENT_RESULT_RULES,
                      NO_ACTION_RULES)
  topic_text = _topic_text(valid, stats)
  parks = _park_block(valid, stats)
  return {
    'available': True,
    'n_details': n,
    'failed_n': failed,
    'cause': cause,
    'result': result,
    'scope_top': _scope_top([f.get('影响范围') for f in fields_list]),
    'desc': _desc_stats([f.get('事件描述') for f in fields_list]),
    'topic_text': topic_text,
    'parks': parks,
    'rose': _rose_matrices(valid, stats),
    'overall': _overall_block(valid, stats, cause, result, parks),
  }
