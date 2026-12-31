"""年度变更「紧急变更分析」「高风险变更分析」统计（纯标准库、确定性、0 LLM）。

口径（用户 2026-12-30 确认）：
- **紧急变更** = 列表 `modifyTypeV2 == 3`（紧急变更）；**高风险变更** = `ticketType == 3`（高风险）。
  两章各自独立统计（两集合有重叠，不去重）。
- 只做**结构化可数**的事实：分布、审批/实施/闭环指标、详情字段填写率与字数、变更方案引用
  标准流程（`MOP`/`SOP`/`标准操作流程`/`操作票` 简单包含）、「变更原因」原文高频项；
  **不对长文本做语义/关键词判定**。
- 高风险章做**全量复核**：对每张高风险单逐项核 8 个硬条件，汇总通过率并给出未通过清单。
"""

import ast
import asyncio
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from service.scheduled_task.report import change_topics
from service.scheduled_task.report.common import _pct, filter_window_rows, park_label_of

SPECIALTY_LABEL = {1: '供配电', 2: '制冷', 4: '智能化', 8: '其他'}
LEVEL_LABEL = {1: '低风险', 2: '中风险', 3: '高风险'}
TYPE_LABEL = {1: '计划型变更', 2: '非计划型变更', 3: '紧急变更'}
UNKNOWN = '未标注'
_SPECIALTY_ORDER = ('供配电', '制冷', '智能化', '其他', UNKNOWN)
_TYPE_ORDER = ('计划型变更', '非计划型变更', '紧急变更', UNKNOWN)
_LEVEL_ORDER = ('低风险', '中风险', '高风险', UNKNOWN)
_MONTH_LABELS = [f'{m}月' for m in range(1, 13)]
_CST = timezone(timedelta(hours=8))
_TOP_N = 10
_REVIEW_TOP = 20
_TEXT_FIELDS = ('变更方案', '风险识别', '风险控制措施', '回退方案', '执行内容')
_STD_REF_KEYS = ('mop', 'sop', '标准操作流程', '操作票')


def _num(value):
  try:
    v = float(str(value).strip())
  except (TypeError, ValueError):
    return None
  return v if v == v else None


def _int_code(value):
  v = _num(value)
  return int(v) if v is not None and v.is_integer() else None


def _type_of(row: dict) -> str:
  code = _int_code(row.get('modifyTypeV2'))
  if code in TYPE_LABEL:
    return TYPE_LABEL[code]
  legacy = str(row.get('modifyType') or '').strip()
  if legacy in TYPE_LABEL.values():
    return legacy
  return UNKNOWN


def _level_of(row: dict) -> str:
  code = _int_code(row.get('ticketType'))
  return LEVEL_LABEL.get(code, UNKNOWN)


def _specialty_of(row: dict) -> str:
  code = _int_code(row.get('specialty'))
  return SPECIALTY_LABEL.get(code, UNKNOWN)


def _ts_ms(value):
  v = _num(value)
  return int(v) if v is not None and v > 0 else None


def _month_of(ms):
  if ms is None:
    return None
  return datetime.fromtimestamp(ms / 1000.0, tz=_CST).month


def _pctl(values: list, q: float):
  """线性插值分位数（纯 Python）；空列表返回 None。"""
  if not values:
    return None
  vs = sorted(values)
  if len(vs) == 1:
    return round(vs[0], 1)
  pos = (len(vs) - 1) * q
  lo = int(pos)
  hi = min(lo + 1, len(vs) - 1)
  frac = pos - lo
  return round(vs[lo] * (1 - frac) + vs[hi] * frac, 1)


def _median(values: list):
  return _pctl(values, 0.5)


def _parse_accept(raw):
  """`checkBeginApprove` / `checkEndApprove` 字符串（Python 字面量）→ (minutes, timeout_flag)。"""
  s = str(raw or '').strip()
  if not s:
    return None, None
  try:
    obj = ast.literal_eval(s) if s[:1] in '{[' else s
  except (ValueError, SyntaxError):
    return None, None
  if not isinstance(obj, dict):
    return None, None
  ms = _num(obj.get('approveTime'))
  minutes = round(ms / 60000.0, 1) if ms is not None and ms > 0 else None
  raw_to = obj.get('timeOut')
  flag = raw_to if isinstance(raw_to, bool) else None
  return minutes, flag


def _window_end_day(stats):
  """统计期末自然日（与 `change_compute._open_block` 同口径：计划结束日严格早于它才算超期）。"""
  cur = ((stats or {}).get('window') or {}).get('cur') or []
  if len(cur) >= 2:
    try:
      return datetime.strptime(str(cur[1])[:10], '%Y-%m-%d').date()
    except ValueError:
      return None
  return None


