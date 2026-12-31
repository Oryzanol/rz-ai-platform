#!/usr/bin/env python3
"""fetch_row_details 并发化自检（纯 assert、不连网、mock caller）。

跑法：python -m tools.tests.test_fetch_row_details

断言口径：
  - 并发结果按下标保序（nos 顺序逐字一致），首条串行预热
  - 并发度受 MGMT_DETAIL_CONCURRENCY 约束且真的并发（在途峰值 2..conc）
  - 单条异常只标该条（{'ticketNo','error': 'Type: msg[:160]'}），其余照常给 fields
  - data.csv 缺号 / 非 dict 响应 / 同编号多单 note / max_rows 截断 note 逐字不变
  - 限流文案「请勿重复请求」与 HTTP 429 → 退避重试（3 次），成功则不落 error
  - 非限流异常不重试；文案含 429（工单 id）但无 response 不误判限流
  - 连续限流达阈值 → 本批剩余降级串行（在途峰值 1）
  - note_tail 两分支（change 能力 / 其他）
"""
import asyncio
import csv
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

from tools import analysis_tools as at


class _FakeResp:
  def __init__(self, status_code: int):
    self.status_code = status_code


class _FakeHttp429(Exception):
  def __init__(self):
    super().__init__('Client error 429 Too Many Requests')
    self.response = _FakeResp(429)


def _make_ds(root: Path, rows: list[tuple[str, str]],
             cap: str = 'mgmt.query_event_ticket') -> Path:
  root.mkdir(parents=True, exist_ok=True)
  with (root / 'data.csv').open('w', encoding='utf-8', newline='') as f:
    w = csv.writer(f)
    w.writerow(['ticketNo', 'ticketId'])
    for no, tid in rows:
      w.writerow([no, tid])
  (root / 'meta.json').write_text(json.dumps({'capability_id': cap}), encoding='utf-8')
  return root


class _Patch:
  def __init__(self, **kw):
    self._kw = kw
    self._saved: dict = {}

  def __enter__(self):
    for k, v in self._kw.items():
      self._saved[k] = getattr(at, k)
      setattr(at, k, v)
    return self

  def __exit__(self, *exc):
    for k, v in self._saved.items():
      setattr(at, k, v)
    return False


def _patch(caller, ds_dir: Path, conc: int = 4, backoffs: list | None = None):
  if backoffs is None:
    backoffs = []

  async def _fake_backoff(attempt: int) -> None:
    backoffs.append(attempt)

  return _Patch(
    _dataset_dir=lambda t, d: ds_dir,
    get_capability=lambda cap: object(),
    get_caller=lambda cap: caller,
    _pick_detail_fields=lambda cap, resp: dict(resp),
    _rate_limit_backoff=_fake_backoff,
    settings=SimpleNamespace(MGMT_DETAIL_CONCURRENCY=conc),
  ), backoffs


async def test_order_errors_notes_and_concurrency() -> None:
  with tempfile.TemporaryDirectory() as tmp:
    ds = _make_ds(Path(tmp) / 'ds', [
      ('T1', 'id1'), ('T2', 'id2'), ('T2', 'id2b'),
      ('T3', 'id3'), ('T4', 'id4'), ('T5', 'id5'),
    ])
    inflight = 0
    peak = 0
    caps: list[str] = []

    async def caller(cap, params, on_behalf_of=None):
      nonlocal inflight, peak
      caps.append(cap)
      tid = params['ticket_id']
      inflight += 1
      peak = max(peak, inflight)
      try:
        await asyncio.sleep(0.01)
        if tid == 'id5':
          raise RuntimeError('boom')
        if tid == 'id4':
          return ['not-a-dict']
        return {'tid': tid}
      finally:
        inflight -= 1

    nos = ['T1', 'T2', 'MISSING', 'T3', 'T4', 'T5', 'T1']
    p, _ = _patch(caller, ds, conc=4)
    with p:
      payload = await at.fetch_row_details('t', 'ds', nos, max_rows=len(nos))

    assert 'error' not in payload, payload
    assert all(c == 'mgmt.query_event_ticket_detail' for c in caps), caps
    rows = payload['rows']
    assert [r['ticketNo'] for r in rows] == nos, rows
    assert rows[0] == {'ticketNo': 'T1', 'fields': {'tid': 'id1'}}, rows[0]
    assert rows[1] == {
      'ticketNo': 'T2', 'fields': {'tid': 'id2'},
      'note': ('该编号在数据里有 2 条记录（同编号多单，通常同一告警重复开单），'
               '已取第一条；报告中可如实说明这一现象'),
    }, rows[1]
    assert rows[2] == {
      'ticketNo': 'MISSING', 'error': 'data.csv 里没有该编号（请用列表里的 ticketNo）',
    }, rows[2]
    assert rows[3] == {'ticketNo': 'T3', 'fields': {'tid': 'id3'}}, rows[3]
    assert rows[4] == {'ticketNo': 'T4', 'error': '详情返回结构异常'}, rows[4]
    assert rows[5] == {'ticketNo': 'T5', 'error': 'RuntimeError: boom'}, rows[5]
    assert rows[6] == {'ticketNo': 'T1', 'fields': {'tid': 'id1'}}, rows[6]
    assert 1 < peak <= 4, peak
    assert 'note' not in payload
    assert payload['note_tail'].startswith('「发生时间/完成时间」是**毫秒时间戳**'), payload


