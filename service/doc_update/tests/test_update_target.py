"""查更新项候选收窄自检（纯 assert、不连库、不联网）。

跑法：`python -m service.doc_update.tests.test_update_target`

锁住 `_narrow_update_targets` 的三条口径：
  1. 往年目录的文件被剔除（只判本年度）；
  2. 无年份、无月份的单文件原样保留（如 A1 继保单文件、seq 6 供电目录多文档文件夹）；
  3. 同一本年度里按月命名时只取最新月份那一份，更早月份与无月份模板丢弃；
  4. 年份全解析不出本年度时**不清空**（宁可保住文件，也不误判「未找到」）。
"""

from service.doc_update.fetch import _narrow_update_targets


def _f(fid: str, topic: str, segments) -> dict:
  return {'fid': fid, 'topic': topic, 'path': ' / '.join(segments),
          'segments': list(segments)}


def _fids(rows: list[dict]) -> list[str]:
  return [r['fid'] for r in rows]


def test_drop_prior_year():
  hits = [
    _f('old', '负载表.xlsx', ['2025年', '10月']),
    _f('new', '负载表.xlsx', ['2026年', '10月']),
  ]
  assert _fids(_narrow_update_targets(hits, 2026)) == ['new']


def test_keep_yearless_single_file():
  hits = [_f('only', '1.6.3.2润泽科技-廊坊-A1-高低压配电柜继保整定表.xlsx',
             ['1.6.3.2高低压配电柜继保整定表'])]
  assert _fids(_narrow_update_targets(hits, 2026)) == ['only']


def test_keep_whole_multidoc_folder_without_month():
  hits = [
    _f('a', '供配电程序文档目录.pdf', ['2026年', '1.6.6供配电程序文档目录']),
    _f('b', '供配电程序文档目录-A.pdf', ['2026年', '1.6.6供配电程序文档目录']),
  ]
  assert _fids(_narrow_update_targets(hits, 2026)) == ['a', 'b']


def test_latest_month_only_when_month_named():
  hits = [
    _f('m10', '继保整定表10月_V1.xlsx', ['2026年', '1.6.3.2继保整定表']),
    _f('m09', '继保整定表9月_V1.xlsx', ['2026年', '1.6.3.2继保整定表']),
    _f('tpl', '继保整定表模板.xlsx', ['2026年', '1.6.3.2继保整定表']),
  ]
  assert _fids(_narrow_update_targets(hits, 2026)) == ['m10']


def test_month_from_directory_wins():
  hits = [
    _f('sep', '动环.xlsx', ['2026年', '9月']),
    _f('oct', '动环.xlsx', ['2026年', '10月']),
  ]
  assert _fids(_narrow_update_targets(hits, 2026)) == ['oct']


def test_all_other_year_falls_back_without_emptying():
  hits = [
    _f('a', '考勤.xlsx', ['2025年']),
    _f('b', '考勤-B.xlsx', ['2025年']),
  ]
  # 没有本年度、也没有无年份的文件：不清空整组，避免误判「未找到」
  assert _fids(_narrow_update_targets(hits, 2026)) == ['a', 'b']


def test_yearless_kept_alongside_current_year():
  hits = [
    _f('cur', '排班.xlsx', ['2026年']),
    _f('gen', '排班-通用.xlsx', ['排班管理']),
    _f('old', '排班.xlsx', ['2025年']),
  ]
  # 只丢显式往年；无年份与本年度的都保留（都无月份 → 整组保留、逐个哈希）
  assert _fids(_narrow_update_targets(hits, 2026)) == ['cur', 'gen']


def main() -> int:
  tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
  for fn in tests:
    fn()
    print(f'  ok  {fn.__name__}')
  print(f'全部通过：{len(tests)} 项')
  return 0


if __name__ == '__main__':
  raise SystemExit(main())