def _is_reject(row: dict) -> bool:
  return _int_code(row.get('status')) == 2 or _int_code(row.get('stage')) == -1


def _is_closed(row: dict) -> bool:
  return _int_code(row.get('stage')) == 5


def _is_open(row: dict) -> bool:
  # 与 change_compute `stage != 5` 同口径：阶段缺失视为未关闭
  return _int_code(row.get('stage')) != 5


def _on_time(row: dict):
  """返回 True（按时）/ False（延迟）/ None（计划/实施时间缺失或非法，不参与分母）。

  与 `change_compute._timing` 同口径：计划窗口需 ss/se>0 且 se>=ss；实际需 es/ee>0 且 ee>=es。
  """
  ss, se = _ts_ms(row.get('scheduledStartTime')), _ts_ms(row.get('scheduledEndTime'))
  es, ee = _ts_ms(row.get('executeStartTime')), _ts_ms(row.get('executeEndTime'))
  if ss is None or se is None or se < ss:
    return None
  if es is None or ee is None or ee < es:
    return None
  return ee <= se


def _detail_map(detail_rows) -> dict:
  out = {}
  for r in detail_rows or []:
    if not isinstance(r, dict) or r.get('error'):
      continue
    no = str(r.get('ticketNo') or '').strip()
    if no and no not in out:
      out[no] = r.get('fields') or {}
  return out


def _top_rows(counter: Counter, n: int, top: int, clip: int = 40) -> list[dict]:
  out = []
  for name, cnt in counter.most_common(top):
    if not cnt:
      continue
    text = ' '.join(str(name).split())
    if len(text) > clip:
      text = text[:clip] + '…'
    out.append({'name': text, 'count': int(cnt), 'pct': _pct(cnt, n)})
  return out


def _text_block(sub, det: dict) -> dict:
  """详情文本字段：填写率 + 字数中位数 + 变更方案引用标准流程占比。"""
  n = len(sub)
  with_det = 0
  stats = {k: {'filled': 0, 'chars': []} for k in _TEXT_FIELDS}
  std_ref = 0
  for r in sub:
    no = str(r.get('ticketNo') or '').strip()
    f = det.get(no)
    if f is None:
      continue
    with_det += 1
    for k in _TEXT_FIELDS:
      text = str(f.get(k) or '').strip()
      if text:
        stats[k]['filled'] += 1
        stats[k]['chars'].append(len(text))
    scheme = str(f.get('变更方案') or '').lower()
    if any(kw in scheme for kw in _STD_REF_KEYS):
      std_ref += 1
  out = {'n': n, 'with_detail': with_det, 'std_ref_n': std_ref,
         'std_ref_rate': _pct(std_ref, with_det) if with_det else None, 'fields': {}}
  for k in _TEXT_FIELDS:
    ch = stats[k]['chars']
    out['fields'][k] = {
      'filled': stats[k]['filled'],
      'fill_rate': _pct(stats[k]['filled'], n) if n else None,
      'chars_p50': _median(ch),
    }
  return out


def _metrics(sub) -> dict:
  """审批 / 驳回 / 实施 / 闭环 指标（纯列表数据）。"""
  n = len(sub)
  approve_mins, timeout_base, timeout_n = [], 0, 0
  accept_n = 0
  rejected = 0
  open_n = 0
  closed_n = 0
  on_time_n, on_time_base, late_n = 0, 0, 0
  actual_mins, lead_mins = [], []
  for r in sub:
    mins, flag = _parse_accept(r.get('checkBeginApprove'))
    if mins is not None:
      approve_mins.append(mins)
    if flag is not None:
      timeout_base += 1
      timeout_n += 1 if flag else 0
    amins, _ = _parse_accept(r.get('checkEndApprove'))
    if amins is not None:
      accept_n += 1
    if _is_reject(r):
      rejected += 1
    if _is_closed(r):
      closed_n += 1
    if _is_open(r):
      open_n += 1
    ot = _on_time(r)
    if ot is not None:
      on_time_base += 1
      on_time_n += 1 if ot else 0
      late_n += 0 if ot else 1
      es, ee = _ts_ms(r.get('executeStartTime')), _ts_ms(r.get('executeEndTime'))
      if es is not None and ee is not None and ee >= es:
        actual_mins.append((ee - es) / 60000.0)
    ct, sst = _ts_ms(r.get('createTime')), _ts_ms(r.get('scheduledStartTime'))
    if ct is not None and sst is not None:
      lead_mins.append((sst - ct) / 60000.0)
  return {
    'n': n,
    'approve_p50': _pctl(approve_mins, 0.5), 'approve_p90': _pctl(approve_mins, 0.9),
    'approve_timeout_n': timeout_n,
    'approve_timeout_rate': _pct(timeout_n, timeout_base) if timeout_base else None,
    'accept_n': accept_n,
    'reject_n': rejected, 'reject_rate': _pct(rejected, n) if n else None,
    'open_n': open_n, 'open_rate': _pct(open_n, n) if n else None,
    'closed_n': closed_n, 'closed_rate': _pct(closed_n, n) if n else None,
    'on_time_n': on_time_n, 'on_time_base': on_time_base,
    'on_time_rate': _pct(on_time_n, on_time_base) if on_time_base else None,
    'late_n': late_n, 'late_rate': _pct(late_n, on_time_base) if on_time_base else None,
    'actual_p50': _pctl(actual_mins, 0.5), 'actual_p90': _pctl(actual_mins, 0.9),
    'lead_p50': _pctl(lead_mins, 0.5), 'lead_p90': _pctl(lead_mins, 0.9),
  }


