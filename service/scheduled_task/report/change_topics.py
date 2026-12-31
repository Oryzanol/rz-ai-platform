"""变更「事项归类与归因」分析（年度变更，纯标准库、确定性、0 LLM）。

口径（2026-12-30 精简）：只按**变更名称**（`projectName`）做变更事项类别归类（全量列表数据，
0 额外取数、不拉全量详情）——「变更原因」文本与变更名称高度重叠且需要全量详情取数，
已移除。关键词**首命中**归类，未命中归「其他」，名称为空记「未标注」。
主分组维度 = 变更类型（计划型变更 / 非计划型变更 / 紧急变更；`modifyTypeV2` 优先、
`modifyType` 兜底，未标注单独成组）。

关键词归类只是词面启发式、不做语义理解；`analysis` / `advice` 由平台按本章数据
确定性规则触发，非模型判断。规则表是内部统计逻辑，不直接展示给报告读者。
"""

from collections import Counter

from service.scheduled_task.report.common import _pct, filter_window_rows

CHANGE_TYPE_ORDER = ('计划型变更', '非计划型变更', '紧急变更')
_TYPE_LABEL = {1: '计划型变更', 2: '非计划型变更', 3: '紧急变更'}
UNKNOWN = '未标注'
OTHER = '其他'
_SAMPLE_TOP = 5
_CLIP = 60

# ---- 变更名称（projectName）→ 变更事项类别（规则表内部使用，不在报告里展示） ----------------
CHANGE_ITEM_RULES = (
  ('故障处置', ('故障', '抢修', '应急', '异常', '修复', '恢复', '损坏', '失效', '告警', '缺陷')),
  ('扩容改造', ('扩容', '改造', '升级', '割接', '迁移', '新增', '上线', '部署', '更新', '切换',
             '加装', '建设', '安装', '优化', '上架', '增容')),
  ('上电停送电', ('上电', '下电', '加电', '断电', '送电', '启停', '停机', '开机', '关机',
              '重启', '加开', '开启', '关闭', '倒闸')),
  ('测试演练', ('测试', '演练', '压载', '验证', '试运行', '普查', '排查', '培训')),
  ('配置调整', ('参数', '配置', '整定', '调整', '设置', '修改', '策略', '阈值', '调优', '调试')),
  ('维护保养', ('维护', '维保', '保养', '巡检', '检查', '清洁', '清洗', '滤网', '除尘', '例检',
             '检测', '轮转', '轮换', '校时', '校准', '更换', '替换', '加油', '补充', '置换',
             '充放冷', '放水', '排水', '检修', '大修', '药剂', '水样')),
  ('安全消防', ('整改', '隐患', '安全', '合规', '消防', '灭火', '消火栓', '火灾', '报警系统')),
)
# 类别 → 含义（只展示含义，不展示关键词）
CHANGE_ITEM_MEANINGS = {
  '故障处置': '设备/系统故障、异常或抢修引发的变更',
  '扩容改造': '扩容、改造、升级、割接、部署、新增类变更',
  '上电停送电': '机柜/设备上电、下电、启停、开关操作',
  '测试演练': '测试、压载、验证、排查与演练培训',
  '配置调整': '参数整定、配置修改、阈值与策略调整',
  '维护保养': '计划性维护保养、巡检检测、更换与清洗',
  '安全消防': '安全隐患整改、消防与安全合规类',
  OTHER: '不属于上述类别的变更',
  UNKNOWN: '变更名称为空',
}

# 变更事项类别 → 一句改进建议（确定性）
_ITEM_ADVICE = {
  '故障处置': '复盘故障根因，把可预见的抢修前置为预防性维护或技术改造',
  '扩容改造': '纳入年度扩容/改造计划并做好割接窗口与回退预案',
  '上电停送电': '与客户/业务侧对齐上下电计划，尽量前置到计划变更窗口',
  '测试演练': '按计划开展测试演练并留存记录',
  '配置调整': '固化参数整定/配置变更的复核与留痕',
  '维护保养': '保持周期性维护计划的执行与质量验证',
  '安全消防': '持续跟踪隐患整改与安全合规要求',
}


def _type_of(row: dict) -> str:
  raw = row.get('modifyTypeV2')
  try:
    code = int(float(str(raw).strip()))
  except (TypeError, ValueError):
    code = None
  if code in _TYPE_LABEL:
    return _TYPE_LABEL[code]
  legacy = str(row.get('modifyType') or '').strip()
  if legacy in _TYPE_LABEL.values():
    return legacy
  return UNKNOWN


def _classify(text, rules, fallback):
  """关键词首命中归类；文本为空返回 None（由调用方记「未标注」）。"""
  t = str(text or '').strip().lower()
  if not t:
    return None
  for label, keywords in rules:
    for kw in keywords:
      if kw in t:
        return label
  return fallback


def _item_of(row: dict) -> str:
  name = str(row.get('projectName') or '').strip()
  if not name:
    return UNKNOWN
  return _classify(name, CHANGE_ITEM_RULES, OTHER)


