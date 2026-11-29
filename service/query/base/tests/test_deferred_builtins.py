"""内置工具并入 deferred 机制的自检（纯 assert、不联网、不触发 embedding）。

    python -m service.query.base.tests.test_deferred_builtins

锁住三件事：
  1. 内置工具进同一个 `DeferredCatalog` 后，未 promote 时对模型隐藏、promote 后可见；
  2. `DeferredCatalog.by_name` 能按工具名直接解析内置工具（tool_search 的 entry 路径）；
  3. 内置正则表只命中该命中的工具组，裸词（变更统计 / 今天告警）不抢平台路由。
"""

import sys

from langchain_core.tools import StructuredTool

from core.agent.deferred import (
  DeferredCatalog,
  DeferredToolFilterMiddleware,
)
from core.agent.orchestrator import match_builtin_tools


async def _noop(**kwargs):
  return 'ok'


def _tool(name: str, description: str) -> StructuredTool:
  return StructuredTool.from_function(coroutine=_noop, name=name, description=description)


_BUILTINS = [
  _tool('incident_report', '数据中心事件统计表'),
  _tool('group_message_search', '检索飞书群消息'),
  _tool('change_notice_report', '日常变更统计'),
  _tool('video_create', 'PPT 生成讲解视频'),
  _tool('schedule_task', '定时任务管理'),
]


def test_catalog_resolves_builtin_names():
  catalog = DeferredCatalog(tuple(_BUILTINS))
  for t in _BUILTINS:
    assert catalog.by_name(t.name) is not None, t.name
  assert catalog.by_name('not_a_tool') is None


def test_hidden_until_promoted():
  catalog = DeferredCatalog(tuple(_BUILTINS))
  mw = DeferredToolFilterMiddleware(catalog.names, catalog.hash)
  empty = {'promoted': None}
  assert 'incident_report' in mw._hidden(empty)
  assert 'video_create' in mw._hidden(empty)

  promoted = {'promoted': {'catalog_hash': catalog.hash, 'names': ['incident_report']}}
  hidden = mw._hidden(promoted)
  assert 'incident_report' not in hidden
  assert 'video_create' in hidden


def test_promote_from_other_catalog_hash_is_ignored():
  catalog = DeferredCatalog(tuple(_BUILTINS))
  mw = DeferredToolFilterMiddleware(catalog.names, catalog.hash)
  stale = {'promoted': {'catalog_hash': 'deadbeef', 'names': ['incident_report']}}
  assert 'incident_report' in mw._hidden(stale)


def test_match_builtin_tools_non_hits():
  assert match_builtin_tools('今天的告警') == []
  assert match_builtin_tools('变更统计') == []  # 裸「变更统计」归平台统计能力
  assert match_builtin_tools('帮我查下 A7 机房告警') == []
  assert match_builtin_tools('提醒我查一下昨天告警') == []


def test_match_builtin_tools_hits():
  assert set(match_builtin_tools('今天白班事件统计')) == {
    'incident_report', 'incident_progress', 'group_message_search',
  }
  assert match_builtin_tools('把这份PPT做成讲解视频') == [
    'video_create', 'video_create_from_text', 'video_status', 'video_pages',
    'video_update_page', 'video_update_pages', 'video_set_options', 'video_rerender',
  ]
  assert match_builtin_tools('看看日常变更通报') == ['change_notice_report']
  assert match_builtin_tools('每天8点生成巡检报告') == ['schedule_task']


def main() -> int:
  tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
  for fn in tests:
    fn()
    print(f'  ok  {fn.__name__}')
  print(f'{len(tests)} 项通过')
  return 0


if __name__ == '__main__':
  sys.exit(main())