def _park_rows(sub, total: int) -> list[dict]:
  c = Counter(park_label_of(r.get('companyName')) or UNKNOWN for r in sub)
  rows = [{'name': k, 'count': int(v), 'pct': _pct(v, total)}
          for k, v in c.most_common() if k]
  return rows


def _dist_rows(sub, fn, order, total: int) -> list[dict]:
  c = Counter(fn(r) for r in sub)
  return [{'name': k, 'count': int(c[k]), 'pct': _pct(c[k], total)}
          for k in order if c.get(k)]


def _month_counts(sub) -> list[int]:
  out = [0] * 12
  for r in sub:
    m = _month_of(_ts_ms(r.get('scheduledStartTime')))
    if m:
      out[m - 1] += 1
  return out


def _review_block(sub, det: dict) -> dict:
  """高风险变更全量复核：逐单核 8 个硬条件，各项独立统计通过率（不合并总体未通过率）。"""
  labels = ('风险评估已填写', '回退方案已填写', '变更方案已填写', '审批未超时',
            '按时完成', '已验收', '已关闭', '未驳回')
  fail_counts = Counter()
  for r in sub:
    no = str(r.get('ticketNo') or '').strip()
    f = det.get(no) or {}
    _, to_flag = _parse_accept(r.get('checkBeginApprove'))
    amins, _ = _parse_accept(r.get('checkEndApprove'))
    checks = (
      bool(str(f.get('风险识别') or '').strip()),
      bool(str(f.get('回退方案') or '').strip()),
      bool(str(f.get('变更方案') or '').strip()),
      to_flag is False,
      _on_time(r) is True,
      amins is not None,
      _is_closed(r),
      not _is_reject(r),
    )
    for label, ok in zip(labels, checks):
      if not ok:
        fail_counts[label] += 1
  n = len(sub)
  return {
    'items': [{'label': label, 'pass': n - fail_counts.get(label, 0),
               'fail': fail_counts.get(label, 0),
               'pass_rate': _pct(n - fail_counts.get(label, 0), n) if n else None}
              for label in labels],
  }


def _specialty_scene(sub, det: dict, total: int) -> list[dict]:
  """重点场景（按专业）：单量/类型/高频项目/按时/未关闭/驳回/审批超时。"""
  out = []
  for sp in _SPECIALTY_ORDER:
    ss = [r for r in sub if _specialty_of(r) == sp]
    if not ss:
      continue
    m = _metrics(ss)
    names = Counter(' '.join(str(r.get('projectName') or '').split()) for r in ss
                    if str(r.get('projectName') or '').strip())
    out.append({
      'name': sp, 'count': len(ss), 'pct': _pct(len(ss), total),
      'types': _dist_rows(ss, _type_of, _TYPE_ORDER, len(ss)),
      'top_names': _top_rows(names, len(ss), 5),
      'on_time_rate': m['on_time_rate'],
      'approve_timeout_rate': m['approve_timeout_rate'],
      'reject_n': m['reject_n'], 'open_n': m['open_n'],
    })
  return out


