"""通用「表格 HTML → PNG」渲染。

飞书群推送时，在 xlsx 附件之后再发一张表格图片，群里不用下载就能直接看到内容。
链路：HTML(`<table>`) → WeasyPrint 出 PDF → pypdfium2 转位图 → Pillow 拼接多页 / 裁掉底部白边。

渲染栈（weasyprint / pypdfium2 / Pillow）**全部函数内懒导入**：模块本身可被测试静态 import，
不触发渲染依赖；系统库（libpango/libcairo/fonts-noto-cjk）由容器镜像提供。
"""

import io

# 与平台报告色板一致：深蓝标题 + 浅蓝表头 + 横向细线
_BASE_CSS = """
* { box-sizing: border-box; }
body {
  margin: 0; padding: 24px 28px; background: #ffffff;
  font-family: 'Noto Sans CJK SC', 'Source Han Sans SC', 'PingFang SC', sans-serif;
  color: #1f2937;
  -webkit-print-color-adjust: exact; print-color-adjust: exact;
}
h1.title { margin: 0 0 4px; font-size: 22px; color: #134b70; font-weight: 700; }
div.meta { margin: 0 0 14px; font-size: 12px; color: #6b7a8d; }
table { width: 100%; border-collapse: collapse; }
th {
  background: #eaf1fa; color: #134b70; font-weight: 700; font-size: 12px;
  padding: 9px 10px; border-bottom: 1px solid #dbe7f3; text-align: center;
}
td {
  font-size: 11px; padding: 7px 9px; border-bottom: 1px solid #eef3fa;
  vertical-align: top; overflow-wrap: anywhere; word-break: break-word;
  text-align: center;
}
div.empty { color: #6b7a8d; font-size: 13px; padding: 18px 0; }
"""


def _document(inner_html: str, width_px: int, height_px: int, extra_css: str) -> str:
  return (
    '<!doctype html><html><head><meta charset="utf-8"><style>'
    f'@page {{ size: {width_px}px {height_px}px; margin: 0; }}'
    f'{_BASE_CSS}{extra_css}'
    '</style></head><body>'
    f'{inner_html}'
    '</body></html>'
  )


def _crop_bottom(img):
  """裁掉底部多余白边（页面高度是估值、会多留白）；左右宽度保持不变。"""
  from PIL import ImageOps
  bbox = ImageOps.invert(img.convert('L')).getbbox()
  if not bbox:
    return img
  return img.crop((0, 0, img.width, min(img.height, max(bbox[3] + 16, 1))))


def render_table_png(inner_html: str, *, width_px: int, height_px: int,
                     extra_css: str = '', scale: float = 2.0) -> bytes:
  """把一段表格 HTML 渲染成 PNG 字节流。"""
  from weasyprint import HTML
  import pypdfium2 as pdfium
  from PIL import Image

  pdf_bytes = HTML(string=_document(inner_html, width_px, height_px, extra_css)).write_pdf()
  doc = pdfium.PdfDocument(pdf_bytes)
  pages = [page.render(scale=scale).to_pil().convert('RGB') for page in doc]
  if not pages:
    raise RuntimeError('表格图片渲染为空')
  if len(pages) == 1:
    img = pages[0]
  else:
    gap = 12
    width = max(p.width for p in pages)
    height = sum(p.height for p in pages) + gap * (len(pages) - 1)
    img = Image.new('RGB', (width, height), 'white')
    y = 0
    for page in pages:
      img.paste(page, (0, y))
      y += page.height + gap
  img = _crop_bottom(img)
  buf = io.BytesIO()
  img.save(buf, format='PNG')
  return buf.getvalue()
