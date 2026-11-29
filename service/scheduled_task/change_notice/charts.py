"""日常变更统计 → 三张分析图合成一张（飞书群推送用）。

数据源与 xlsx「统计概览」同源（`xlsx._overview_from_rows`），把 Excel 原生图表的三张
（各园区变更类型堆叠柱 / 执行状态占比环形 / 各园区变更单量柱）**合成一张横向三栏图**，
按严重度 / 语义重配色。

**本图按用户要求标注数值**（堆叠分段值 / 环形计数与占比 / 柱顶合计）—— 这是本分析图
的特例；其余图表（报告图、xlsx 原生图表）仍不加标签。图下统计表已撤（明细表已含列合计）。
"""

import io
import math
from pathlib import Path

import matplotlib

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

from service.scheduled_task.change_notice import xlsx  # noqa: E402

_FONT_PATH = Path(__file__).resolve().parents[3] / 'assets' / 'fonts' / 'wqy-microhei.ttc'
_FONT_NAME = None


def _setup_font() -> None:
  """显式加载仓库内中文字体（不依赖系统 fontconfig），只做一次。"""
  global _FONT_NAME
  if _FONT_NAME is not None:
    return
  font_manager.fontManager.addfont(str(_FONT_PATH))
  _FONT_NAME = font_manager.FontProperties(fname=str(_FONT_PATH)).get_name()
  plt.rcParams['font.family'] = _FONT_NAME
  plt.rcParams['axes.unicode_minus'] = False


# 类型按严重度用冷→暖协调色阶；状态用语义色（完成绿 / 进行中蓝 / 取消灰）
_TYPE_COLORS = {
  '临时新增紧急变更': '#C0392B',
  '高风险变更': '#E67E22',
  '中风险变更': '#3B7BBF',
  '低风险变更': '#7FB3D5',
  '未标注': '#B0B7C3',
}
_STATUS_COLORS = {'已完成': '#2A9D6E', '进行中': '#3B7BBF', '已取消': '#B0B7C3'}
_TOTAL_COLOR = '#2A6F97'
_GRID = '#E3E8EF'


def _clean_axes(ax) -> None:
  for side in ('top', 'right'):
    ax.spines[side].set_visible(False)
  ax.spines['left'].set_color(_GRID)
  ax.spines['bottom'].set_color(_GRID)
  ax.yaxis.grid(True, color=_GRID, linewidth=0.8)
  ax.set_axisbelow(True)


def _int_ticks(ax) -> None:
  from matplotlib.ticker import MaxNLocator
  ax.yaxis.set_major_locator(MaxNLocator(integer=True))


def _placeholder(title: str, period: str) -> bytes:
  _setup_font()
  fig, ax = plt.subplots(figsize=(10, 1.6))
  ax.axis('off')
  head = f'{title or "变更统计概览"} · {period}' if period else (title or '变更统计概览')
  ax.text(0.5, 0.62, head, ha='center', va='center', fontsize=15,
          fontweight='bold', color='#134b70')
  ax.text(0.5, 0.22, '本日无变更记录。', ha='center', va='center',
          fontsize=12, color='#6b7a8d')
  buf = io.BytesIO()
  fig.savefig(buf, format='png', dpi=170, bbox_inches='tight')
  plt.close(fig)
  return buf.getvalue()


