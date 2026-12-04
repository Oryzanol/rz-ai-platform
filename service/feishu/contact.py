"""飞书通讯录反查：open_id → 真实姓名。

飞书通讯录是**双层 + 数据范围**三道闸，名字为空多半是后两道没过：
1. 调用 scope：`contact/v3/users/batch` 要 `contact:contact.base:readonly`（能调、能回 ID）；
2. 返字段 scope：要拿到 `name` 还需字段级 `contact:user.base:readonly`（否则只回 ID、name 为 None）；
3. 通讯录授权范围：`batch` 还会校验用户是否在应用可见范围内，范围外同样剥名。

故主路径改用 `contact/v3/users/basic_batch`——**不校验通讯录授权范围**，只要
`contact:user.basic_profile:readonly` 就能按 ID 返回姓名；缺该 scope 时自动回退 `batch`
（老 scope 环境零回归）。返回体 `BasicUser.user_id` 即入参类型（open_id），`BasicUser.name` 为姓名。
"""

import asyncio
import logging

from service.feishu.client import get_api_client

logger = logging.getLogger(__name__)

_BASIC_CHUNK = 10  # basic_batch 单次上限 10
_BATCH_SIZE = 50   # contact batch 单次上限


async def _query_basic(client, ids: list[str]) -> tuple[dict[str, str], bool]:
  """basic_batch 反查；返回 (结果, 是否至少一次调用成功)。全失败时调用方回退 batch。"""
  from lark_oapi.api.contact.v3 import BasicBatchUserRequest, BasicBatchUserRequestBody

  result: dict[str, str] = {}
  any_ok = False
  for start in range(0, len(ids), _BASIC_CHUNK):
    chunk = ids[start:start + _BASIC_CHUNK]
    request = (
      BasicBatchUserRequest.builder()
      .user_id_type('open_id')
      .request_body(
        BasicBatchUserRequestBody.builder().user_ids(chunk).build()
      )
      .build()
    )
    response = await asyncio.to_thread(client.contact.v3.user.basic_batch, request)
    if response is None or not response.success():
      logger.warning(
        '[Feishu] basic_batch 反查失败 code=%s msg=%s',
        getattr(response, 'code', '?'), getattr(response, 'msg', ''),
      )
      continue
    any_ok = True
    for u in (getattr(getattr(response, 'data', None), 'users', None) or []):
      oid = getattr(u, 'user_id', '') or ''  # 入参 open_id 时回填的就是 open_id
      name = getattr(u, 'name', '') or ''
      if oid and name:
        result[oid] = name
  return result, any_ok


async def _query_legacy(client, ids: list[str]) -> dict[str, str]:
  """旧路径 contact/v3/users/batch：需 `contact:user.base:readonly` + 授权范围覆盖才回姓名。"""
  from lark_oapi.api.contact.v3 import BatchUserRequest

  result: dict[str, str] = {}
  for start in range(0, len(ids), _BATCH_SIZE):
    chunk = ids[start:start + _BATCH_SIZE]
    request = (
      BatchUserRequest.builder()
      .user_id_type('open_id')
      .user_ids(chunk)
      .build()
    )
    response = await asyncio.to_thread(client.contact.v3.user.batch, request)
    if response is None or not response.success():
      logger.warning(
        '[Feishu] 通讯录反查失败 code=%s msg=%s',
        getattr(response, 'code', '?'), getattr(response, 'msg', ''),
      )
      continue
    for u in (getattr(getattr(response, 'data', None), 'items', None) or []):
      oid = getattr(u, 'open_id', '') or ''
      name = getattr(u, 'name', '') or ''
      if oid and name:
        result[oid] = name
  return result


async def resolve_names(open_ids) -> dict[str, str]:
  """按 open_id 批量反查通讯录真实姓名，返回 {open_id: name}；失败/未命中跳过。"""
  ids = list(dict.fromkeys([i for i in (open_ids or []) if i]))  # 去重保序
  if not ids:
    return {}
  client = get_api_client()
  if not client:
    return {}

  result, any_ok = await _query_basic(client, ids)
  if any_ok:
    return result
  # basic_batch 整轮不可用（缺 `contact:user.basic_profile:readonly`）→ 回退旧 batch
  return await _query_legacy(client, ids)