def _summarize(sub, det: dict, total: int, kind: str, stats) -> dict:
  n = len(sub)
  if not n:
    return {'available': False, 'n': 0}
  names = Counter(' '.join(str(r.get('projectName') or '').split()) for r in sub
                  if str(r.get('projectName') or '').strip())
  items = Counter(change_topics._item_of(r) for r in sub)
  out = {
    'available': True,
    'n': n,
    'pct': _pct(n, total) if total else None,
    'specialty': _dist_rows(sub, _specialty_of, _SPECIALTY_ORDER, n),
    'parks': _park_rows(sub, n),
    'types': _dist_rows(sub, _type_of, _TYPE_ORDER, n),
    'levels': _dist_rows(sub, _level_of, _LEVEL_ORDER, n),
    'months': _month_counts(sub),
    'month_labels': list(_MONTH_LABELS),
    'items': _top_rows(items, n, len(items)),
    'top_names': _top_rows(names, n, _TOP_N),
    'metrics': _metrics(sub),
    'text': _text_block(sub, det),
  }
  end_day = _window_end_day(stats)
  overdue_n = 0
  if end_day is not None:
    for r in sub:
      if _is_open(r):
        se = _ts_ms(r.get('scheduledEndTime'))
        if se is not None:
          se_day = datetime.fromtimestamp(se / 1000.0, tz=_CST).date()
          if se_day < end_day:
            overdue_n += 1
  out['metrics']['overdue_open_n'] = overdue_n
  if kind == 'urgent':
    rc = Counter(' '.join(str((det.get(str(r.get('ticketNo') or '').strip()) or {})
                             .get('变更原因') or '').split())
                 for r in sub)
    rc = Counter({k: v for k, v in rc.items() if k})
    out['reasons'] = _top_rows(rc, n, _TOP_N, clip=60)
    out['reason_filled_n'] = sum(
      1 for r in sub
      if str((det.get(str(r.get('ticketNo') or '').strip()) or {})
             .get('变更原因') or '').strip())
  if kind == 'high':
    out['scenes'] = _specialty_scene(sub, det, n)
    out['review'] = _review_block(sub, det)
  return out


_LEVEL_RANK = {'初级': 1, '中级': 2, '高级': 3}
_PERSONNEL_LEVELS = ('中风险', '高风险')


def split_names(text) -> list[str]:
  """实施人字段（多字段拼接成「张三；李四」）→ 去重姓名列表。"""
  out: list[str] = []
  for part in re.split(r'[；;、,，\s]+', str(text or '')):
    name = part.strip()
    if name and name not in ('无', '暂无', '—', '-') and name not in out:
      out.append(name)
  return out


def _lookup_entry(level_map: dict, name: str, park: str):
  """取 (level, status)；兼容「直接存等级字符串」的旧格式（status 记 ok）。"""
  ent = (level_map or {}).get((name, park)) or (level_map or {}).get((name, ''))
  if isinstance(ent, dict):
    return str(ent.get('level') or ''), str(ent.get('status') or 'unknown')
  if ent:
    return str(ent), 'ok'
  return '', 'unknown'


def match_person_level(names: list[str], level_map: dict, park: str = '') -> str:
  """中/高风险实施人职级判定：最高职级 ≥ 中级 → 符合；仅初级 → 不符合；其余 → 无法判定。"""
  if not names:
    return '未注明'
  ranks = []
  for n in names:
    lv, _status = _lookup_entry(level_map, n, park)
    if lv in _LEVEL_RANK:
      ranks.append(_LEVEL_RANK[lv])
  if any(r >= 2 for r in ranks):
    return '符合'
  if ranks:
    return '不符合'
  return '无法判定'


async def resolve_person_levels(detail_rows, list_rows, *, resolver=None) -> dict:
  """中/高风险变更实施人 → 职级映射 `{(name, park): level}`（综合管理平台人员档案，fail-open）。

  `park` 为园区短名（如「廊坊」，用于重名消歧）；`resolver(name, park)` 可注入（测试用）。
  """
  from service.scheduled_task.change_notice import people

  det = _detail_map(detail_rows)
  park_by_no = {
    str(r.get('ticketNo') or '').strip():
      (park_label_of(r.get('companyName')) or '').replace('园区', '')
    for r in list_rows or []
  }
  pairs: list[tuple[str, str]] = []
  for r in list_rows or []:
    if _level_of(r) not in _PERSONNEL_LEVELS:
      continue
    no = str(r.get('ticketNo') or '').strip()
    park = park_by_no.get(no, '')
    for name in split_names((det.get(no) or {}).get('实施人') or ''):
      if (name, park) not in pairs:
        pairs.append((name, park))
  if not pairs:
    return {}
  resolve_fn = resolver or (
    lambda n, p: _default_resolve(people, n, p))
  sem = asyncio.Semaphore(8)

  async def one(name: str, park: str) -> tuple[tuple[str, str], dict]:
    async with sem:
      try:
        level, status = await asyncio.wait_for(resolve_fn(name, park), timeout=20)
      except Exception:  # noqa: BLE001 —— 单人失败不拖垮统计
        level, status = '', 'unknown'
      return (name, park), {'level': level or '', 'status': status or 'unknown'}

  results = await asyncio.gather(*(one(n, p) for n, p in pairs))
  return dict(results)          # {(name, park): {'level': '中级'|'', 'status': 'ok|none|unknown'}}


