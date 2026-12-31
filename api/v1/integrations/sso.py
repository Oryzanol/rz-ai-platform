"""对外集成接口：票据单点登录签发（其他系统后台调用）。

对方后台在用户点击「跳转平台」时，带 `X-API-Key` 传当前用户手机号，
拿到一次性 ticket 与浏览器落地页地址 `login_url`；用户打开后由平台前端
调 `/api/v1/auth/ticket-login` 用 ticket 换 JWT（免输密码）。
契约与限制见 docs/features/sso-ticket-jump.md。
"""

import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel

from api.v1.integrations.common import IntegrationError, handle_errors
from config.settings import settings
from service.auth import sso_ticket

router = APIRouter(prefix='/sso')
logger = logging.getLogger(__name__)


class TicketRequest(BaseModel):
  phone: str = ''
  redirect: str = ''


@router.post('/ticket')
@handle_errors
async def issue_sso_ticket(body: TicketRequest, request: Request):
  if not settings.SSO_TICKET_ENABLED:
    raise IntegrationError('disabled', '票据单点登录未开启')
  phone = (body.phone or '').strip()
  if not sso_ticket.PHONE_RE.match(phone):
    raise IntegrationError('invalid_param', 'phone 须为 11 位手机号')
  try:
    redirect = sso_ticket.normalize_redirect(body.redirect)
  except ValueError as e:
    raise IntegrationError('invalid_param', str(e))
  try:
    ticket, ttl = sso_ticket.issue_ticket(phone, redirect)
  except sso_ticket.TicketStoreError:
    raise IntegrationError('upstream_unavailable', '票据存储暂不可用，请稍后重试')
  caller = request.headers.get('X-Caller', '')
  logger.info('SSO ticket 签发: caller=%s redirect=%s', caller or '-', redirect)
  return {
    'ticket': ticket,
    'expires_in': ttl,
    'login_url': sso_ticket.build_login_url(ticket, redirect),
  }
