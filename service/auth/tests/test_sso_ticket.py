"""票据单点登录自检（纯 assert、不连库不连 Redis）。

覆盖：redirect 校验（挡 `//` 协议相对地址、反斜杠、控制字符）、
签发→消费一次成功→二次失败（GETDEL 原子性，用假 Redis 模拟）、
过期失效、非法手机号、Redis 异常转 TicketStoreError、
签发接口 handler（开关关闭 / 参数非法 / 成功返回 login_url / 存储故障转 502）、
兑换接口 handler（开关关闭 / 空票 / 无效票 / 成功返回登录结构）。
跑法：`python -m service.auth.tests.test_sso_ticket`
"""

import asyncio
import json

from starlette.requests import Request

from api.v1 import auth as auth_api
from api.v1.integrations import sso as sso_api
from config.settings import settings
from service.auth import auth_service, sso_ticket


class FakeRedis:
  """极简 Redis：只支持 set(ex=)/eval(GETDEL 脚本)，带时钟推进模拟过期。"""

  def __init__(self):
    self.store: dict[str, tuple[str, float]] = {}
    self.now = 1000.0
    self.fail = False

  def _live(self, key: str):
    item = self.store.get(key)
    if not item:
      return None
    value, exp = item
    if self.now >= exp:
      self.store.pop(key, None)
      return None
    return value

  def set(self, key, value, ex=None):
    if self.fail:
      raise ConnectionError('redis down')
    self.store[key] = (value, self.now + (ex or 10**9))

  def eval(self, script, numkeys, key):
    if self.fail:
      raise ConnectionError('redis down')
    value = self._live(key)
    if value is not None:
      self.store.pop(key, None)
    return value


def _request(headers: dict | None = None) -> Request:
  raw = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
  return Request({
    'type': 'http', 'http_version': '1.1', 'method': 'POST', 'scheme': 'http',
    'path': '/api/v1/integrations/sso/ticket', 'raw_path': b'/',
    'query_string': b'', 'headers': raw, 'client': ('127.0.0.1', 12345),
    'server': ('test', 80),
  })


def _with_flags(fn):
  """临时打开 SSO_TICKET_ENABLED / 设置入口地址，结束还原。"""

  async def wrapper():
    old = (settings.SSO_TICKET_ENABLED, settings.SSO_ENTRY_BASE_URL,
           settings.SSO_TICKET_TTL_SECONDS)
    settings.SSO_TICKET_ENABLED = True
    settings.SSO_ENTRY_BASE_URL = 'http://10.100.17.151/'
    settings.SSO_TICKET_TTL_SECONDS = 60
    try:
      await fn()
    finally:
      (settings.SSO_TICKET_ENABLED, settings.SSO_ENTRY_BASE_URL,
       settings.SSO_TICKET_TTL_SECONDS) = old

  return wrapper


def test_redirect_validation():
  assert sso_ticket.normalize_redirect('') == '/assistant'
  assert sso_ticket.normalize_redirect(None) == '/assistant'
  assert sso_ticket.normalize_redirect('/compliance') == '/compliance'
  assert sso_ticket.normalize_redirect('/assistant?a=1') == '/assistant?a=1'
  for bad in ('//evil.com', 'https://evil.com', '/\\evil.com', 'assistant', '/a b\x00'):
    try:
      sso_ticket.normalize_redirect(bad)
      raise AssertionError(f'应拒绝: {bad!r}')
    except ValueError:
      pass
  try:
    sso_ticket.normalize_redirect('/' + 'a' * 600)
    raise AssertionError('超长应拒绝')
  except ValueError:
    pass


def test_issue_consume_once():
  fake = FakeRedis()
  ticket, ttl = sso_ticket.issue_ticket('13800138000', '/compliance', client=fake)
  assert ttl == 60 and len(ticket) >= 32
  payload = sso_ticket.consume_ticket(ticket, client=fake)
  assert payload['phone'] == '13800138000'
  assert payload['redirect'] == '/compliance'
  # 一次性：第二次消费不到
  assert sso_ticket.consume_ticket(ticket, client=fake) is None
  # 不存在 / 空串
  assert sso_ticket.consume_ticket('nope', client=fake) is None
  assert sso_ticket.consume_ticket('', client=fake) is None


