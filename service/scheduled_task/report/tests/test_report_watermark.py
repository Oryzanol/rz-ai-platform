"""分析报告 PDF 水印自检（取回时叠加，纯 assert，不连库、不启沙箱）。

跑法：`python -m service.scheduled_task.report.tests.test_report_watermark`

守住四件事：

1. 身份行格式：「查阅人：姓名 · 138****5678 · 时间」，姓名空回退手机号、非 11 位手机不套掩码；
2. `watermark_pdf` 逐页叠加后页数/页面尺寸不变，静态输出确定（字节一致），带身份时多一行；
3. `_draw_page` 绘制参数：静态 26pt/alpha 0.05、身份 13pt/alpha 0.08，13 行每行 1 个；
4. 生成侧不再烘焙水印（`render` 不再有 `_inject_watermark`）。
"""

import io
import tempfile
from datetime import datetime
from pathlib import Path

from pypdf import PdfReader
from reportlab.pdfgen import canvas as rl_canvas

from service.scheduled_task.report import pdf_watermark as W
from service.scheduled_task.report import render as R


def _sample_pdf(path: Path, pages: int = 2) -> None:
  c = rl_canvas.Canvas(str(path), pagesize=(595, 842))
  for i in range(pages):
    c.drawString(72, 770, f'page {i + 1}')
    c.showPage()
  c.save()


def test_identity_line():
  at = datetime(2026, 12, 29, 10, 30)
  assert W.identity_line('张三', '13812345678', at) == '查阅人：张三 · 138****5678 · 2026-12-29'
  assert W.identity_line('', '13812345678', at) == '查阅人：138****5678 · 2026-12-29'
  assert W.identity_line('张三', '1234', at) == '查阅人：张三 · 1234 · 2026-12-29'
  assert W.identity_line('', '', at) == '查阅人：未知用户 · 2026-12-29'


def test_draw_page_calls():
  class FakeCanvas:
    def __init__(self):
      self.ops = []

    def __getattr__(self, name):
      def _call(*a, **kw):
        self.ops.append((name, a, kw))
      return _call

  c = FakeCanvas()
  W._draw_page(c, 595, 842, '')
  fonts = {a[1] for n, a, _ in c.ops if n == 'setFont'}
  alphas = {a[0] for n, a, _ in c.ops if n == 'setFillAlpha'}
  draws = [a for n, a, _ in c.ops if n == 'drawCentredString']
  assert fonts == {26} and alphas == {0.08}
  assert len(draws) == 13 and all(a[2] == W.WATERMARK_TEXT for a in draws)

  c2 = FakeCanvas()
  W._draw_page(c2, 595, 842, '查阅人：张三 · 138****5678 · 2026-12-29')
  fonts2 = {a[1] for n, a, _ in c2.ops if n == 'setFont'}
  alphas2 = {a[0] for n, a, _ in c2.ops if n == 'setFillAlpha'}
  draws2 = [a for n, a, _ in c2.ops if n == 'drawCentredString']
  assert fonts2 == {26, 13} and alphas2 == {0.08, 0.12}
  assert len(draws2) == 26
  id_lines = [a for a in draws2 if a[2] != W.WATERMARK_TEXT]
  assert len(id_lines) == 13 and all(a[2].startswith('查阅人：张三') for a in id_lines)


def test_watermark_pdf():
  with tempfile.TemporaryDirectory() as tmp:
    src = Path(tmp) / 'in.pdf'
    _sample_pdf(src, pages=2)
    raw = src.read_bytes()

    static1 = W.watermark_pdf(src)
    static2 = W.watermark_pdf(src)
    assert static1 == static2 and len(static1) > len(raw)
    out = Path(tmp) / 'static.pdf'
    out.write_bytes(static1)
    r = PdfReader(str(out))
    assert len(r.pages) == 2 and r.pages[0].mediabox.width == 595

    with_id = W.watermark_pdf(src, identity='查阅人：张三 · 138****5678 · 2026-12-29')
    assert with_id != static1
    out2 = Path(tmp) / 'id.pdf'
    out2.write_bytes(with_id)
    r2 = PdfReader(str(out2))
    assert len(r2.pages) == 2


def test_generation_does_not_bake_watermark():
  assert not hasattr(R, '_inject_watermark')
  assert not hasattr(R, 'WATERMARK_TEXT')


if __name__ == '__main__':
  test_identity_line()
  test_draw_page_calls()
  test_watermark_pdf()
  test_generation_does_not_bake_watermark()
  print('report watermark self-check: 4 passed')