def _clip(text: str, limit: int = _CLIP) -> str:
  s = ' '.join(str(text or '').split())
  return s if len(s) <= limit else s[:limit] + '…'


def _order_cols(counter: Counter, order: list[str]) -> list[str]:
  cols = [c for c in order if counter.get(c)]
  for c in counter:
    if c not in cols and counter[c]:
      cols.append(c)
  return cols


def _matrix(rows_names: list[str], cols: list[str],
            row_labels: list[str], col_labels: list[str]) -> list[list[int]]:
  idx_row = {n: i for i, n in enumerate(rows_names)}
  idx_col = {n: j for j, n in enumerate(cols)}
  m = [[0] * len(cols) for _ in rows_names]
  for r, c in zip(row_labels, col_labels):
    i, j = idx_row.get(r), idx_col.get(c)
    if i is not None and j is not None:
      m[i][j] += 1
  return m


def _rows(counter: Counter, order: list[str], base: int) -> list[dict]:
  """按单量降序（同量按规则顺序），用于展示与「主类别」判断；图表列序另用 `_order_cols`。"""
  idx = {n: i for i, n in enumerate(order)}
  names = sorted((c for c in order if counter.get(c)),
                 key=lambda c: (-counter[c], idx.get(c, len(order))))
  return [{'name': c, 'count': int(counter[c]), 'pct': _pct(counter[c], base)}
          for c in names]


def analyze(list_rows, detail_rows=None, stats: dict | None = None) -> dict:
  """列表变更名称 → 按变更类型的事项归类、口径样例与确定性建议。

  `detail_rows` 保留入参位（旧调用方兼容），本模块不再使用（不取全量详情）。
  """
  list_rows = filter_window_rows(list_rows, stats)
  total = len(list_rows)
  if not total:
    return {'available': False, 'n_list': 0, 'types': [], 'item': {},
            'matrix_item': {}, 'analysis': [], 'advice': []}

  rows_by_type: dict[str, list[dict]] = {t: [] for t in CHANGE_TYPE_ORDER}
  for r in list_rows:
    rows_by_type.setdefault(_type_of(r), []).append(r)
  type_names = [t for t in CHANGE_TYPE_ORDER if rows_by_type.get(t)]
  if rows_by_type.get(UNKNOWN):
    type_names.append(UNKNOWN)

  item_order = [n for n, _ in CHANGE_ITEM_RULES] + [OTHER, UNKNOWN]
  item_counter = Counter()

  types_out = []
  for t in type_names:
    t_rows = rows_by_type[t]
    n = len(t_rows)
    labels = [_item_of(r) for r in t_rows]
    item_counter.update(labels)
    ic = Counter(labels)
    items = _rows(ic, item_order, n)
    top_name = items[0]['name'] if items else ''
    case = None
    for r, lab in zip(t_rows, labels):
      name = str(r.get('projectName') or '').strip()
      if name and lab == top_name:
        case = {'ticketNo': str(r.get('ticketNo') or '').strip(),
                '项目名称': _clip(name)}
        break
    types_out.append({
      'name': t, 'count': n, 'pct': _pct(n, total),
      'items': items, 'case': case,
    })

  other_names = Counter(str(r.get('projectName') or '').strip() for r in list_rows
                        if _item_of(r) == OTHER)
  other_samples = [{'text': _clip(k), 'count': v}
                   for k, v in other_names.most_common(_SAMPLE_TOP)]
  classified_item = total - item_counter.get(OTHER, 0) - item_counter.get(UNKNOWN, 0)
  item_block = {
    'rows': _rows(item_counter, item_order, total),
    'classified': classified_item, 'cov_pct': _pct(classified_item, total),
    'other_n': item_counter.get(OTHER, 0),
    'other_samples': other_samples,
    'unknown_n': item_counter.get(UNKNOWN, 0),
  }

  item_cols = _order_cols(item_counter, item_order)
  row_item_labels, col_item_labels = [], []
  for t in type_names:
    for r in rows_by_type[t]:
      row_item_labels.append(t)
      col_item_labels.append(_item_of(r))
  matrix_item = {'rows': type_names, 'cols': item_cols,
                 'matrix': _matrix(type_names, item_cols, row_item_labels, col_item_labels)}

  # ---- 确定性分析 + 建议 ----
  analysis, advice = [], []
  top_items = item_block['rows'][:3]
  if top_items:
    analysis.append('整体变更事项：' + '、'.join(
      f'{r["name"]}（{r["pct"]}%）' for r in top_items))
  for t in types_out:
    items = [r for r in t['items'] if r['name'] not in (OTHER, UNKNOWN)]
    if not items:
      continue
    top = items[0]
    analysis.append(f'{t["name"]}以「{top["name"]}」为主（{top["pct"]}%）')
    hint = _ITEM_ADVICE.get(top['name'])
    if hint and t['name'] != UNKNOWN:
      advice.append(f'{t["name"]}（占 {t["pct"]}%）以「{top["name"]}」为主：{hint}')
  return {
    'available': True,
    'n_list': total,
    'types': types_out,
    'item': item_block,
    'matrix_item': matrix_item,
    'analysis': analysis,
    'advice': advice,
  }
