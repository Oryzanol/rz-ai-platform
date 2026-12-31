"""首页导论 —— 给领导的一页纸结论（纯标准库，0 次 LLM）。

为什么需要：领导只看首页。年度故障报告在封面与目录之间加一块导论，把「规模 / 压力 /
瓶颈 / 下一年度建议」讲到一页纸上。

约束（跟 risks.py / highlights.py 同口径）：

- **100% 确定性**：全部取自 `stats` / `details` 里已经算好的数字与文案，不重新读记录、
  不新增取数、不调 LLM；
- **绝不硬编码示例数字**：示例里那些 `2527 / 49.7% / 953 …` 只是给口径，实际值一律来自入参，
  改入参数字跟着变；
- **缺数据就省略那句话/那段**：任一分句的输入缺失（None / 分母 0）整句不写，不编、不补 0；
  入参为 `{}` 也不报错（端到端快照会传 `details={}`）。

纯标准库 + `common` 里的格式化助手，服务端与单测都能直接调用。
"""
from .common import _pct_text, _trim0

# 超时原因桶 → 导论里的业务短语（桶名来自 overdue.py 的 _CAUSE_ORDER）。
_CAUSE_PHRASES = {
  '实际处置耗时较长': '现场排查维修耗时较长',
  '等待外部支持': '备件 / 厂家等待、外部施工配合',
  '处置完成未及时关单': '修复后验收关单滞后',
  '至今未关单': '超时后至今未关单',
}

def _num(value):
  try:
    return float(value)
  except (TypeError, ValueError):
    return None


def _int(value):
  num = _num(value)
  return int(num) if num is not None else None


def _year_of(stats: dict) -> str:
  window = stats.get('window') or {}
  cur = window.get('cur') or []
  if isinstance(cur, (list, tuple)) and cur:
    return str(cur[0] or '')[:4]
  return ''


def _scale_phrase(pct):
  """按同比增幅给出规模定性句；无同比数据返回空串（不猜）。"""
  if pct is None:
    return ''
  if abs(pct) <= 5:
    return '总体故障规模基本稳定'
  return '总体故障规模有所扩大' if pct > 0 else '总体故障规模有所下降'


def _overview(stats: dict, year: str) -> str:
  total = _int(stats.get('total'))
  sentences = []
  if total is not None:
    label = f'{year} 年' if year else '本年'
    scale = f'{label}共受理故障工单 {_trim0(total)} 起'
    mom = stats.get('mom') or {}
    pct = _num(mom.get('pct'))
    if pct is not None:
      if round(pct, 1) == 0:
        scale += '，同比持平'
      elif pct > 0:
        scale += f'，同比增加 {_pct_text(abs(pct))}'
      else:
        scale += f'，同比减少 {_pct_text(abs(pct))}'
    sentences.append(scale + '。')
    verdict = _scale_phrase(pct)
    if verdict:
      sentences.append(verdict + '。')

  q = stats.get('quality') or {}
  risk = stats.get('risk') or {}
  clauses = []
  over6 = _num(q.get('over_6h_rate'))
  if over6 is not None:
    clauses.append(f'超 6 小时工单占比 {_pct_text(over6)}')
  rep_n = _int(q.get('repeat_n'))
  rep_rate = _num(q.get('repeat_rate'))
  if rep_n is not None and rep_rate is not None:
    clauses.append(f'重复故障涉及 {rep_n} 单、占 {_pct_text(rep_rate)}')
  elif rep_n is not None:
    clauses.append(f'重复故障涉及 {rep_n} 单')
  open_n = _int(risk.get('open_n'))
  high_open = _int(risk.get('high_open_n'))
  if open_n is not None and high_open is not None:
    clauses.append(f'未关闭故障 {open_n} 单，其中高风险未关闭 {high_open} 单')
  elif open_n is not None:
    clauses.append(f'未关闭故障 {open_n} 单')
  elif high_open is not None:
    clauses.append(f'高风险未关闭 {high_open} 单')
  if clauses:
    sentences.append('处理时效和重复故障仍有压力：' + '，'.join(clauses) + '。')
  return ''.join(sentences)


def _bottleneck(stats: dict, details: dict) -> str:
  causes = [r for r in (
    ((details.get('overdue') or {}).get('breakdown') or {}).get('causes') or {}
  ).get('rows') or []
    if isinstance(r, dict) and _int(r.get('overdue_n')) and r.get('bucket') != '未标注']
  causes.sort(key=lambda r: -(_int(r.get('overdue_n')) or 0))
  cause_phrases = [_CAUSE_PHRASES.get(str(r.get('bucket') or ''), str(r.get('bucket') or ''))
                   for r in causes[:3]]
  cause_phrases = [p for p in cause_phrases if p]

  equips, seen = [], set()
  for item in stats.get('repeat') or []:
    name = str((item or {}).get('equipment') or '').strip()
    if name and name not in seen:
      seen.add(name)
      equips.append(name)
    if len(equips) >= 4:
      break

  if cause_phrases and equips:
    return ('主要瓶颈不是单纯现场修复，而是' + '、'.join(cause_phrases)
            + '，以及' + '、'.join(equips) + '等重复问题缺乏根治闭环。')
  if cause_phrases:
    return '主要瓶颈不是单纯现场修复，而是' + '、'.join(cause_phrases) + '。'
  if equips:
    return '主要瓶颈在于' + '、'.join(equips) + '等重复问题缺乏根治闭环。'
  return ''


