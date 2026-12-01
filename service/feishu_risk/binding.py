"""隐患识别机器人身份绑定：一次性码 + 跨租户 open_id 落库。

与 `service/feishu/binding.py` 同构，差异：
- 码前缀 `lark-risk:connect:`（与主机器人 `lark:connect:` 隔离）；
- 落库字段 **`lark_risk_open_id` / `lark_risk_name`**：新应用在**另一个飞书组织**下，
  跨租户的 open_id 命名空间不同，绝不能复用主机器人的 `lark_open_id` 字段。
"""

import logging

from config.settings import settings
from service.auth.user_service import user_service
from service.channels import connect_code

logger = logging.getLogger(__name__)

_CODE_PREFIX = 'lark-risk:connect:'

_OPEN_ID_FIELD = 'lark_risk_open_id'
_NAME_FIELD = 'lark_risk_name'


def create_connect_code(user_id: str) -> str:
  """生成一次性绑定码并写入 Redis，返回码。"""
  return connect_code.create_connect_code(
    user_id, prefix=_CODE_PREFIX, ttl=settings.LARK_RISK_CONNECT_CODE_TTL,
  )


def consume_connect_code(code: str) -> str | None:
  """消费一次性码，返回绑定的 user_id；无效/已用返回 None。"""
  return connect_code.consume_connect_code(code, prefix=_CODE_PREFIX)


async def bind_open_id(user_id: str, open_id: str, name: str = '') -> bool:
  """把跨租户 open_id 绑定到 user_id。若 open_id 已被他人占用，先解绑旧映射。"""
  existing = await user_service.users.find_one({_OPEN_ID_FIELD: open_id})
  if existing and existing.get('user_id') != user_id:
    await user_service.users.update_one(
      {'user_id': existing['user_id']},
      {'$set': {_OPEN_ID_FIELD: '', _NAME_FIELD: ''}},
    )
    logger.info('隐患识别 open_id 已从旧用户解绑 old=%s open_id=%s', existing['user_id'], open_id)

  updates = {_OPEN_ID_FIELD: open_id}
  if name:
    updates[_NAME_FIELD] = name
  await user_service.update_user(user_id, updates)
  return True


async def resolve_user_by_open_id(open_id: str) -> dict | None:
  """按跨租户 open_id 查系统用户。"""
  return await user_service.users.find_one({_OPEN_ID_FIELD: open_id})


async def unbind(user_id: str) -> None:
  """解绑当前用户的隐患识别机器人账号。"""
  await user_service.update_user(user_id, {_OPEN_ID_FIELD: '', _NAME_FIELD: ''})
