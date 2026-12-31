"""故障「超时工单」分析（详情口径）：频繁超时接单人统计 + 超时单进展归纳。

两件事共用同一份超时清单（`stats['overdue']`，来自列表 `faultHandlingTime`）：
1. `build_handlers` —— 把超时单与详情里的「受理人」左连接，统计经常超时的接单人；
   纯函数、零 I/O。受理人**只在详情接口有**（列表没有该字段），故详情覆盖率不足时
   不臆造超时率，只列超时单数。
2. `summarize` —— 一次模型调用，逐单归纳超时单的故障进展（处置过程/原因分析/处置总结），
   **超时单 ≤ 10 条全量、> 10 条按超时时长分段抽检（覆盖各量级，最多 10 单）**，
   输出结构化 `{rows, summary}`（逐单：关键过程 / 是否闭环 + 一句总结），供渲染成表。

形态照 `impact.py`/`risks.py`：整段失败一律 fail-open（返回空/不可用），绝不让报告失败。
"""

import bisect
import json
import logging
import re

from service.scheduled_task.report.common import _pct, park_label_of

logger = logging.getLogger(__name__)

HANDLER_MIN_N = 10         # 经常超时：超时单数 ≥ 10 才入表（两单就入表等于列全部人）
COVERAGE_THRESHOLD = 0.9   # 详情覆盖率 ≥ 90% 才给「承办总数 / 超时率」
MIN_SUMMARY_SAMPLES = 3    # 可归集进展的详情 < 3 条 → 跳过 AI
_SUMMARY_FIELD_MAX = 800   # 单条故障进展截断
_SUMMARY_BUDGET = 24000    # 汇总载荷总字符预算（物理上限）
_SUMMARY_MAX_TICKETS = 10  # 超时单 ≤ 10 全量分析；> 10 按超时时长分段抽检，最多 10 单
# 分段边界（分钟）：6-12h / 12-24h / 24-48h / 48-72h / >72h，首段自超时阈值 6h 起
_STRATA_MIN = (720, 1440, 2880, 4320)

_UNANNOTATED = '未标注'


def _overdue_list(stats: dict) -> list[dict]:
  return list((stats or {}).get('overdue', {}).get('all') or [])


def _detail_rows(details: dict) -> list[dict]:
  return [r for r in ((details or {}).get('rows') or []) if not r.get('error')]


_UNIT_MARKERS = ('监控大厅', '中控室', '数据中心', '分部', '机房', '园区')
_CJK_NAME = re.compile(r'^[\u4e00-\u9fff]{2,4}$')


def _split_handlers(text: str) -> list[str]:
  """把自由文本受理人拆成去重后的 token 列表（切分 + 去尾随数字）。"""
  out: list[str] = []
  for part in re.split(r'[、/，,;；\s]+', str(text or '')):
    tok = re.sub(r'\d+$', '', part.strip())
    if tok and tok not in out:
      out.append(tok)
  return out


def _is_person(token: str) -> bool:
  """是否为可归因的个人姓名：值守单元（含机构字样）不算，其余 2–4 汉字或带「·」算。"""
  if any(m in token for m in _UNIT_MARKERS):
    return False
  if '·' in token:
    return True
  return bool(_CJK_NAME.match(token))


def _row_key(item: dict) -> str:
  """详情/超时清单行的身份键：优先 `ticketId`（同编号多单各算一单），缺省回退 `ticketNo`。"""
  tid = str((item or {}).get('ticketId') or '').strip()
  if tid:
    return tid
  return str((item or {}).get('ticketNo') or '').strip()


def _handler_tokens(details: dict) -> dict[str, tuple[list[str], list[str]]]:
  """记录键 → (人名 tokens, 值守单元 tokens)（仅详情取到且受理人非空的行）。"""
  out: dict[str, tuple[list[str], list[str]]] = {}
  for row in _detail_rows(details):
    key = _row_key(row)
    raw = str((row.get('fields') or {}).get('受理人') or '').strip()
    if not key or not raw:
      continue
    tokens = _split_handlers(raw)
    out[key] = ([t for t in tokens if _is_person(t)],
                [t for t in tokens if not _is_person(t)])
  return out


