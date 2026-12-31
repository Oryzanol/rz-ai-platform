"""DCIM 标准背景 + 时间口径自检（纯 assert，不连库不联网）。

    python -m service.query.dcim_meta.tests.test_space_naming

2026-12-25 事故：「廊坊B区制冷耗电量」查不到，三层原因：裸日期 `end_ms` 被解析成当天 00:00
→ 零宽窗口；`st_pue` 子表 `space_guid` tag 写成园区节点；模型把「B区」填进 `space`
（标准背景只举了 A1 一栋楼、没写分区叫法规则）。锁住四件事：

1. 空间与命名体系标准背景含四类关键规则（分区叫法 / 一区多码共楼 / guid 园区内唯一 / idc）；
2. 带 `space` 参数的能力 + `query_space_tree` 都复用 `_SPACE_TREE_DESC`（单一来源）；
3. 6 条带 `end_ms` 的能力描述都写明「只传日期＝含当天整天」；
4. `_epoch_ms_end` 裸日期补到当天 23:59:59.999，带时分秒原样、`_epoch_ms` 不变。
"""
from service.query.dcim_meta import capabilities as caps_mod
from service.query.dcim_meta import client


def _check_space_background():
  desc = caps_mod._SPACE_TREE_DESC
  for kw in ('分区叫法', '不是空间名', '共用同一栋楼', '只在园区内唯一', 'idc'):
    assert kw in desc, (kw, desc)

  # 带 space 参数的能力（现 5 条）与 query_space_tree 都含标准背景（单一来源）
  with_space = [c for c in caps_mod.CAPABILITIES if 'space' in c.params]
  assert len(with_space) == 5, [c.id for c in with_space]
  for cap in with_space:
    assert desc in cap.params['space'], cap.id
  tree = next(c for c in caps_mod.CAPABILITIES if c.id == 'dcim_meta.query_space_tree')
  assert desc in tree.description, tree.description
  assert '多为空串' not in tree.params['idc'], tree.params['idc']
  assert '只有园区 / 楼宇等顶层节点有值' in tree.params['idc'], tree.params['idc']


def _check_time_hints():
  with_end = [c for c in caps_mod.CAPABILITIES if 'end_ms' in c.params]
  assert len(with_end) == 6, [c.id for c in with_end]
  for cap in with_end:
    assert '含当天整天' in cap.params['end_ms'], (cap.id, cap.params['end_ms'])

  # 4 处「已是北京时间」统一走 _bj_note（不各写一份）
  for cid in ('dcim_meta.query_points', 'dcim_meta.query_over_threshold',
              'dcim_meta.query_series', 'dcim_meta.query_pue'):
    cap = next(c for c in caps_mod.CAPABILITIES if c.id == cid)
    assert '已是北京时间（Asia/Shanghai）' in cap.description, cid


def _check_epoch_ms_end():
  bare = '2026-12-24'
  start, end = client._epoch_ms(bare), client._epoch_ms_end(bare)
  assert end - start == 86_399_999, (start, end)
  # 带时分秒 & 时间戳：与 _epoch_ms 完全一致
  for val in ('2026-12-24 10:00:00', '2026-12-24T10:00', 1798077600000, 1798077600):
    assert client._epoch_ms_end(val) == client._epoch_ms(val), (val, client._epoch_ms_end(val))
  assert client._epoch_ms_end('') is None
  assert client._epoch_ms_end(None) is None


if __name__ == '__main__':
  _check_space_background()
  _check_time_hints()
  _check_epoch_ms_end()
  print('DCIM 标准背景 + 时间口径自检通过（3 项）')
