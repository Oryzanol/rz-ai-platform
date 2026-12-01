"""隐患识别机器人消息处理：只做「私聊发图 → 隐患检测 → 回卡片」+ 绑定。

与主机器人（`service/feishu/runner.py`）**完全独立**：
- 身份按跨租户 `lark_risk_open_id` 解析（binding）；
- 图片下载与回复**必须用风险应用自己的 api client**（跨租户，不能借主 bot 凭证）；
- 不做 Agent 对话 / 群总结 / 事件入库。
"""

import asyncio
import logging

from core.rbac import load_role_permissions
from models.user import UserStatus
from service.auth.user_service import user_service
from service.feishu import reply
from service.feishu.runner import _render_check_result
from service.feishu_risk import binding
from service.feishu_risk.client import get_api_client

logger = logging.getLogger(__name__)

_ONLY_IMAGE_HINT = '本机器人只做图片隐患识别，请直接发送一张图片。'


async def handle_text(open_id: str, chat_id: str, message_id: str, text: str) -> None:
  """私聊纯文字：先尝试当作绑定码消费；否则提示只做图片识别（未绑定则回绑定卡片）。"""
  user_id = binding.consume_connect_code(text.strip())
  if user_id:
    await _do_bind(user_id, open_id, message_id)
    return

  user = await binding.resolve_user_by_open_id(open_id)
  if not user or user.get('status') != UserStatus.ACTIVE.value:
    await reply.reply_bind_card(message_id, client=get_api_client())
    return
  await reply.reply_card(message_id, _ONLY_IMAGE_HINT, client=get_api_client())


async def _do_bind(user_id: str, open_id: str, message_id: str) -> None:
  target = await user_service.get_by_id(user_id)
  if not target:
    await reply.reply_card(message_id, '绑定失败：系统用户不存在。', client=get_api_client())
    return
  await binding.bind_open_id(user_id, open_id)
  name = target.get('name') or target.get('phone', '')
  await reply.reply_card(message_id, f'绑定成功！已关联系统用户：{name}', client=get_api_client())


async def handle_image(open_id: str, chat_id: str, message_id: str, image_key: str) -> None:
  """图片消息：直连隐患检测并回卡片（不走 Agent、不选工具）。"""
  client = get_api_client()
  user = await binding.resolve_user_by_open_id(open_id)
  if not user or user.get('status') != UserStatus.ACTIVE.value:
    await reply.reply_bind_card(message_id, client=client)
    return

  perms = await load_role_permissions(user.get('roles', []))
  perms |= set(user.get('permissions', []))
  if 'ai:risk' not in perms:
    await reply.reply_card(message_id, '你没有隐患检测权限（ai:risk），请联系管理员申请。', client=client)
    return

  if not client:
    await reply.reply_card(message_id, '图片检测不可用：飞书客户端未就绪。', client=client)
    return

  card_id = await reply.reply_card(message_id, '收到图片，正在识别…', client=client)

  async def _finish(text: str) -> None:
    if card_id:
      await reply.update_card(card_id, text, client=client)
    else:
      await reply.reply_card(message_id, text, client=client)

  try:
    from lark_oapi.api.im.v1 import GetMessageResourceRequest

    req = (
      GetMessageResourceRequest.builder()
      .message_id(message_id).file_key(image_key).type('image').build()
    )
    resp = await asyncio.to_thread(client.im.v1.message_resource.get, req)
    if not resp.success():
      await _finish(f'图片下载失败：{resp.msg}')
      return
    image_bytes = resp.file.read()
    image_name = resp.file_name or 'feishu_image.jpg'
    media_type = 'image/png' if image_name.lower().endswith('.png') else 'image/jpeg'

    from service.risk.detection_service import check_image

    result = await check_image(image_bytes, image_name, media_type, request=None)

    try:
      from service.risk.history_service import save_check_result

      await save_check_result(user['user_id'], result, image_bytes)
    except Exception:
      logger.warning('[FeishuRisk] 隐患检测结果落库失败（不影响回复）', exc_info=True)

    await _finish(_render_check_result(result))
  except Exception as e:
    logger.exception('[FeishuRisk] 隐患检测失败 open_id=%s', open_id)
    await _finish(f'隐患检测失败：{e}')
