"""分析报告 PDF 的取回时水印（报告页预览 / 下载 / 对外集成接口共用）。

水印不在生成时烘焙（那样身份行与静态水印网格对不齐），而是在取回 PDF 时用
ReportLab 画 overlay、pypdf 逐页合并：

- 传了 `identity`（报告页预览/下载、当前登录人）：每处水印下方多一行「查阅人：姓名 · 手机后四位 · 日期」
- 不传（对外集成 API）：只画「内部资料，禁止外传」

错位网格：13 行、每行 1 个水印、相邻行横向错开 1/3 列宽（同一水平线不出现两个）。
"""

import io
from datetime import datetime
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.lib.colors import HexColor
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as rl_canvas

from config.settings import settings

WATERMARK_TEXT = '内部资料，禁止外传'
_FONT_NAME = 'RzWm'
_FONT_REGISTERED = False
_WATERMARK_COLOR = HexColor('#134b70')
_ALPHA_STATIC = 0.08
_ALPHA_IDENTITY = 0.12
_STATIC_PT = 26
_IDENTITY_PT = 13
_ROWS = range(-6, 7)


def _ensure_font() -> None:
  global _FONT_REGISTERED
  if not _FONT_REGISTERED:
    pdfmetrics.registerFont(TTFont(_FONT_NAME, settings.RZ_CJK_FONT))
    _FONT_REGISTERED = True


def identity_line(name: str, phone: str, at: datetime) -> str:
  """「查阅人：张三 · 138****5678 · 2026-12-29」；姓名空回退手机号。"""
  name = (name or '').strip()
  phone = (phone or '').strip()
  masked = f'{phone[:3]}****{phone[-4:]}' if len(phone) == 11 else phone
  who = name or masked or '未知用户'
  parts = [who]
  if name and masked:
    parts.append(masked)
  parts.append(at.strftime('%Y-%m-%d'))
  return '查阅人：' + ' · '.join(parts)


def _draw_page(c: rl_canvas.Canvas, w: float, h: float, identity: str) -> None:
  scale = max(w, h) / 842.0
  c.saveState()
  try:
    c.translate(w / 2, h / 2)
    # ReportLab 正角为逆时针（与 CSS rotate(-30deg) 同一方向，即左下→右上）
    c.rotate(30)
    c.setFillColor(_WATERMARK_COLOR)
    for row in _ROWS:
      x = (row % 3 - 1) * 400 * scale
      y = row * 145 * scale
      c.setFillAlpha(_ALPHA_STATIC)
      c.setFont(_FONT_NAME, _STATIC_PT * scale)
      c.drawCentredString(x, y + 14 * scale, WATERMARK_TEXT)
      if identity:
        c.setFillAlpha(_ALPHA_IDENTITY)
        c.setFont(_FONT_NAME, _IDENTITY_PT * scale)
        c.drawCentredString(x, y - 12 * scale, identity)
  finally:
    c.restoreState()


def watermark_pdf(src: Path, *, identity: str = '') -> bytes:
  """读取 PDF，逐页叠加水印后返回新的 PDF 字节。"""
  _ensure_font()
  reader = PdfReader(str(src))
  writer = PdfWriter()
  for page in reader.pages:
    writer.add_page(page)
  # pypdf 7.x 要求先挂到 writer 再 merge_page（对 reader 的 page 直接 merge 会抛 DeprecationError）
  for page in writer.pages:
    w = float(page.mediabox.width)
    h = float(page.mediabox.height)
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(w, h))
    _draw_page(c, w, h, identity)
    c.save()
    buf.seek(0)
    page.merge_page(PdfReader(buf).pages[0])
  out = io.BytesIO()
  writer.write(out)
  return out.getvalue()