def _detail_ticket_nos(details: dict) -> set[str]:
  return {_row_key(r) for r in _detail_rows(details) if _row_key(r)}


def _detail_counts(details: dict) -> dict[str, int]:
  """人名 → 其全部详情单量（算超时率的分母；多人串按人各计 1）。"""
  counts: dict[str, int] = {}
  for persons, _units in _handler_tokens(details).values():
    for p in persons:
      counts[p] = counts.get(p, 0) + 1
  return counts


def build_handlers(stats: dict, details: dict) -> dict:
  """超时单 × 详情受理人 → 经常超时的接单人表。

  受理人是自由文本（多人串 / 值守单元 / 尾随数字），按 token 拆开：人名进 `rows`、
  值守单元单列 `non_person`（非个人，不计入接单人）；同一单多人各计 1 次。
  只统计**能归因到受理人**的超时单；详情有行但受理人字段为空的归「未标注」，
  详情根本没取到的既不归因、也不进「未标注」（那是没查，不是没填）。
  详情覆盖率 = 有受理人（人名/值守单元）的超时单数 / 超时单总数；≥90% 才给
  「承办总数 / 超时率」，否则只给超时单数。
  """
  overdue = _overdue_list(stats)
  n = len(overdue)
  if not n:
    return {'rows': [], 'non_person': [], 'coverage': 0.0,
            'annotated': False, 'overdue_n': 0, 'person_n': 0, 'min_n': HANDLER_MIN_N}

  tokens_by_no = _handler_tokens(details)
  has_detail = _detail_ticket_nos(details)
  counts: dict[str, int] = {}
  unit_counts: dict[str, int] = {}
  empties = 0
  matched_n = 0
  for row in overdue:
    key = _row_key(row)
    persons, units = tokens_by_no.get(key, ([], []))
    if persons or units:
      matched_n += 1
      for p in persons:
        counts[p] = counts.get(p, 0) + 1
      for u in units:
        unit_counts[u] = unit_counts.get(u, 0) + 1
    elif key in has_detail:
      empties += 1

  coverage = round(matched_n / n, 3)
  annotated = coverage >= COVERAGE_THRESHOLD
  totals = _detail_counts(details) if annotated else {}

  rows = [{
    'handler': h,
    'overdue_n': c,
    'total': totals.get(h) if annotated else None,
    'rate': _pct(c, totals[h]) if annotated and totals.get(h) else None,
  } for h, c in counts.items() if c >= HANDLER_MIN_N]
  rows.sort(key=lambda r: (-r['overdue_n'], r['handler']))
  if empties >= HANDLER_MIN_N:
    rows.append({'handler': _UNANNOTATED, 'overdue_n': empties, 'total': None, 'rate': None})
  non_person = [{'unit': u, 'overdue_n': c}
                for u, c in unit_counts.items() if c >= HANDLER_MIN_N]
  non_person.sort(key=lambda r: (-r['overdue_n'], r['unit']))
  return {'rows': rows, 'non_person': non_person,
          'coverage': coverage, 'annotated': annotated, 'overdue_n': n,
          'person_n': len(counts), 'min_n': HANDLER_MIN_N}


def _has_usable_text(fields: dict) -> bool:
  """详情里是否有可供归集进展的文本（四字段任一非空）。"""
  return any(str((fields or {}).get(k) or '').strip()
             for k in ('处置过程', '原因分析', '处置总结', '处置时间线'))


