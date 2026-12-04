"""飞书卡片回复工具：markdown 卡片 + 绑定输入卡片 + in-place patch。

飞书交互卡片原生渲染 markdown；「正在思考」卡片先发、后续用 patch 原地更新，
避免每 chunk 刷屏。所有 lark API 调用为同步阻塞 HTTP，用 asyncio.to_thread 包装。
"""

import asyncio
import io
import json
import logging
from typing import Optional

from service.feishu.client import get_api_client

logger = logging.getLogger(__name__)


class _NamedBytesIO(io.BytesIO):
  """带 `name` 的字节流：lark 只收 `io.IOBase`，httpx 的 multipart 文件名取自 `.name`。"""

  def __init__(self, data: bytes, name: str):
    super().__init__(data)
    self.name = name


def build_markdown_card(text: str) -> str:
  card = {
    'config': {'wide_screen_mode': True, 'update_multi': True},
    'elements': [{'tag': 'markdown', 'content': text}],
  }
  return json.dumps(card, ensure_ascii=False)


def build_card_dict(
  title: str,
  text: str,
  actions: list,
  template: str = 'blue',
) -> dict:
  """构造带标题 + markdown 正文 + 按钮的交互卡片 dict（`build_action_card` 的 dict 版）。"""
  elements = [{'tag': 'markdown', 'content': text}]
  buttons = []
  for a in actions:
    buttons.append({
      'tag': 'button',
      'text': {'tag': 'plain_text', 'content': a.get('text', '按钮')},
      'type': a.get('type', 'primary'),
      'value': a.get('value') or {},
    })
  if buttons:
    elements.append({'tag': 'action', 'actions': buttons})
  return {
    'config': {'wide_screen_mode': True, 'update_multi': True},
    'header': {
      'template': template,
      'title': {'tag': 'plain_text', 'content': title},
    },
    'elements': elements,
  }


def build_action_card(
  title: str,
  text: str,
  actions: list,
  template: str = 'blue',
) -> str:
  """构造带标题 + markdown 正文 + 按钮的交互卡片 JSON 串。

  `actions` 每项：{'text': 按钮文字, 'value': 回传值 dict, 'type': 'primary'|'default'}。
  """
  return json.dumps(build_card_dict(title, text, actions, template), ensure_ascii=False)


def build_confirm_form_card(
  title: str,
  text: str,
  reminder_id: str,
  template: str = 'blue',
) -> dict:
  """「超时原因 + 确认」一步提交的表单卡（dict，供 `create_card_json` 发送）。

  表单含超时原因输入框（`form_value['overdue_reason']`，选填）与「确认」提交按钮，按钮回传
  `action='confirm'` 与 `reminder_id`。原因可留空（确认通知里记「（未填写）」）；确认后另发「确认通知」，不回填本卡。
  """
  form = {
    'tag': 'form',
    'name': 'overdue_reason_form',
    'elements': [
      {
        'tag': 'input',
        'name': 'overdue_reason',
        'label': {'tag': 'plain_text', 'content': '超时原因（选填）'},
        'placeholder': {
          'tag': 'plain_text',
          'content': '例如：现场处置难度大，预计延后 1 小时完成',
        },
        'max_length': 200,
        'input_type': 'multiline_text',
      },
      {
        'tag': 'button',
        'name': 'overdue_reason_submit',
        'text': {'tag': 'plain_text', 'content': '确认'},
        'type': 'primary',
        'action_type': 'form_submit',
        'value': {
          'action': 'confirm',
          'reminder_id': reminder_id,
        },
      },
    ],
  }
  return {
    'config': {'wide_screen_mode': True, 'update_multi': True},
    'header': {
      'template': template,
      'title': {'tag': 'plain_text', 'content': title},
    },
    'elements': [
      {'tag': 'markdown', 'content': text},
      form,
    ],
  }


def build_bind_card() -> str:
  """未绑定用户引导卡片：提示直接发验证码（纯文字，不依赖卡片回传）。"""
  return build_markdown_card(
    '你尚未绑定系统账号。请在 Web 端「认证中心 → 飞书绑定」生成一次性验证码，'
    '然后直接把验证码发送给我即可完成绑定。',
  )


def _check(response, action: str) -> None:
  if response is not None and not response.success():
    raise RuntimeError(
      f'飞书 {action} 失败: code={response.code}, msg={response.msg}, log_id={response.get_log_id()}',
    )


async def reply_card(message_id: str, text: str, client=None) -> Optional[str]:
  """回复一张 markdown 卡片，返回卡片 message_id（供后续 patch）。

  `client` 缺省用主机器人；隐患识别机器人传入它自己的 api client（跨租户）。
  """
  client = client or get_api_client()
  if not client:
    return None
  from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

  content = build_markdown_card(text)
  request = (
    ReplyMessageRequest.builder()
    .message_id(message_id)
    .request_body(
      ReplyMessageRequestBody.builder().msg_type('interactive').content(content).build(),
    )
    .build()
  )
  response = await asyncio.to_thread(client.im.v1.message.reply, request)
  _check(response, 'reply')
  data = getattr(response, 'data', None)
  return getattr(data, 'message_id', None)


