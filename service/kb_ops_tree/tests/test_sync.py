"""运维管理体系同步的比对自检（纯 assert、不连库、不下载）。

跑法：`python -m service.kb_ops_tree.tests.test_sync`
"""

from service.kb_ops_tree.sync import classify, disk_name, file_ext, should_replace, walk_dirs

_ALLOWED = {'pdf', 'docx', 'xlsx', 'xls', 'csv', 'txt', 'md'}


def _item(upload, update):
  return {'upload_time': upload, 'update_time': update}


def test_same_times_skip():
  remote = {'a': _item('1', '2')}
  local = {'a': _item('1', '2')}
  plan = classify(remote, local)
  assert plan['skip'] == ['a']
  assert plan['download'] == []
  assert plan['delete'] == []


def test_either_time_downloads():
  remote = {'a': _item('1', '9'), 'b': _item('8', '2')}
  local = {'a': _item('1', '2'), 'b': _item('1', '2')}
  plan = classify(remote, local)
  assert plan['download'] == ['a', 'b']
  assert plan['skip'] == []


def test_new_fid_downloads_and_missing_fid_deletes():
  remote = {'new': _item('1', '1')}
  local = {'gone': _item('1', '1')}
  plan = classify(remote, local)
  assert plan['download'] == ['new']
  assert plan['delete'] == ['gone']


def test_empty_times_match():
  remote = {'a': _item('', '')}
  local = {'a': _item(None, None)}
  plan = classify(remote, local)
  assert plan['skip'] == ['a']


def test_should_replace_only_when_hash_differs():
  assert should_replace('', 'abc') is True
  assert should_replace('abc', 'abc') is False
  assert should_replace('abc', 'def') is True
  assert should_replace('abc', '') is False


def test_file_ext_filters_unsupported():
  assert file_ext('制度.docx', _ALLOWED) == 'docx'
  assert file_ext('演示.pptx', _ALLOWED) == ''
  assert file_ext('无扩展名', _ALLOWED) == ''


def test_walk_dirs_keeps_empty_chapter():
  root = {
    'id': 'r', 'topic': '根', 'type': '1',
    'children': [
      {
        'id': 'a', 'topic': '1.有文件', 'type': '1',
        'children': [{'id': 'f', 'topic': '制度.docx', 'type': '0', 'children': []}],
      },
      {'id': 'b', 'topic': '8.空章', 'type': '1', 'children': []},
    ],
  }
  dirs = walk_dirs(root)
  assert dirs == ['根', '根 / 1.有文件', '根 / 8.空章']


def test_disk_name_keeps_fid_and_title():
  name = disk_name('2Cvb270tu0v', '1.1.1风险评估.docx', 'docx')
  assert name.startswith('2Cvb270tu0v_')
  assert name.endswith('.docx')
  assert '风险评估' in name
  other = disk_name('other', '1.1.1风险评估.docx', 'docx')
  assert name != other


def main() -> int:
  tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
  for fn in tests:
    fn()
    print(f'  ok  {fn.__name__}')
  print(f'全部通过：{len(tests)} 项')
  return 0


if __name__ == '__main__':
  raise SystemExit(main())