async def test_max_rows_note_and_change_note_tail() -> None:
  with tempfile.TemporaryDirectory() as tmp:
    ds = _make_ds(Path(tmp) / 'ds', [('T1', 'i1'), ('T2', 'i2'), ('T3', 'i3')],
                  cap='mgmt.query_change_ticket')

    async def caller(cap, params, on_behalf_of=None):
      return {'tid': params['ticket_id']}

    p, _ = _patch(caller, ds)
    with p:
      payload = await at.fetch_row_details('t', 'ds', ['T1', 'T2', 'T3'], max_rows=2)

    assert payload['note'] == '一次最多取 2 条，已只取前 2 个', payload
    assert len(payload['rows']) == 2
    assert payload['note_tail'].startswith('变更意图与风险控制请以'), payload


async def test_rate_limit_retry_and_no_false_positive() -> None:
  with tempfile.TemporaryDirectory() as tmp:
    ds = _make_ds(Path(tmp) / 'ds', [('A', 'ia'), ('B', 'ib'), ('C', 'ic')])
    seen: dict[str, int] = {}

    async def caller(cap, params, on_behalf_of=None):
      tid = params['ticket_id']
      n = seen.get(tid, 0)
      seen[tid] = n + 1
      if tid == 'ia' and n < 2:
        raise RuntimeError('综合管理平台调用失败 path=/wiporder/event/1: 请勿重复请求')
      if tid == 'ib' and n < 1:
        raise _FakeHttp429()
      if tid == 'ic':
        # 文案含 429（工单 id 里）但没有 response → 不是限流，不重试
        raise RuntimeError('综合管理平台调用失败 path=/wiporder/event/429999: 服务异常')
      return {'tid': tid}

    p, backoffs = _patch(caller, ds, conc=3)
    with p:
      payload = await at.fetch_row_details('t', 'ds', ['A', 'B', 'C'], max_rows=10)

    rows = payload['rows']
    assert rows[0] == {'ticketNo': 'A', 'fields': {'tid': 'ia'}}, rows[0]
    assert rows[1] == {'ticketNo': 'B', 'fields': {'tid': 'ib'}}, rows[1]
    assert rows[2] == {
      'ticketNo': 'C', 'error': 'RuntimeError: 综合管理平台调用失败 '
                                'path=/wiporder/event/429999: 服务异常',
    }, rows[2]
    assert sorted(backoffs) == [0, 0, 1], backoffs
    assert seen == {'ia': 3, 'ib': 2, 'ic': 1}, seen


async def test_consecutive_rate_limit_degrades_to_serial() -> None:
  with tempfile.TemporaryDirectory() as tmp:
    ds = _make_ds(Path(tmp) / 'ds',
                  [('A', 'ia'), ('B', 'ib'), ('C', 'ic'), ('D', 'id')])
    inflight = 0
    peak = 0

    async def caller(cap, params, on_behalf_of=None):
      nonlocal inflight, peak
      inflight += 1
      peak = max(peak, inflight)
      try:
        await asyncio.sleep(0.005)
        raise RuntimeError('请勿重复请求')
      finally:
        inflight -= 1

    p, backoffs = _patch(caller, ds, conc=4)
    with p:
      payload = await at.fetch_row_details('t', 'ds', ['A', 'B', 'C', 'D'], max_rows=10)

    rows = payload['rows']
    assert len(rows) == 4
    assert all(r == {'ticketNo': n, 'error': 'RuntimeError: 请勿重复请求'}
               for r, n in zip(rows, ['A', 'B', 'C', 'D'])), rows
    assert len(backoffs) == 12, backoffs
    assert peak == 1, peak  # 首条预热即触发降级 → 其余走串行锁


async def test_targets_exact_ticket_ids() -> None:
  """targets 模式按 ticketId 精确取（同编号多单各自取自己的详情），旧路径不变。"""
  with tempfile.TemporaryDirectory() as tmp:
    ds = _make_ds(Path(tmp) / 'ds',
                  [('T1', 'id1'), ('T1', 'id1b'), ('T2', 'id2')])

    async def caller(cap, params, on_behalf_of=None):
      return {'tid': params['ticket_id']}

    p, _ = _patch(caller, ds, conc=2)
    with p:
      payload = await at.fetch_row_details(
        't', 'ds', targets=[('T1', 'id1b'), ('T1', 'id1'), ('T2', 'id2')])
      assert payload['rows'] == [
        {'ticketNo': 'T1', 'ticketId': 'id1b', 'fields': {'tid': 'id1b'}},
        {'ticketNo': 'T1', 'ticketId': 'id1', 'fields': {'tid': 'id1'}},
        {'ticketNo': 'T2', 'ticketId': 'id2', 'fields': {'tid': 'id2'}},
      ], payload['rows']
      bad = await at.fetch_row_details('t', 'ds', targets=[('T1', 'nope')])
      assert bad['rows'] == [{
        'ticketNo': 'T1', 'ticketId': 'nope',
        'error': 'data.csv 里没有该记录（编号与 ticketId 不匹配）'}], bad['rows']
      # max_rows 按 targets 条数截断
      cut = await at.fetch_row_details('t', 'ds', targets=[('T1', 'id1b'), ('T2', 'id2')],
                                       max_rows=1)
      assert len(cut['rows']) == 1 and cut['note'] == '一次最多取 1 条，已只取前 1 个', cut

    # 旧 ticket_nos 路径仍按编号取第一条
    p, _ = _patch(caller, ds, conc=2)
    with p:
      legacy = await at.fetch_row_details('t', 'ds', ['T1'])
      assert legacy['rows'][0]['fields'] == {'tid': 'id1'}, legacy
      assert 'note' in legacy['rows'][0], legacy


async def main() -> int:
  await test_order_errors_notes_and_concurrency()
  await test_max_rows_note_and_change_note_tail()
  await test_rate_limit_retry_and_no_false_positive()
  await test_consecutive_rate_limit_degrades_to_serial()
  await test_targets_exact_ticket_ids()
  print('test_fetch_row_details: 5/5 OK')
  return 0


if __name__ == '__main__':
  raise SystemExit(asyncio.run(main()))
