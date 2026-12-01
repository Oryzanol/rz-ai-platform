"""xlsx 读取自检：只扫有内容的格子，过大合并区域不展开，到时限即停。

跑法：`python -m repository.ingestion.tests.test_excel_load`
"""

import tempfile
import time
from pathlib import Path

from openpyxl import Workbook

from repository.ingestion.loader import _load_excel_xlsx, ingest_deadline


def _save(wb: Workbook, folder: str, name: str) -> str:
  path = Path(folder) / name
  wb.save(path)
  return str(path)


def test_normal_sheet_keeps_text_and_collapses_duplicates():
  wb = Workbook()
  ws = wb.active
  ws.title = '设备'
  ws['A1'] = '名称'
  ws['B1'] = '型号'
  ws['A2'] = '离心式冷水机组一号'
  ws['B2'] = 'YORK-YK'
  ws.merge_cells('A3:C3')
  ws['A3'] = '备注栏：本表仅统计在运行设备'
  repeated = '冷机型号重复格只保留一次'
  ws['A4'] = repeated
  ws['B4'] = repeated
  cover = wb.create_sheet('封面')
  cover['A1'] = '这张封面不应该出现在正文里，长度足够被读出来也不会被收进结果'

  with tempfile.TemporaryDirectory() as folder:
    docs = _load_excel_xlsx(_save(wb, folder, 'normal.xlsx'))
  assert len(docs) == 1
  text = docs[0].page_content
  assert '离心式冷水机组一号' in text
  assert 'YORK-YK' in text
  assert '备注栏：本表仅统计在运行设备' in text
  assert text.count(repeated) == 1
  assert '封面不应该出现' not in text


def test_huge_merge_is_not_expanded():
  wb = Workbook()
  ws = wb.active
  ws.title = '配置'
  marker = '设备名称-冷水机组配置清单，只应出现一次，不要按合并区域逐格展开'
  ws['A1'] = marker
  ws.merge_cells(start_row=1, start_column=1, end_row=100000, end_column=30)

  with tempfile.TemporaryDirectory() as folder:
    started = time.monotonic()
    docs = _load_excel_xlsx(_save(wb, folder, 'huge.xlsx'))
    elapsed = time.monotonic() - started
  assert elapsed < 3
  assert len(docs) == 1
  assert docs[0].page_content.count(marker) == 1
  assert len(docs[0].page_content) < 200


def test_past_deadline_stops():
  wb = Workbook()
  ws = wb.active
  ws['A1'] = '这份表不该被读完，因为入库时限已经到了，正文长度也超过三十个字'

  with tempfile.TemporaryDirectory() as folder:
    path = _save(wb, folder, 'late.xlsx')
    token = ingest_deadline.set(time.monotonic() - 1)
    try:
      try:
        _load_excel_xlsx(path)
      except TimeoutError:
        return
      raise AssertionError('到点后仍继续解析')
    finally:
      ingest_deadline.reset(token)


if __name__ == '__main__':
  test_normal_sheet_keeps_text_and_collapses_duplicates()
  test_huge_merge_is_not_expanded()
  test_past_deadline_stops()
  print('ok')
