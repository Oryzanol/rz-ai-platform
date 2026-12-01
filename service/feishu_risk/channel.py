"""隐患识别机器人事件分发：只处理「私聊发图 → 隐患检测」，不做对话 / 群总结 / 入库。

与 `service/feishu/channel.py` 同构但**大幅裁剪**：只订阅消息接收事件，不订阅撤回；
群里任何消息一律忽略；私聊里图片走检测、其它消息回一句「只做图片隐患识别」。
事件处理器运行在 WS 线程里，只做轻量解析，再 submit_async 回主 loop 处理。
"""

import json
import logging
import re

from config.settings import settings
from service.feishu_risk.client import note_event, submit_async

logger = logging.getLogger(__name__)

_AT_MENTION_RE = re.compile(r'^(?:@\S+\s*)+')


def build_event_handler(lark):
  return (
    lark.EventDispatcherHandler.builder(
      settings.LARK_RISK_ENCRYPT_KEY or '',
      settings.LARK_RISK_VERIFICATION_TOKEN or '',
    )
    .register_p2_im_message_receive_v1(_on_message)
    .build()
  )


def _on_message(event) -> None:
  try:
    note_event()
    message = event.event.message
    chat_type = getattr(message, 'chat_type', None)
    # 只服务私聊；群里一律忽略（本机器人不参与群）。
    if chat_type != 'p2p':
      return

    chat_id = message.chat_id
    msg_id = message.message_id
    sender_id = event.event.sender.sender_id.open_id
    msg_type = getattr(message, 'message_type', None)
    content = json.loads(message.content) if message.content else {}

    from service.feishu_risk import runner

    if msg_type == 'image':
      image_key = content.get('image_key') if isinstance(content, dict) else None
      if image_key:
        submit_async(runner.handle_image(
          open_id=sender_id, chat_id=chat_id, message_id=msg_id, image_key=image_key,
        ))
      return

    text = _extract_text(content).strip()
    if not text:
      return
    # 纯文字：先尝试当作绑定码消费；否则提示本机器人只做图片隐患识别。
    submit_async(runner.handle_text(
      open_id=sender_id, chat_id=chat_id, message_id=msg_id, text=text,
    ))
  except Exception:
    logger.exception('[FeishuRisk] 处理消息事件失败')


def _extract_text(content) -> str:
  if isinstance(content, dict):
    if 'text' in content:
      return content['text']
    if isinstance(content.get('content'), list):
      parts: list[str] = []
      for para in content['content']:
        if isinstance(para, list):
          for el in para:
            if isinstance(el, dict) and el.get('tag') in ('text', 'at'):
              t = el.get('text', '')
              if t:
                parts.append(t)
      return '\n'.join(parts)
  return ''