def _stratified_pick(rows: list[dict], cap: int) -> list[dict]:
  """按超时时长分段轮流各取 1 条（段内保原降序），直到取满 cap 或取尽。

  分段＝6-12h / 12-24h / 24-48h / 48-72h / >72h；`minutes` 缺失归首段兜底。
  避免「只取最长」（长尾多为等备件/等厂家报告的正常等待）漏掉真正异常的单。
  """
  bands: dict[int, list[dict]] = {}
  for r in rows:
    m = r.get('minutes')
    idx = bisect.bisect_right(_STRATA_MIN, float(m)) if m is not None else 0
    bands.setdefault(idx, []).append(r)
  picked: list[dict] = []
  cursors = {k: 0 for k in bands}
  while len(picked) < cap:
    progressed = False
    for k in sorted(bands):
      if len(picked) >= cap:
        break
      i = cursors[k]
      if i < len(bands[k]):
        picked.append(bands[k][i])
        cursors[k] = i + 1
        progressed = True
    if not progressed:
      break
  return picked


def _summary_samples(stats: dict, details: dict) -> list[dict]:
  """喂模型的载荷：超时单 ≤ 10 条全量，> 10 条按超时时长分段抽检（覆盖各量级，最多 10 单）。

  每条含故障名称 + 处置时间线 + 处置进展原文，按总预算截断。
  """
  by_no = {_row_key(r): (r.get('fields') or {}) for r in _detail_rows(details)}
  useful = [r for r in _overdue_list(stats)   # 已按时长降序（见 breakdown_compute._overdue_rows）
            if _has_usable_text(by_no.get(_row_key(r)) or {})]
  if len(useful) > _SUMMARY_MAX_TICKETS:
    useful = _stratified_pick(useful, _SUMMARY_MAX_TICKETS)
  samples = []
  budget = _SUMMARY_BUDGET
  for row in useful:
    no = str(row.get('ticketNo') or '').strip()
    fields = by_no.get(_row_key(row)) or {}
    progress = ' / '.join(p for p in (
      str(fields.get('处置过程') or '').strip(),
      str(fields.get('原因分析') or '').strip(),
      str(fields.get('处置总结') or '').strip()) if p)
    timeline = str(fields.get('处置时间线') or '').strip()[:_SUMMARY_FIELD_MAX]
    if not progress and not timeline:
      continue
    text = progress[:_SUMMARY_FIELD_MAX]
    cost = len(text) + len(timeline)
    if budget - cost < 0 and samples:
      break
    budget -= cost
    samples.append({
      '工单编号': no,
      '故障名称': str(fields.get('故障名称') or row.get('projectName') or '').strip(),
      '设备类型': str(row.get('equipmentType') or '').strip(),
      '发生时间': str(row.get('occurred') or '').strip(),
      '处理时长': str(row.get('readable') or '').strip(),
      '处置时间线': timeline,
      '处置进展': text,
    })
  return samples


_SYSTEM = (
  '你是数据中心运维分析专家。下面给出本期处理时长超过 6 小时（超时）的故障工单'
  '（按超时时长分段抽检、覆盖不同量级；不超过 10 条时全部给出），每条含故障名称、'
  '设备类型、发生时间、处理时长、处置时间线（「时间 处理人：内容」逐条）与处置进展原文。'
  '请逐单**精简**归纳（每单 1~2 句、每格不超过 60 字）：'
  '①「关键过程」：用简洁、客观的话说明时间花在哪、为什么超过 6 小时'
  '（依据时间线/进展里写明的等待、外协、审批等情节判断；原文没写就点到为止，不编造）；'
  '②「超时情况」：从下面四种正式表述里选一种——'
  '「实际处置耗时较长」（真在处理，多点位维修/更换等）、'
  '「等待外部支持」（等备件/等厂家/等审批/观察期等）、'
  '「处置完成未及时关单」（已具备关单条件却长时间未关单）、'
  '「至今未关单」。前两种属正常运行，后两种属流程问题。'
  '不要把时间节点流水账逐条罗列，只说重点。时间节点**只能用处置时间线里给出的时间**，'
  '不得编造原文没有的时间、原因或人员；处置时间线为空时如实概述已写内容。'
  '**只输出一个 JSON 对象**（不要 Markdown、不要任何额外文字），形如：'
  '{"rows":[{"工单编号":"…","故障名称":"…","关键过程":"…","超时情况":"…"}],'
  '"总结":"…"}。rows 与给出的工单一一对应（顺序不限）；总结一句话点出本期主要问题类型'
  '（如「N 单处置完成未及时关单、M 单等待外部支持」）。使用简体中文、表述规范专业。'
)


