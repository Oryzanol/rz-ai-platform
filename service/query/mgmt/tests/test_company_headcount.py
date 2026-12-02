"""query_company_headcount 纯逻辑自检（monkeypatch 掉取数，**不连网、不连库**）。

校验服务端聚合口径：每公司人数 = 该公司各部门 count 之和、全国合计、去重部门数、
单部门失败 fail-soft（不让整公司/整轮失败）。改 `_query_company_headcount` 后必跑：

  python -m service.query.mgmt.tests.test_company_headcount
"""

import asyncio

from service.query.mgmt import client


async def _run() -> None:
  companies = [
    {'companyId': 'C1', 'companyName': '润泽科技', 'gardenName': '廊坊园区', 'kingdee': 'sA8x'},
    {'companyId': 'C2', 'companyName': '平湖数据', 'gardenName': '平湖园区', 'kingdee': 'sA8y'},
  ]
  depts = {
    'C1': [{'deptId': 'D11', 'deptName': 'A1'}, {'deptId': 'D12', 'deptName': 'A2'}],
    'C2': [{'deptId': 'D21', 'deptName': 'A1'}],
  }
  counts = {'D11': 10, 'D12': 5, 'D21': 7}

  async def fake_list(user_id=None):
    return companies

  async def fake_call_ok(cap, params=None, on_behalf_of=None):
    if cap == 'mgmt.query_dept_list':
      return depts[params['company_id']]
    if cap == 'mgmt.query_user_list':
      return {'count': counts[params['dept_id']], 'users': []}
    raise AssertionError(f'unexpected capability {cap}')

  orig_list, orig_call = client._list_pen_companies, client.call
  try:
    client._list_pen_companies = fake_list
    client.call = fake_call_ok
    data = await client._query_company_headcount('u1')

    recs = {r['company_id']: r for r in data['records']}
    assert recs['C1']['headcount'] == 15, recs['C1']
    assert recs['C1']['dept_count'] == 2, recs['C1']
    assert recs['C1']['garden_name'] == '廊坊园区', recs['C1']
    assert recs['C2']['headcount'] == 7, recs['C2']
    assert data['total'] == 22, data['total']
    assert data['companies'] == 2, data['companies']

    # fail-soft：D21 抛错 → C2 人数少 7、标 dept_failed，但整轮不崩、C1 仍正确
    async def fake_call_fail(cap, params=None, on_behalf_of=None):
      if cap == 'mgmt.query_user_list' and params.get('dept_id') == 'D21':
        raise RuntimeError('boom')
      return await fake_call_ok(cap, params, on_behalf_of)

    client.call = fake_call_fail
    data2 = await client._query_company_headcount('u1')
    recs2 = {r['company_id']: r for r in data2['records']}
    assert recs2['C2']['dept_failed'] == 1, recs2['C2']
    assert recs2['C2']['headcount'] == 0, recs2['C2']
    assert recs2['C1']['headcount'] == 15, recs2['C1']
    assert data2['total'] == 15, data2['total']
  finally:
    client._list_pen_companies, client.call = orig_list, orig_call

  print('query_company_headcount: 11 项断言通过')


if __name__ == '__main__':
  asyncio.run(_run())
