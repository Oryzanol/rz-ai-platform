"""票据单点登录（其他系统跳转免登）：一次性 ticket 的签发与消费。

ticket 存 Redis（`{REDIS_PREFIX}sso:ticket:{ticket}` -> JSON `{phone, redirect, issued_at}`），
TTL 见 `SSO_TICKET_TTL_SECONDS`（默认 60s）；消费用 Lua GET+DEL 原子完成，只能用一次。
见 docs/features/sso-ticket-jump.md。
"""

from datetime import datetime
import json
import logging
import re
import secrets
from urllib.parse import quote

from config.redis_conn import redis_manager
from config.settings import settings

logger = logging.getLogger(__name__)

PHONE_RE = re.compile(r'^1[3-9]\d{9}$')
DEFAULT_REDIRECT = '/assistant'
_MAX_REDIRECT_LEN = 500

# 原子「取值并删除」：一次调用完成，防并发重放拿到同一张票
_GETDEL_LUA = (
  "local v = redis.call('GET', KEYS[1]); "
  "if v then redis.call('DEL', KEYS[1]) end; return v"
)


class TicketStoreError(Exception):
  """票据存储（Redis）不可用：调用方转 5xx，让对方按可重试处理。"""


def normalize_redirect(redirect: str | None) -> str:
  """校验站内跳转路径：只允许单斜杠开头的相对路径（挡 `//evil.com`、`/\\evil.com`）。"""
  path = (redirect or '').strip()
  if not path:
    return DEFAULT_REDIRECT
  if len(path) > _MAX_REDIRECT_LEN:
    raise ValueError('redirect 过长')
  if not path.startswith('/') or path.startswith('//'):
    raise ValueError('redirect 只允许站内路径（须以单个 / 开头）')
  if '\\' in path or any(ord(c) < 0x20 or ord(c) == 0x7f for c in path):
    raise ValueError('redirect 含非法字符')
  return path


def _ticket_key(ticket: str) -> str:
  return f'{settings.REDIS_PREFIX}sso:ticket:{ticket}'


def _client():
  return redis_manager.client


def issue_ticket(phone: str, redirect: str = '', *, client=None) -> tuple[str, int]:
  """签发一次性 ticket。返回 `(ticket, ttl_seconds)`；Redis 异常抛 TicketStoreError。"""
  if not PHONE_RE.match(phone or ''):
    raise ValueError('phone 须为 11 位手机号')
  target = normalize_redirect(redirect)
  ttl = max(1, int(settings.SSO_TICKET_TTL_SECONDS))
  ticket = secrets.token_urlsafe(32)
  payload = json.dumps({
    'phone': phone,
    'redirect': target,
    'issued_at': int(datetime.now().timestamp()),
  }, ensure_ascii=False)
  try:
    (client or _client()).set(_ticket_key(ticket), payload, ex=ttl)
  except Exception as e:
    raise TicketStoreError(f'票据写入失败: {e}') from e
  return ticket, ttl


def consume_ticket(ticket: str, *, client=None) -> dict | None:
  """消费一次性 ticket。不存在/已用过/已过期返回 None；Redis 异常抛 TicketStoreError。"""
  token = (ticket or '').strip()
  if not token or len(token) > 200:
    return None
  try:
    raw = (client or _client()).eval(_GETDEL_LUA, 1, _ticket_key(token))
  except Exception as e:
    raise TicketStoreError(f'票据读取失败: {e}') from e
  if not raw:
    return None
  if isinstance(raw, bytes):
    raw = raw.decode('utf-8', 'replace')
  try:
    data = json.loads(raw)
  except ValueError:
    return None
  if not isinstance(data, dict) or not data.get('phone'):
    return None
  return data


def build_login_url(ticket: str, redirect: str) -> str:
  """拼浏览器落地页地址：`{SSO_ENTRY_BASE_URL}/sso?ticket=..&redirect=..`（base 为空则相对路径）。"""
  base = (settings.SSO_ENTRY_BASE_URL or '').rstrip('/')
  query = f'ticket={quote(ticket, safe="")}&redirect={quote(redirect, safe="")}'
  if not base:
    logger.warning('SSO_ENTRY_BASE_URL 未配置，login_url 返回相对路径')
  return f'{base}/sso?{query}'