def _parse_summary(raw: str) -> dict:
  """解析模型 JSON 输出为 `{rows, summary}`；解析失败返回空 dict（fail-open，不影响报告）。

  rows 每项 `{ticketNo, projectName, process, status}`；只保留至少含一个非空字段的行。
  """
  text = (raw or '').strip()
  lo, hi = text.find('{'), text.rfind('}')
  if lo < 0 or hi <= lo:
    return {}
  try:
    data = json.loads(text[lo:hi + 1])
  except (ValueError, TypeError):
    return {}
  if not isinstance(data, dict):
    return {}
  rows = []
  for it in (data.get('rows') or []):
    if not isinstance(it, dict):
      continue
    no = str(it.get('工单编号') or '').strip()
    name = str(it.get('故障名称') or '').strip()
    process = str(it.get('关键过程') or it.get('拖延原因') or '').strip()
    status = str(it.get('超时情况') or it.get('是否闭环') or '').strip()
    if not (no or name or process):
      continue
    rows.append({'ticketNo': no, 'projectName': name,
                 'process': process, 'status': status})
  summary = str(data.get('总结') or '').strip()
  if not rows and not summary:
    return {}
  return {'rows': rows, 'summary': summary}


async def summarize(stats: dict, details: dict) -> dict:
  """逐单归纳超时单的故障进展，返回 `{rows, summary}`；样本不足或调用/解析失败返回空 dict。"""
  samples = _summary_samples(stats, details)
  if len(samples) < MIN_SUMMARY_SAMPLES:
    logger.info('超时单进展归纳跳过：可归集详情仅 %d 条（< %d）', len(samples), MIN_SUMMARY_SAMPLES)
    return {}
  from core.model_gateway import model_gateway
  messages = [{'role': 'system', 'content': _SYSTEM},
              {'role': 'user', 'content': json.dumps(samples, ensure_ascii=False, indent=1)}]
  max_tokens = min(6000, 200 + 220 * len(samples))
  try:
    raw = await model_gateway.chat(messages=messages, temperature=0, max_tokens=max_tokens,
                                   timeout=60, json_mode=True, caller='breakdown_overdue')
  except Exception as exc:  # noqa: BLE001 —— 归纳失败不能拖垮报告
    logger.warning('超时单进展归纳调用失败：%s', str(exc)[:200])
    return {}
  return _parse_summary(raw)


# ── 超时集中度 + 个人/外部原因归类（年度故障专用）────────────────────────────
# 原因桶固定顺序；关键词**首命中**归类（至今未关单 → 流程 → 外部等待 → 现场处置），
# 无可用文本/未命中一律「未标注」（不臆造）。语义词与 `_SYSTEM` 的四类表述对齐。
_CAUSE_ORDER = ('实际处置耗时较长', '等待外部支持', '处置完成未及时关单', '至今未关单', '未标注')
_CAUSE_RULES = (
  ('至今未关单', ('至今未', '尚未关单', '仍未关单', '仍在处理', '处理中')),
  ('处置完成未及时关单', ('未及时关单', '未关单', '未闭环', '未及时关闭', '具备关单')),
  ('等待外部支持', ('厂家', '维保', '外协', '备件', '备品', '供应商', '审批',
                  '观察期', '到货', '外委', '原厂')),
  ('实际处置耗时较长', ('更换', '维修', '排查', '紧固', '加氟', '测试', '校准',
                      '拆卸', '安装', '接线', '逐个', '检修')),
)
_CAUSE_NOTES = {
  '实际处置耗时较长': '现场排查/维修/更换本身耗时，属正常运行处置',
  '等待外部支持': '等备件/厂家/外协/审批，属外部原因，非接单人处置不力',
  '处置完成未及时关单': '已具备关单条件却未及时关单，属流程问题',
  '至今未关单': '超时后至今仍未关单',
  '未标注': '详情未说明具体原因',
}
_CAUSE_PHRASES = {
  '实际处置耗时较长': '超时主因是现场实际处置耗时较长（排查/维修/更换本身耗时），占 {pct}%',
  '等待外部支持': '超时主因是等待外部支持（等备件/厂家/外协/审批），占 {pct}%，非接单人处置不力',
  '处置完成未及时关单': '超时主因是处置完成未及时关单（流程问题），占 {pct}%',
  '至今未关单': '超时主因是至今未关单，占 {pct}%',
}