async def _default_resolve(people, name: str, park: str) -> tuple[str, str]:
  return people.resolve(await people.lookup(name), park)


def _person_display(name: str, level_map: dict, park: str) -> str:
  """实施人 → 「姓名（职级）」；未取到等级的统称「无等级」。"""
  lv, _status = _lookup_entry(level_map, name, park)
  return f'{name}（{lv}）' if lv else f'{name}（无等级）'


def _personnel_block(rows: list[dict], det: dict, level_map: dict | None) -> dict:
  """中/高风险变更实施人职级匹配统计（符合 / 不符合 / 无法判定 / 未注明）+ 非符合清单。"""
  level_map = level_map or {}
  by_level = []
  issues = []
  agg = {'n': 0, 'covered': 0, '符合': 0, '不符合': 0, '无法判定': 0, '未注明': 0,
         'multi_n': 0}
  for label in _PERSONNEL_LEVELS:
    sub = [r for r in rows if _level_of(r) == label]
    stat = {'name': label, 'n': len(sub), 'covered': 0, '符合': 0, '不符合': 0,
            '无法判定': 0, '未注明': 0, 'multi_n': 0}
    for r in sub:
      no = str(r.get('ticketNo') or '').strip()
      park = (park_label_of(r.get('companyName')) or '').replace('园区', '')
      names = split_names((det.get(no) or {}).get('实施人') or '')
      if names:
        stat['covered'] += 1
      if len(names) >= 2:
        stat['multi_n'] += 1
      m = match_person_level(names, level_map, park)
      stat[m] += 1
      if m != '符合':
        people_txt = '、'.join(
          _person_display(n, level_map, park) for n in names
        ) or '未填写'
        issues.append({
          'ticketNo': no, 'level': label, 'match': m,
          'park': park or UNKNOWN, 'specialty': _specialty_of(r),
          'projectName': str(r.get('projectName') or '').strip(),
          'people': people_txt,
        })
    decidable = stat['符合'] + stat['不符合']
    stat['符合率'] = _pct(stat['符合'], decidable) if decidable else None
    stat['multi_rate'] = _pct(stat['multi_n'], stat['n']) if stat['n'] else None
    by_level.append(stat)
    for k in agg:
      agg[k] += stat[k]
  decidable = agg['符合'] + agg['不符合']
  agg['符合率'] = _pct(agg['符合'], decidable) if decidable else None
  agg['multi_rate'] = _pct(agg['multi_n'], agg['n']) if agg['n'] else None
  agg['name'] = '合计'
  issues.sort(key=lambda x: (0 if x['match'] == '不符合' else 1, x['ticketNo']))
  return {
    'available': agg['n'] > 0,
    'rule': '中/高风险变更实施人须至少含 1 名中级及以上人员（取实施人最高职级判定）',
    'by_level': by_level,
    'total': agg,
    'issues': issues,
  }


def is_urgent(row: dict) -> bool:
  return _type_of(row) == '紧急变更'


def is_high(row: dict) -> bool:
  return _level_of(row) == '高风险'


def is_mid(row: dict) -> bool:
  return _level_of(row) == '中风险'


def analyze(list_rows, detail_rows=None, stats: dict | None = None,
            level_map: dict | None = None) -> dict:
  rows = filter_window_rows(list_rows, stats)
  if not rows:
    return {'available': False, 'total': 0,
            'urgent': {'available': False, 'n': 0},
            'high': {'available': False, 'n': 0}}
  det = _detail_map(detail_rows)
  urgent = [r for r in rows if _type_of(r) == '紧急变更']
  high = [r for r in rows if _level_of(r) == '高风险']
  return {
    'available': True,
    'total': len(rows),
    'urgent': _summarize(urgent, det, len(rows), 'urgent', stats),
    'high': _summarize(high, det, len(rows), 'high', stats),
    'personnel': _personnel_block(rows, det, level_map),
  }