def overview_to_bytes(rows: list[dict], title: str = '', period: str = '') -> bytes:
  """把统计明细渲染成三张分析图 + 图下统计表的一张 PNG（字节流）。

  图上标数值（分段值 / 环形计数与占比 / 柱顶合计），图下附园区 × 维度统计表。
  """
  ov_rows = xlsx._overview_from_rows(rows)
  if not ov_rows:
    return _placeholder(title, period)

  _setup_font()
  ov_rows = sorted(ov_rows, key=lambda r: (-int(r.get('合计', 0) or 0), r.get('园区', '')))
  parks = [r.get('园区', '') for r in ov_rows]

  from service.scheduled_task.change_notice.build import STATUS_ORDER, TYPE_ORDER
  fig = plt.figure(figsize=(16, 5.6))
  gs = fig.add_gridspec(1, 3, width_ratios=[1.5, 1, 1])
  ax1 = fig.add_subplot(gs[0, 0])
  ax2 = fig.add_subplot(gs[0, 1])
  ax3 = fig.add_subplot(gs[0, 2])

  # ① 各园区变更类型分布（堆叠柱 + 分段数值）
  dark_text = {'低风险变更', '未标注'}
  park_totals = [max(1, int(r.get('合计', 0) or 0)) for r in ov_rows]
  bottoms = [0] * len(parks)
  for kind in TYPE_ORDER:
    vals = [int(r.get(kind, 0) or 0) for r in ov_rows]
    ax1.bar(range(len(parks)), vals, bottom=bottoms,
            color=_TYPE_COLORS[kind], label=kind, width=0.6)
    for i, v in enumerate(vals):
      if not v:
        continue
      color = '#1f2937' if kind in dark_text else 'white'
      if v / park_totals[i] < 0.05:
        # 极薄的分段放不下白字：挪到柱右侧，避免压住相邻分段
        ax1.text(i + 0.33, bottoms[i] + v / 2, str(v), ha='left', va='center',
                 fontsize=9, color='#1f2937')
      else:
        ax1.text(i, bottoms[i] + v / 2, str(v), ha='center', va='center', fontsize=9,
                 color=color)
    bottoms = [b + v for b, v in zip(bottoms, vals)]
  ax1.set_title('各园区变更类型分布', fontsize=13, color='#134b70')
  ax1.set_xticks(range(len(parks)))
  ax1.set_xticklabels(parks)
  _int_ticks(ax1)
  _clean_axes(ax1)

  # ② 执行状态占比（环形 + 计数与占比）
  status_vals = [sum(int(r.get(s, 0) or 0) for r in ov_rows) for s in STATUS_ORDER]
  keep = [(s, v) for s, v in zip(STATUS_ORDER, status_vals) if v > 0]
  if keep:
    labels = [s for s, _ in keep]
    vals = [v for _, v in keep]
    total = sum(vals) or 1
    wedges, _, autotexts = ax2.pie(
      vals, colors=[_STATUS_COLORS[s] for s in labels],
      startangle=90, counterclock=False, pctdistance=0.79,
      autopct=lambda p: f'{int(round(p / 100 * total))} ({p:.0f}%)',
      textprops={'fontsize': 9},
      wedgeprops={'width': 0.42, 'edgecolor': 'white', 'linewidth': 1.5})
    for wedge, txt, label in zip(wedges, autotexts, labels):
      if (wedge.theta2 - wedge.theta1) / 360.0 < 0.05:
        # 极窄扇区放不下环内标签：挪到环外，深色字
        ang = math.radians((wedge.theta1 + wedge.theta2) / 2)
        txt.set_position((1.14 * math.cos(ang), 1.14 * math.sin(ang)))
        txt.set_color('#1f2937')
      else:
        txt.set_color('#1f2937' if label == '已取消' else 'white')
    ax2.legend(labels, loc='lower center', bbox_to_anchor=(0.5, -0.14),
               ncol=len(labels), frameon=False, fontsize=10)
  ax2.set_title('执行状态占比', fontsize=13, color='#134b70')

  # ③ 各园区变更单量（柱 + 柱顶合计）
  totals = [int(r.get('合计', 0) or 0) for r in ov_rows]
  ax3.bar(range(len(parks)), totals, color=_TOTAL_COLOR, width=0.5)
  for i, t in enumerate(totals):
    ax3.text(i, t, str(t), ha='center', va='bottom', fontsize=10, color='#134b70')
  ax3.set_ylim(0, (max(totals) if totals else 1) * 1.18)
  ax3.set_title('各园区变更单量', fontsize=13, color='#134b70')
  ax3.set_xticks(range(len(parks)))
  ax3.set_xticklabels(parks)
  _int_ticks(ax3)
  _clean_axes(ax3)

  ax1.legend(loc='lower center', bbox_to_anchor=(0.5, -0.24), ncol=len(TYPE_ORDER),
             frameon=False, fontsize=9)

  buf = io.BytesIO()
  fig.savefig(buf, format='png', dpi=170, bbox_inches='tight', facecolor='white')
  plt.close(fig)
  return buf.getvalue()


def _fit_width(img, width: int):
  from PIL import Image
  if img.width == width:
    return img
  ratio = width / img.width
  return img.resize((width, max(1, round(img.height * ratio))), Image.LANCZOS)


def combine_to_bytes(analysis_png: bytes, table_png: bytes,
                     gap: int = 28, width: int | None = None) -> bytes:
  """把分析图（上）与明细表（下）纵向拼成一张 PNG：等宽、白底、中间留白。

  宽度取两张图中较窄的那张（只缩不放，避免放大发虚）。"""
  from PIL import Image
  a = Image.open(io.BytesIO(analysis_png)).convert('RGB')
  t = Image.open(io.BytesIO(table_png)).convert('RGB')
  target = width or min(a.width, t.width)
  a = _fit_width(a, target)
  t = _fit_width(t, target)
  canvas = Image.new('RGB', (target, a.height + gap + t.height), 'white')
  canvas.paste(a, (0, 0))
  canvas.paste(t, (0, a.height + gap))
  out = io.BytesIO()
  canvas.save(out, format='PNG')
  return out.getvalue()


def combined_to_bytes(rows: list[dict], title: str = '', period: str = '',
                      gap: int = 28) -> bytes:
  """分析图 + 分组明细表合成一张（daily 推送用）。"""
  from service.scheduled_task.change_notice import png
  return combine_to_bytes(overview_to_bytes(rows, title, period),
                          png.to_bytes(rows, title, period), gap=gap)