def _actions(stats: dict) -> list[str]:
  q = stats.get('quality') or {}
  risk = stats.get('risk') or {}
  high_open = _int(risk.get('high_open_n'))
  long_n = _int(risk.get('long_n'))
  bits = []
  if high_open is not None:
    bits.append(f'高风险未关闭 {high_open} 单')
  if long_n is not None:
    bits.append(f'超 3 天停滞 {long_n} 单')
  a1 = '清理高风险未关闭和超 3 天停滞工单'
  a1 += f'（当前{"、".join(bits)}），优先解除处置停滞。' if bits else '，优先解除处置停滞。'

  rep_bits = []
  rep_n = _int(q.get('repeat_n'))
  rep_classes = _int(q.get('repeat_classes'))
  rep_rate = _num(q.get('repeat_rate'))
  if rep_n is not None:
    rep_bits.append(f'重复故障 {rep_n} 单')
  if rep_classes is not None:
    rep_bits.append(f'涉及 {rep_classes} 类设备')
  if rep_rate is not None:
    rep_bits.append(f'占 {_pct_text(rep_rate)}')
  a2 = '对 Top 重复设备建立「根因 — 措施 — 验收 — 复发」闭环'
  a2 += f'（{"、".join(rep_bits)}），避免同类问题反复发生。' if rep_bits else '。'

  a3 = '拆分响应、等待、修复、验收和关单时长，定位处理时效瓶颈。'
  a4 = ('补齐信息系统侧设备资产、业务影响、备件和人员负载数据，'
        '使故障分析从单量统计升级为可靠性、成本和 SLA 管理。')
  return [a1, a2, a3, a4]


def _change_scale_phrase(pct):
  """变更单量定性句（中性：单量只反映活动规模，增减不直接判好坏）；无同比返回空串。"""
  if pct is None:
    return ''
  if abs(pct) <= 5:
    return '总体变更规模基本稳定'
  return '总体变更规模有所扩大' if pct > 0 else '总体变更规模有所收缩'


def _change_overview(stats: dict, year: str) -> str:
  total = _int(stats.get('total'))
  sentences = []
  if total is not None:
    label = f'{year} 年' if year else '本年'
    scale = f'{label}共受理变更工单 {_trim0(total)} 单'
    mom = stats.get('mom') or {}
    pct = _num(mom.get('pct'))
    if pct is not None:
      if round(pct, 1) == 0:
        scale += '，同比持平'
      elif pct > 0:
        scale += f'，同比增加 {_pct_text(abs(pct))}'
      else:
        scale += f'，同比减少 {_pct_text(abs(pct))}'
    sentences.append(scale + '。')
    verdict = _change_scale_phrase(pct)
    if verdict:
      sentences.append(verdict + '。')

  flow = stats.get('flow') or {}
  approve = flow.get('approve') or {}
  accept = flow.get('accept') or {}
  sched = stats.get('schedule') or {}
  ct = stats.get('change_type') or {}
  op = flow.get('open') or {}
  clauses = []
  ar, cr = _num(approve.get('timeout_rate')), _num(accept.get('timeout_rate'))
  if ar is not None:
    clauses.append(f'审批超时率 {_pct_text(ar)}')
  if cr is not None:
    clauses.append(f'验收超时率 {_pct_text(cr)}')
  on_time = _num(sched.get('on_time_rate'))
  if on_time is not None:
    clauses.append(f'按时完成率 {_pct_text(on_time)}')
  em = _num(ct.get('emergency_rate'))
  if em is not None:
    clauses.append(f'紧急变更占比 {_pct_text(em)}')
  open_n, overdue_n = _int(op.get('n')), _int(op.get('overdue_n'))
  if open_n is not None:
    seg = f'未关闭变更 {open_n} 单'
    if overdue_n is not None:
      seg += f'（其中已过计划结束时间 {overdue_n} 单）'
    clauses.append(seg)
  if clauses:
    sentences.append('时效和闭环情况：' + '，'.join(clauses) + '。')
  return ''.join(sentences)