async def reply_bind_card(message_id: str, client=None) -> None:
  """回复绑定输入卡片（未绑定用户引导）。"""
  client = client or get_api_client()
  if not client:
    return
  from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody

  content = build_bind_card()
  request = (
    ReplyMessageRequest.builder()
    .message_id(message_id)
    .request_body(
      ReplyMessageRequestBody.builder().msg_type('interactive').content(content).build(),
    )
    .build()
  )
  response = await asyncio.to_thread(client.im.v1.message.reply, request)
  _check(response, 'reply_bind_card')


async def create_card(chat_id: str, text: str, client=None) -> None:
  """在目标会话里新发一张卡片（无 message_id 可回复时用）。"""
  client = client or get_api_client()
  if not client:
    return
  from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

  content = build_markdown_card(text)
  request = (
    CreateMessageRequest.builder()
    .receive_id_type('chat_id')
    .request_body(
      CreateMessageRequestBody.builder().receive_id(chat_id).msg_type('interactive').content(content).build(),
    )
    .build()
  )
  response = await asyncio.to_thread(client.im.v1.message.create, request)
  _check(response, 'create_card')


async def create_card_json(
  receive_id: str,
  card_json: str,
  *,
  receive_id_type: str = 'chat_id',
  client=None,
) -> Optional[str]:
  """发送任意交互卡片 JSON（群传 chat_id、个人传 open_id），返回 message_id。

  `card_json` 可以是 JSON 串或卡片 dict —— 飞书要求 message content 是 JSON **字符串**，
  dict 在此统一序列化（`build_confirm_form_card` 等返回 dict）。
  """
  client = client or get_api_client()
  if not client:
    return None
  if not isinstance(card_json, str):
    card_json = json.dumps(card_json, ensure_ascii=False)
  from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

  request = (
    CreateMessageRequest.builder()
    .receive_id_type(receive_id_type)
    .request_body(
      CreateMessageRequestBody.builder()
      .receive_id(receive_id)
      .msg_type('interactive')
      .content(card_json)
      .build(),
    )
    .build()
  )
  response = await asyncio.to_thread(client.im.v1.message.create, request)
  _check(response, 'create_card_json')
  data = getattr(response, 'data', None)
  return getattr(data, 'message_id', None)


async def update_card(message_id: str, text: str, client=None) -> None:
  """原地更新一张卡片的内容。"""
  client = client or get_api_client()
  if not client:
    return
  from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody

  content = build_markdown_card(text)
  request = (
    PatchMessageRequest.builder()
    .message_id(message_id)
    .request_body(PatchMessageRequestBody.builder().content(content).build())
    .build()
  )
  response = await asyncio.to_thread(client.im.v1.message.patch, request)
  _check(response, 'update_card')


async def create_file(chat_id: str, data: bytes, file_name: str, client=None) -> None:
  """向目标会话发一个文件附件：先上传拿 file_key，再发 msg_type='file' 消息。"""
  client = client or get_api_client()
  if not client:
    return
  from lark_oapi.api.im.v1 import (
    CreateFileRequest, CreateFileRequestBody,
    CreateMessageRequest, CreateMessageRequestBody,
  )

  upload = (
    CreateFileRequest.builder()
    .request_body(
      CreateFileRequestBody.builder()
      .file_type('stream')
      .file_name(file_name)
      .file(_NamedBytesIO(data, file_name))
      .build(),
    )
    .build()
  )
  up_resp = await asyncio.to_thread(client.im.v1.file.create, upload)
  _check(up_resp, 'file_upload')
  file_key = getattr(getattr(up_resp, 'data', None), 'file_key', None)
  if not file_key:
    raise RuntimeError('飞书 file_upload 未返回 file_key')

  content = json.dumps({'file_key': file_key}, ensure_ascii=False)
  message = (
    CreateMessageRequest.builder()
    .receive_id_type('chat_id')
    .request_body(
      CreateMessageRequestBody.builder()
      .receive_id(chat_id)
      .msg_type('file')
      .content(content)
      .build(),
    )
    .build()
  )
  resp = await asyncio.to_thread(client.im.v1.message.create, message)
  _check(resp, 'create_file')


async def create_image(chat_id: str, data: bytes, client=None) -> None:
  """向目标会话发一张图片：先上传拿 image_key，再发 msg_type='image' 消息。"""
  client = client or get_api_client()
  if not client:
    return
  from lark_oapi.api.im.v1 import (
    CreateImageRequest, CreateImageRequestBody,
    CreateMessageRequest, CreateMessageRequestBody,
  )

  upload = (
    CreateImageRequest.builder()
    .request_body(
      CreateImageRequestBody.builder()
      .image_type('message')
      .image(_NamedBytesIO(data, 'image.png'))
      .build(),
    )
    .build()
  )
  up_resp = await asyncio.to_thread(client.im.v1.image.create, upload)
  _check(up_resp, 'image_upload')
  image_key = getattr(getattr(up_resp, 'data', None), 'image_key', None)
  if not image_key:
    raise RuntimeError('飞书 image_upload 未返回 image_key')

  content = json.dumps({'image_key': image_key}, ensure_ascii=False)
  message = (
    CreateMessageRequest.builder()
    .receive_id_type('chat_id')
    .request_body(
      CreateMessageRequestBody.builder()
      .receive_id(chat_id)
      .msg_type('image')
      .content(content)
      .build(),
    )
    .build()
  )
  resp = await asyncio.to_thread(client.im.v1.message.create, message)
  _check(resp, 'create_image')