def test_expiry():
  fake = FakeRedis()
  ticket, _ = sso_ticket.issue_ticket('13800138000', '', client=fake)
  fake.now += 61
  assert sso_ticket.consume_ticket(ticket, client=fake) is None


def test_issue_rejects_bad_phone():
  fake = FakeRedis()
  for bad in ('', '12345', '23800138000', '1380013800a'):
    try:
      sso_ticket.issue_ticket(bad, '', client=fake)
      raise AssertionError(f'应拒绝手机号: {bad!r}')
    except ValueError:
      pass


def test_store_errors():
  fake = FakeRedis()
  fake.fail = True
  try:
    sso_ticket.issue_ticket('13800138000', '', client=fake)
    raise AssertionError('应抛 TicketStoreError')
  except sso_ticket.TicketStoreError:
    pass
  try:
    sso_ticket.consume_ticket('some-ticket', client=fake)
    raise AssertionError('应抛 TicketStoreError')
  except sso_ticket.TicketStoreError:
    pass


def test_login_url():
  old = settings.SSO_ENTRY_BASE_URL
  try:
    settings.SSO_ENTRY_BASE_URL = 'http://10.100.17.151/'
    url = sso_ticket.build_login_url('a-b_c', '/assistant?x=1')
    assert url == (
      'http://10.100.17.151/sso?ticket=a-b_c&redirect=%2Fassistant%3Fx%3D1'
    ), url
    settings.SSO_ENTRY_BASE_URL = ''
    assert sso_ticket.build_login_url('t', '/assistant').startswith('/sso?ticket=t&')
  finally:
    settings.SSO_ENTRY_BASE_URL = old


def test_issue_handler():
  fake = FakeRedis()
  old_client = sso_ticket._client
  sso_ticket._client = lambda: fake

  async def run():
    # 开关关闭 → disabled(404)
    settings.SSO_TICKET_ENABLED = False
    resp = await sso_api.issue_sso_ticket(sso_api.TicketRequest(phone='13800138000'), _request())
    body = json.loads(resp.body)
    assert resp.status_code == 404 and body['error']['code'] == 'disabled'

    settings.SSO_TICKET_ENABLED = True
    # 手机号非法
    resp = await sso_api.issue_sso_ticket(sso_api.TicketRequest(phone='123'), _request())
    body = json.loads(resp.body)
    assert resp.status_code == 400 and body['error']['code'] == 'invalid_param'
    # redirect 非法
    resp = await sso_api.issue_sso_ticket(
      sso_api.TicketRequest(phone='13800138000', redirect='//evil.com'), _request())
    assert resp.status_code == 400
    # 成功（handle_errors 成功分支直接返回 ok(dict)）
    resp = await sso_api.issue_sso_ticket(
      sso_api.TicketRequest(phone='13800138000', redirect='/compliance'),
      _request({'X-Caller': 'other-system'}))
    body = resp if isinstance(resp, dict) else json.loads(resp.body)
    assert body['ok'] is True
    data = body['data']
    assert data['expires_in'] == 60
    assert data['login_url'].startswith('http://10.100.17.151/sso?ticket=')
    assert '%2Fcompliance' in data['login_url']
    # 签发的票能被消费
    payload = sso_ticket.consume_ticket(data['ticket'], client=fake)
    assert payload['phone'] == '13800138000' and payload['redirect'] == '/compliance'
    # 存储故障 → 502 upstream_unavailable
    fake.fail = True
    resp = await sso_api.issue_sso_ticket(
      sso_api.TicketRequest(phone='13800138000'), _request())
    body = json.loads(resp.body)
    assert resp.status_code == 502 and body['error']['code'] == 'upstream_unavailable'

  try:
    asyncio.run(_with_flags(run)())
  finally:
    sso_ticket._client = old_client


