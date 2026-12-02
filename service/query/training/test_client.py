"""Offline authentication regressions: python -m unittest service.query.training.test_client."""
import asyncio
import json
import unittest
from types import SimpleNamespace

import httpx

from .client import TrainingClient, TrainingError, from_settings


PATH = '/training/backend/v1/plan/index'


class TrainingAuthTests(unittest.IsolatedAsyncioTestCase):
    async def test_expired_token_relogin_and_replay_same_query(self):
        for expired in (httpx.Response(401), httpx.Response(200, json={'code': 401})):
            seen, logins = [], []
            async def login():
                logins.append(1)
                return 'replacement'
            def handler(req):
                seen.append((req.headers['Authorization'], str(req.url)))
                return expired if len(seen) == 1 else httpx.Response(200, json={'code': 0, 'data': []})
            c = TrainingClient('https://example.test', login, initial_token='old',
                               transport=httpx.MockTransport(handler))
            self.assertEqual(await c.get(PATH, {'page': 2, 'size': 10}), [])
            self.assertEqual(len(logins), 1)
            self.assertEqual([x[0] for x in seen], ['Bearer old', 'Bearer replacement'])
            self.assertEqual(seen[0][1], seen[1][1])

    async def test_retry_is_bounded(self):
        attempts, logins = [], []
        async def login():
            logins.append(1)
            return 'replacement'
        def handler(req):
            attempts.append(1)
            return httpx.Response(401)
        c = TrainingClient('https://example.test', login, initial_token='old',
                           transport=httpx.MockTransport(handler))
        with self.assertRaises(TrainingError):
            await c.get(PATH)
        self.assertEqual((len(attempts), len(logins)), (2, 1))
        self.assertEqual(c._token, '')

    async def test_no_login_for_permission_business_or_network_failures(self):
        for response in (httpx.Response(403), httpx.Response(500),
                         httpx.Response(200, json={'code': -1, 'msg': '计划没有包含任何学员'}),
                         httpx.Response(200, text='not json')):
            async def login():
                self.fail('Must not reauthenticate for this response')
            c = TrainingClient('https://example.test', login, initial_token='old',
                               transport=httpx.MockTransport(lambda req: response))
            with self.assertRaises(TrainingError):
                await c.get(PATH)

    async def test_concurrent_expiry_refreshes_once(self):
        logins = []
        async def login():
            logins.append(1)
            await asyncio.sleep(.01)
            return 'new'
        async def handler(req):
            if req.headers['Authorization'] == 'Bearer old':
                await asyncio.sleep(.01)
                return httpx.Response(401)
            return httpx.Response(200, json={'code': 0, 'data': {'ok': True}})
        c = TrainingClient('https://example.test', login, initial_token='old',
                           transport=httpx.MockTransport(handler))
        result = await asyncio.gather(*(c.get(PATH) for _ in range(5)))
        self.assertEqual(len(logins), 1)
        self.assertTrue(all(r['ok'] for r in result))

    async def test_empty_token_and_foreign_urls_rejected(self):
        async def login():
            return ''
        c = TrainingClient('https://example.test', login)
        for path in (PATH, 'https://elsewhere.test', '/training/../user/login',
                     '/training/%2e%2e/user', '/training/list?token=x'):
            with self.assertRaises(TrainingError):
                await c.get(path)

    def settings(self, **updates):
        values = dict(TRAINING_BASE_URL='https://example.test', TRAINING_TIMEOUT=10,
                      TRAINING_API_TOKEN='', TRAINING_AUTH_ERROR_CODES='401',
                      TRAINING_LOGIN_URL='https://example.test/login',
                      TRAINING_USERNAME='test-user', TRAINING_PASSWORD='test-password',
                      TRAINING_LOGIN_USER_FIELD='account', TRAINING_LOGIN_PASSWORD_FIELD='secret',
                      TRAINING_LOGIN_TOKEN_PATH='data.accessToken', TRAINING_LOGIN_SUCCESS_CODE=7,
                      TRAINING_AUTH_MODE='direct', TRAINING_ALLOW_PRIVATE_HTTP_LOGIN=False,
                      TRAINING_LOGIN_ENCODING='json', TRAINING_LOGIN_EXTRA_JSON='{}')
        return SimpleNamespace(**(values | updates))

    async def test_account_login_contract_and_cached_token(self):
        seen = []
        def handler(req):
            seen.append(req)
            if req.url.path == '/login':
                self.assertEqual(json.loads(req.content), {'account': 'test-user', 'secret': 'test-password'})
                return httpx.Response(200, json={'code': 7, 'data': {'accessToken': 'fresh'}})
            self.assertEqual(req.headers['Authorization'], 'Bearer fresh')
            return httpx.Response(200, json={'code': 0, 'data': {'total': 58}})
        c = from_settings(self.settings(), transport=httpx.MockTransport(handler))
        self.assertEqual(await c.get(PATH), {'total': 58})
        await c.get(PATH)
        self.assertEqual(sum(r.url.path == '/login' for r in seen), 1)

    async def test_login_failure_is_sanitized_and_not_retried(self):
        attempts = []
        def handler(req):
            attempts.append(1)
            return httpx.Response(200, json={'code': -1, 'msg': 'test-password fresh'})
        c = from_settings(self.settings(), transport=httpx.MockTransport(handler))
        with self.assertRaises(TrainingError) as raised:
            await c.get(PATH)
        self.assertNotIn('test-password', str(raised.exception))
        self.assertEqual(len(attempts), 1)

    async def test_missing_contract_and_success_as_expiry_rejected(self):
        c = from_settings(self.settings(TRAINING_LOGIN_URL=''))
        with self.assertRaises(TrainingError):
            await c.get(PATH)
        with self.assertRaises(TrainingError):
            from_settings(self.settings(TRAINING_AUTH_ERROR_CODES='0,401'))

    async def test_management_login_exchange_and_actual_expiry_code(self):
        seen = []
        def handler(req):
            seen.append(req)
            if req.url.path.endswith('/user/login/v1'):
                self.assertEqual(json.loads(req.content), {'user': 'test-user', 'password': 'test-password'})
                return httpx.Response(200, json={'code': 1, 'data': {
                    'success': True, 'token': 'management-secret', 'user': {'kingdeeUid': '12345'}}})
            if '/user/dandang/user/token/' in req.url.path:
                self.assertTrue(str(req.url).startswith('http://192.168.88.18/center/'))
                self.assertTrue(req.url.path.endswith('/12345'))
                self.assertEqual(req.headers['token'], 'management-secret')
                return httpx.Response(200, json={'code': 1, 'data': 'training-secret'})
            if req.headers['Authorization'] == 'Bearer stale':
                return httpx.Response(200, json={'code': -3, 'msg': '认证失败，请重新登录'})
            self.assertEqual(req.headers['Authorization'], 'Bearer training-secret')
            return httpx.Response(200, json={'code': 0, 'data': {'total': 58}})
        s = self.settings(TRAINING_LOGIN_URL='http://192.168.88.18/center/user/login/v1',
                          TRAINING_AUTH_MODE='mgmt_person', TRAINING_ALLOW_PRIVATE_HTTP_LOGIN=True,
                          TRAINING_LOGIN_USER_FIELD='user', TRAINING_LOGIN_PASSWORD_FIELD='password',
                          TRAINING_LOGIN_TOKEN_PATH='data.token', TRAINING_LOGIN_SUCCESS_CODE=1,
                          TRAINING_AUTH_ERROR_CODES='401,-3', TRAINING_API_TOKEN='stale')
        c = from_settings(s, transport=httpx.MockTransport(handler))
        self.assertEqual(await c.get(PATH, {'page': 7}), {'total': 58})
        self.assertEqual(len(seen), 4)
        self.assertEqual(seen[0].url, seen[-1].url)

    async def test_reuses_management_credentials_and_derives_matching_exchange_host(self):
        def handler(req):
            if req.url.path.endswith('/user/login/v1'):
                self.assertEqual(str(req.url), 'http://192.168.1.10/center/user/login/v1')
                self.assertEqual(json.loads(req.content), {'user':'service-user','password':'service-password'})
                return httpx.Response(200,json={'code':1,'data':{'token':'management','user':{'kingdeeUid':'123'}}})
            if '/user/dandang/user/token/' in req.url.path:
                self.assertEqual(str(req.url), 'http://192.168.1.10/center/user/dandang/user/token/123')
                return httpx.Response(200,json={'code':1,'data':'training'})
            return httpx.Response(200,json={'code':0,'data':{'ok':True}})
        s=self.settings(TRAINING_AUTH_MODE='mgmt_person',TRAINING_USERNAME='',TRAINING_PASSWORD='',
            MGMT_USERNAME='service-user',MGMT_PASSWORD='service-password',MGMT_BASE_URL='http://192.168.1.10/center',
            TRAINING_LOGIN_URL='',TRAINING_ALLOW_PRIVATE_HTTP_LOGIN=True,TRAINING_LOGIN_USER_FIELD='user',
            TRAINING_LOGIN_PASSWORD_FIELD='password',TRAINING_LOGIN_TOKEN_PATH='data.token',TRAINING_LOGIN_SUCCESS_CODE=1)
        c=from_settings(s,transport=httpx.MockTransport(handler))
        self.assertEqual(await c.get(PATH),{'ok':True})
        s.TRAINING_USERNAME='dedicated-user'
        c=from_settings(s,transport=httpx.MockTransport(handler))
        with self.assertRaises(TrainingError): await c.get(PATH)

    async def test_private_http_opt_in_and_public_http_rejection(self):
        for url, allowed in [('http://192.168.88.18/login', False),
                             ('http://8.8.8.8/login', True), ('http://example.test/login', True)]:
            c = from_settings(self.settings(TRAINING_LOGIN_URL=url,
                                            TRAINING_ALLOW_PRIVATE_HTTP_LOGIN=allowed))
            with self.assertRaises(TrainingError):
                await c.get(PATH)

    async def test_exchange_failure_does_not_expose_or_use_management_token(self):
        seen = []
        def handler(req):
            seen.append(req)
            if req.url.path.endswith('/user/login/v1'):
                return httpx.Response(200, json={'code': 1, 'data': {
                    'token': 'management-secret', 'user': {'kingdeeUid': '123'}}})
            return httpx.Response(200, json={'code': -1, 'msg': 'management-secret'})
        c = from_settings(self.settings(TRAINING_AUTH_MODE='mgmt_person',
                          TRAINING_LOGIN_URL='https://example.test/user/login/v1',
                          TRAINING_LOGIN_TOKEN_PATH='data.token', TRAINING_LOGIN_SUCCESS_CODE=1),
                          transport=httpx.MockTransport(handler))
        with self.assertRaises(TrainingError) as raised:
            await c.get(PATH)
        self.assertNotIn('management-secret', str(raised.exception))
        self.assertEqual(len(seen), 2)


if __name__ == '__main__':
    unittest.main()