def _change_bottleneck(stats: dict) -> str:
  flow = stats.get('flow') or {}
  approve = flow.get('approve') or {}
  accept = flow.get('accept') or {}
  op = flow.get('open') or {}
  q = stats.get('quality') or {}
  time_bits = []
  ar, cr = _num(approve.get('timeout_rate')), _num(accept.get('timeout_rate'))
  if ar is not None:
    time_bits.append(f'审批超时率 {_pct_text(ar)}')
  if cr is not None:
    time_bits.append(f'验收超时率 {_pct_text(cr)}')
  segs = []
  if time_bits:
    segs.append('、'.join(time_bits) + ' 是流程时效的主要压力')
  open_n, overdue_n = _int(op.get('n')), _int(op.get('overdue_n'))
  if open_n is not None:
    seg = f'未关闭变更 {open_n} 单'
    if overdue_n is not None:
      seg += f'（其中已过计划结束时间 {overdue_n} 单）'
    rows = [r for r in (op.get('rows') or []) if isinstance(r, dict)
            and (_num(r.get('超期天数')) or 0) > 0]
    parks, stages = {}, {}
    for r in rows:
      p = str(r.get('园区') or '').strip()
      s = str(r.get('阶段') or '').strip()
      if p:
        parks[p] = parks.get(p, 0) + 1
      if s:
        stages[s] = stages.get(s, 0) + 1
    if parks:
      park = max(parks.items(), key=lambda kv: (kv[1], kv[0]))[0]
      seg += f'，超期最严重的单集中在{park}'
      if stages:
        stage = max(stages.items(), key=lambda kv: (kv[1], kv[0]))[0]
        seg += f'（以{stage}为主）'
    segs.append(seg)
  rej_n, rej_rate = _int(q.get('reject_n')), _num(q.get('reject_rate'))
  if rej_n is not None and rej_n > 0:
    seg = f'驳回单 {rej_n} 单'
    if rej_rate is not None:
      seg += f'（占 {_pct_text(rej_rate)}）'
    segs.append(seg)
  if not segs:
    return ''
  return '主要瓶颈集中在：' + '；'.join(segs) + '。'


def _change_actions(stats: dict) -> list[str]:
  flow = stats.get('flow') or {}
  op = flow.get('open') or {}
  approve = flow.get('approve') or {}
  accept = flow.get('accept') or {}
  q = stats.get('quality') or {}
  ct = stats.get('change_type') or {}
  bits = []
  overdue_n = _int(op.get('overdue_n'))
  if overdue_n is not None:
    bits.append(f'已超期未关闭 {overdue_n} 单')
  rej_n = _int(q.get('reject_n'))
  if rej_n is not None and rej_n > 0:
    bits.append(f'驳回单 {rej_n} 单')
  a1 = '清理已超期未关闭和驳回状态的积压变更单'
  a1 += f'（当前{"、".join(bits)}），优先解除流程停滞。' if bits else '，优先解除流程停滞。'

  time_bits = []
  ar, cr = _num(approve.get('timeout_rate')), _num(accept.get('timeout_rate'))
  if ar is not None:
    time_bits.append(f'审批超时率 {_pct_text(ar)}')
  if cr is not None:
    time_bits.append(f'验收超时率 {_pct_text(cr)}')
  a2 = '压缩审批与验收环节时长'
  a2 += (f'（当前{"、".join(time_bits)}），对超时单建立分级提醒与复核。'
         if time_bits else '，对超时单建立分级提醒与复核。')

  plan_bits = []
  em_rate = _num(ct.get('emergency_rate'))
  un_rate = _num(ct.get('unplanned_rate'))
  if em_rate is not None:
    plan_bits.append(f'紧急变更占比 {_pct_text(em_rate)}')
  if un_rate is not None:
    plan_bits.append(f'非计划型占比 {_pct_text(un_rate)}')
  a3 = '提高变更计划性、压降非计划 / 紧急变更占比'
  a3 += (f'（当前{"、".join(plan_bits)}），把临时抢修尽量前置为计划变更。'
         if plan_bits else '。')

  a4 = ('补齐阶段流转、审批 / 验收时长与变更结果数据，'
        '使变更分析从单量统计升级为流程时效与计划性管理。')
  return [a1, a2, a3, a4]


def build_intro(stats: dict, details: dict, spec) -> dict:
  """组装首页导论（`dict`：title/overview/bottleneck/actions）。

  空字段 → 渲染层不输出该块。入参为 `{}` 时返回空串字段 + 4 条建议，不报错。
  """
  stats = stats or {}
  details = details or {}
  year = _year_of(stats)
  if getattr(spec, 'ticket', '') == 'change':
    return {
      'title': '导论',
      'overview': _change_overview(stats, year),
      'bottleneck': _change_bottleneck(stats),
      'actions': _change_actions(stats),
    }
  return {
    'title': '导论',
    'overview': _overview(stats, year),
    'bottleneck': _bottleneck(stats, details),
    'actions': _actions(stats),
  }