def test_ticket_login_handler():
  from fastapi import HTTPException
  fake = FakeRedis()
  old_client = sso_ticket._client
  sso_ticket._client = lambda: fake
  old_login = auth_service.ticket_login
  calls = []

  async def fake_login(phone, ip=''):
    calls.append((phone, ip))
    return {'access_token': 'a', 'refresh_token': 'r',
            'user': {'user_id': 'u1', 'permissions': []}}

  auth_service.ticket_login = fake_login
  try:
    ticket, _ = sso_ticket.issue_ticket('13800138000', '/assistant', client=fake)

    async def run():
      # 开关关闭 → 403
      settings.SSO_TICKET_ENABLED = False
      try:
        await auth_api.ticket_login(auth_api.TicketLoginRequest(ticket=ticket), _request())
        raise AssertionError('应 403')
      except HTTPException as e:
        assert e.status_code == 403
      settings.SSO_TICKET_ENABLED = True
      # 空票 → 400
      try:
        await auth_api.ticket_login(auth_api.TicketLoginRequest(ticket=' '), _request())
        raise AssertionError('应 400')
      except HTTPException as e:
        assert e.status_code == 400
      # 成功
      res = await auth_api.ticket_login(
        auth_api.TicketLoginRequest(ticket=ticket), _request())
      assert res['ok'] is True and res['data']['access_token'] == 'a'
      assert res['data']['user']['agent_enabled'] in (True, False)
      assert calls == [('13800138000', '127.0.0.1')]
      # 同一张票再次使用 → 无效
      try:
        await auth_api.ticket_login(auth_api.TicketLoginRequest(ticket=ticket), _request())
        raise AssertionError('重放应 400')
      except HTTPException as e:
        assert e.status_code == 400

    asyncio.run(_with_flags(run)())
  finally:
    sso_ticket._client = old_client
    auth_service.ticket_login = old_login


def test_ticket_login_phone_disabled_rejected():
  # 复用真实的 ticket_login 逻辑（mock 模块级 user_service 单例）
  import importlib
  # 注意：`service.auth` 包的 __init__ 把 `auth_service` 属性设成了实例，
  # `import service.auth.auth_service as x` 会拿到那个实例，必须走 import_module
  auth_mod = importlib.import_module('service.auth.auth_service')

  class FakeUserService:
    def __init__(self, user):
      self.user = user

    async def get_by_phone(self, phone):
      return self.user

  old = auth_mod.user_service
  auth_mod.user_service = FakeUserService({'user_id': 'u', 'status': 'DISABLED'})
  try:
    try:
      asyncio.run(auth_mod.auth_service.ticket_login('13800138000'))
      raise AssertionError('DISABLED 应拒绝')
    except ValueError as e:
      assert '禁用' in str(e)
  finally:
    auth_mod.user_service = old


def test_create_user_from_ticket():
  # 票据自动建号：无密码（hash/salt 空串）、ACTIVE、默认角色、不写 mgmt 绑定
  import importlib
  us_mod = importlib.import_module('service.auth.user_service')

  class FakeUsers:
    def __init__(self):
      self.docs = []

    async def insert_one(self, doc):
      self.docs.append(doc)

  fake = FakeUsers()

  class FakeDb:
    users = fake

  class FakeMongo:
    db = FakeDb()

  old = us_mod.mongodb_manager
  us_mod.mongodb_manager = FakeMongo()
  try:
    uid = asyncio.run(
      us_mod.user_service.create_user_from_ticket('13800138000', 'power_user'))
    assert fake.docs and fake.docs[0]['user_id'] == uid
    doc = fake.docs[0]
    assert doc['status'] == 'ACTIVE'
    assert doc['roles'] == ['power_user']
    assert doc['password_hash'] == '' and doc['password_salt'] == ''
    assert 'mgmt_username' not in doc and 'mgmt_password_enc' not in doc
  finally:
    us_mod.mongodb_manager = old


if __name__ == '__main__':
  test_redirect_validation()
  test_issue_consume_once()
  test_expiry()
  test_issue_rejects_bad_phone()
  test_store_errors()
  test_login_url()
  test_issue_handler()
  test_ticket_login_handler()
  test_ticket_login_phone_disabled_rejected()
  test_create_user_from_ticket()
  print('票据单点登录自检通过（10 项）')