def _cause_of(text: str) -> str:
  """超时原因首命中归类：按 `_CAUSE_RULES` 顺序首个命中桶，否则「未标注」。"""
  t = str(text or '')
  if not t.strip():
    return _UNANNOTATED
  for bucket, kws in _CAUSE_RULES:
    if any(k in t for k in kws):
      return bucket
  return _UNANNOTATED


def _detail_text_by_no(details: dict) -> dict[str, str]:
  """记录键 → 详情四字段拼接文本（供原因归类）。"""
  out: dict[str, str] = {}
  for row in _detail_rows(details):
    key = _row_key(row)
    if not key:
      continue
    f = row.get('fields') or {}
    out[key] = ' '.join(str(f.get(k) or '') for k in
                        ('处置过程', '原因分析', '处置总结', '处置时间线'))
  return out


def _concentration(counts: dict[str, int], key: str, total: int) -> dict:
  """计数映射 → `{rows:[{key,overdue_n,pct}], top_pct}`（按单量降序、Top3 累计占比）。"""
  rows = [{key: name, 'overdue_n': c, 'pct': _pct(c, total)}
          for name, c in counts.items()]
  rows.sort(key=lambda r: (-r['overdue_n'], r[key]))
  top3 = sum(r['overdue_n'] for r in rows[:3])
  return {'rows': rows, 'top_pct': _pct(top3, total)}


def _breakdown_conclusion(n: int, cause_rows: list[dict], by_park: dict,
                          by_dept: dict, attributed_pct) -> str:
  """确定性 1~2 句结论：超时主因（是否个人处置不力）+ 园区/部门集中度 + 归因覆盖。"""
  parts: list[str] = []
  main = None
  for r in cause_rows:
    if r['bucket'] == _UNANNOTATED:
      continue
    if main is None or r['overdue_n'] > main['overdue_n']:
      main = r
  if main and main['bucket'] in _CAUSE_PHRASES:
    parts.append(_CAUSE_PHRASES[main['bucket']].format(pct=main['pct']))
  dept_rows = by_dept.get('rows') or []
  if dept_rows and dept_rows[0].get('dept') != _UNANNOTATED:
    top = dept_rows[0]
    parts.append(f'超时单最集中的部门是{top["dept"]}（{top["overdue_n"]} 单，占 {top["pct"]}%）')
  park_rows = by_park.get('rows') or []
  if len(park_rows) > 1 and park_rows[0].get('park') != _UNANNOTATED:
    top = park_rows[0]
    parts.append(f'园区集中度最高的是{top["park"]}（{top["overdue_n"]} 单，占 {top["pct"]}%）')
  if not parts:
    return ''
  text = '；'.join(parts) + '。'
  if attributed_pct is not None and attributed_pct < 50:
    text += f'仅 {attributed_pct}% 的超时单详情说明了原因，其余未标注。'
  return text


