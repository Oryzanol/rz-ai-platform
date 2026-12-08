"""变更预报（明日计划变更汇总）的配置读取。

数据源是综合管理平台的变更工单（不是群消息）：筛阶段＝实施期/等待期、计划实施窗口与
「明天」有交集。园区↔群映射写在 `CHANGE_FORECAST_FEISHU_PARK_CHATS`（JSON `{园区: chat_id}`）；
为空时回退复用 `CHANGE_NOTICE_FEISHU_PARK_CHATS`（同一个「日常运维工作」群，机器人推入的
消息 `sender_type=app` 会被变更统计入库逻辑丢弃，不会回灌）。
"""

import json

from config.settings import settings
from service.scheduled_task.incident_stats import feishu


def enabled() -> bool:
  return bool(getattr(settings, 'CHANGE_FORECAST_ENABLED', False))


def park_chat_map() -> dict[str, str]:
  """`CHANGE_FORECAST_FEISHU_PARK_CHATS` → `{园区: chat_id}`；为空/解析失败回退变更统计映射。"""
  raw = (getattr(settings, 'CHANGE_FORECAST_FEISHU_PARK_CHATS', '') or '').strip()
  if raw:
    try:
      data = json.loads(raw)
    except (TypeError, ValueError):
      data = None
    if isinstance(data, dict):
      mapping = {str(k).strip(): str(v).strip()
                 for k, v in data.items()
                 if str(k or '').strip() and str(v or '').strip()}
      if mapping:
        return mapping
  return feishu.change_park_chats()


def push_chat_ids() -> list[str]:
  """推送目标群：`CHANGE_FORECAST_PUSH_CHAT_ID` 可逗号/中文逗号分隔多群，保序去重、去空。

  为空则返回 `[]`（不推送，**不回退逐园区群**）。
  """
  raw = (getattr(settings, 'CHANGE_FORECAST_PUSH_CHAT_ID', '') or '').strip()
  ids: list[str] = []
  for part in raw.replace('，', ',').split(','):
    chat = part.strip()
    if chat and chat not in ids:
      ids.append(chat)
  return ids


def push_chat_id() -> str:
  """兼容旧调用：返回首个推送群（无则空串）。多群请用 `push_chat_ids()`。"""
  ids = push_chat_ids()
  return ids[0] if ids else ''


def cron_daily() -> str:
  return (getattr(settings, 'CHANGE_FORECAST_CRON', '') or '0 19 * * *').strip()


def cron_progress() -> str:
  return (getattr(settings, 'CHANGE_FORECAST_PROGRESS_CRON', '') or '0 11 * * *').strip()


def cron_refresh() -> str:
  return (getattr(settings, 'CHANGE_FORECAST_REFRESH_CRON', '') or '0 0-18,20-23 * * *').strip()
