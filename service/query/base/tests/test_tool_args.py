"""工具参数契约自检（纯 assert、不连网、不调 LLM）。

    python -m service.query.base.tests.test_tool_args

锁住三件事：
  1. 未声明参数能通过 pydantic 校验进 `**kwargs`（`extra='allow'`），否则 `_run`
     里的显式报错永远收不到它 —— 静默丢弃会把「传错参数名」变成「全表扫」。
  2. 发给模型的 OpenAI schema **不含 `additionalProperties`**（与改造前逐字一致，
     不暗示「可以随便传」、不增加 token）。
  3. `_make_tool` 收到未声明参数时返回 `error`，且**不调用**平台 caller；
     声明参数照常透传。
"""

import asyncio
import json
import sys

from langchain_core.utils.function_calling import convert_to_openai_function

from service.query.base.capability import Capability
from service.query.base.tools_factory import _build_args_schema, _make_tool

CAP = Capability(
  id='demo.query_alarms',
  name='查询告警',
  description='按时间窗查告警（示例能力，仅用于自检）',
  params={'start_ms': '开始时间', 'end_ms': '结束时间', 'space': '空间名称'},
  param_enums={'space': ('A1', 'A2')},
)


def test_unknown_kwargs_are_accepted():
  model = _build_args_schema(CAP)
  inst = model.model_validate({'date': '2026-11-20', 'start_ms': '1'})
  dumped = inst.model_dump()
  assert dumped['date'] == '2026-11-20', dumped
  assert dumped['start_ms'] == '1', dumped


def test_openai_schema_has_no_additional_properties():
  tool = _make_tool(CAP, _never_caller)
  schema = convert_to_openai_function(tool)['parameters']
  assert 'additionalProperties' not in schema, schema


def test_enum_still_enforced():
  model = _build_args_schema(CAP)
  model.model_validate({'space': 'A1'})  # 合法值照常通过
  try:
    model.model_validate({'space': 'not-a-space'})
  except Exception:
    pass
  else:
    raise AssertionError('enum 应拦截清单外的值')


async def _never_caller(cap_id, params, on_behalf_of=None):
  raise AssertionError(f'不应调用 caller：{cap_id} {params}')


def test_undeclared_param_returns_error_and_skips_caller():
  tool = _make_tool(CAP, _never_caller)
  raw = asyncio.run(tool.coroutine(date='2026-11-20'))
  payload = json.loads(raw)
  assert 'error' in payload, payload
  assert 'date' in payload['error'], payload
  assert 'start_ms' in payload['suggestion'], payload


def test_declared_params_pass_through():
  seen: dict = {}

  async def fake_caller(cap_id, params, on_behalf_of=None):
    seen['cap_id'] = cap_id
    seen['params'] = params
    return {'total': 1, 'records': [{'a': 1}]}

  tool = _make_tool(CAP, fake_caller)
  raw = asyncio.run(tool.coroutine(start_ms='1', end_ms='2', space='A1'))
  assert seen['cap_id'] == CAP.id, seen
  assert seen['params'] == {'start_ms': '1', 'end_ms': '2', 'space': 'A1'}, seen
  assert 'records' in raw, raw


def main() -> int:
  tests = [v for k, v in sorted(globals().items()) if k.startswith('test_')]
  for fn in tests:
    fn()
    print(f'  ok  {fn.__name__}')
  print(f'{len(tests)} 项通过')
  return 0


if __name__ == '__main__':
  sys.exit(main())