def build_breakdown(stats: dict, details: dict) -> dict:
  """超时单的园区/部门集中度 + 个人/外部原因归类 + 确定性结论（纯函数、零 I/O）。

  园区/部门取自超时清单行（`company` 经 `park_label_of` 转短名、单园区空则回退
  `window['scope']`；`dc` 部门名），空归「未标注」；占比分母＝超时单总数。
  原因取超时单详情四字段文本首命中归类（`_CAUSE_RULES`），无文本/未命中归「未标注」。
  每桶带 ≤3 个代表单编号；`attributed_pct` 为可归因（非未标注）占比。
  """
  overdue = _overdue_list(stats)
  n = len(overdue)
  if not n:
    return {'available': False}
  scope = str(((stats or {}).get('window') or {}).get('scope') or '').strip()
  park_counts: dict[str, int] = {}
  dept_counts: dict[str, int] = {}
  nested: dict[str, dict[str, int]] = {}
  for row in overdue:
    park = park_label_of(row.get('company')) or scope or _UNANNOTATED
    park_counts[park] = park_counts.get(park, 0) + 1
    dept = str(row.get('dc') or '').strip() or _UNANNOTATED
    dept_counts[dept] = dept_counts.get(dept, 0) + 1
    dept_map = nested.setdefault(park, {})
    dept_map[dept] = dept_map.get(dept, 0) + 1
  by_park = _concentration(park_counts, 'park', n)
  by_dept = _concentration(dept_counts, 'dept', n)
  by_park_dept = {'rows': [
    {'park': park, 'overdue_n': c, 'pct': _pct(c, n),
     'depts': [{'dept': d, 'overdue_n': dc, 'pct': _pct(dc, n)}
               for d, dc in sorted(nested[park].items(),
                                   key=lambda kv: (-kv[1], kv[0]))]}
    for park, c in sorted(park_counts.items(), key=lambda kv: (-kv[1], kv[0]))]}

  texts = _detail_text_by_no(details)
  cause_counts: dict[str, int] = {b: 0 for b in _CAUSE_ORDER}
  samples: dict[str, list[str]] = {b: [] for b in _CAUSE_ORDER}
  attributed = 0
  for row in overdue:
    no = str(row.get('ticketNo') or '').strip()
    bucket = _cause_of(texts.get(_row_key(row), ''))
    cause_counts[bucket] += 1
    if bucket != _UNANNOTATED:
      attributed += 1
    if len(samples[bucket]) < 3 and no:
      samples[bucket].append(no)
  cause_rows = [{'bucket': b, 'overdue_n': cause_counts[b], 'pct': _pct(cause_counts[b], n),
                 'note': _CAUSE_NOTES[b], 'samples': samples[b]}
                for b in _CAUSE_ORDER if cause_counts[b]]
  causes = {'rows': cause_rows, 'attributed_n': attributed,
            'attributed_pct': _pct(attributed, n)}
  conclusion = _breakdown_conclusion(n, cause_rows, by_park, by_dept,
                                     causes['attributed_pct'])
  return {'available': True, 'overdue_n': n, 'by_park': by_park,
          'by_dept': by_dept, 'by_park_dept': by_park_dept,
          'causes': causes, 'conclusion': conclusion}


async def analyze(stats: dict, details: dict) -> dict:
  """编排：接单人统计（确定性）+ 进展归纳（LLM）；单段失败各自降级，整体 fail-open。"""
  try:
    handlers = build_handlers(stats, details)
  except Exception as exc:  # noqa: BLE001
    logger.warning('超时接单人统计失败：%s', str(exc)[:200])
    handlers = {'rows': [], 'non_person': [], 'coverage': 0.0,
                'annotated': False, 'overdue_n': 0, 'person_n': 0,
                'min_n': HANDLER_MIN_N}
  try:
    summary = await summarize(stats, details)
  except Exception as exc:  # noqa: BLE001
    logger.warning('超时单进展归纳失败：%s', str(exc)[:200])
    summary = {}
  try:
    breakdown = build_breakdown(stats, details)
  except Exception as exc:  # noqa: BLE001
    logger.warning('超时集中度/原因归类失败：%s', str(exc)[:200])
    breakdown = {'available': False}
  rows_n = len((summary or {}).get('rows') or [])
  if handlers.get('rows') or rows_n or (summary or {}).get('summary'):
    logger.info('超时分析：接单人 %d 行（覆盖率 %.0f%%），进展归纳 %d 单',
                len(handlers.get('rows') or []), handlers.get('coverage', 0) * 100, rows_n)
  return {'handlers': handlers, 'summary': summary, 'breakdown': breakdown,
          'available': True}
