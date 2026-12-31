"""Qwen 日志与 Prometheus 解析自检（纯 assert，不连 SSH / Docker）。

    python -m service.monitor.tests.test_qwen_parse
"""
from __future__ import annotations

from service.monitor.parsers.qwen import parse_qwen_logs
from service.monitor.prometheus import build_cards, parse_instant, parse_range
from service.monitor.settings import Defaults, ServiceConfig

_SVC = ServiceConfig(
  id='qwen35', name='Qwen3.5监控', enabled=True,
  collector='qwen', parser='qwen', container='rz-backend',
)
_DEF = Defaults(window_seconds=120, refresh_seconds=30, log_timezone='UTC')

_SAMPLE = '''
2026-12-28T01:38:09.000000000Z 2026-12-28 01:38:09 | INFO  | 0785c6fa3167 | service.agent.streaming:742 | agent 轮结束 thread=rz-agent-aaa tools=1 duration=42826ms stop=normal
2026-12-28T01:40:00.000000000Z 2026-12-28 01:40:00 | INFO  | 0785c6fa3167 | service.agent.streaming:742 | agent 轮结束 thread=rz-agent-bbb tools=2 duration=1000ms stop=first_token_timeout
2026-12-28T02:11:06.000000000Z 2026-12-28 02:11:06 | INFO  | - | core.model_gateway:123 | model=Qwen3.5-397B-A17B elapsed=1.08s tokens_in=597 tokens_out=42
2026-12-28T02:12:00.000000000Z 2026-12-28 02:12:00 | INFO  | - | core.model_gateway:187 | model=Qwen3.5-397B-A17B stream elapsed=2.50s tokens_in=10 tokens_out=20
2026-12-28T02:13:00.000000000Z 2026-12-28 02:13:00 | INFO  | - | core.model_gateway:249 | model=Qwen3.5-397B-A17B vision elapsed=0.80s images=2 tokens_in=30
2026-12-28T02:14:00.000000000Z 2026-12-28 02:14:00 | INFO  | - | core.model_gateway:283 | model=bge embedding elapsed=0.10s count=4
2026-12-28T03:02:42.000000000Z 2026-12-28 03:02:42 | ERROR | a70b83cde1cc | service.agent.streaming:688 | Agent stream error thread=rz-agent-ccc answer_len=0 answer_preview=''
2026-12-28T03:03:00.000000000Z 2026-12-28 03:03:00 | ERROR | x | service.agent.streaming:631 | 首 token 超时 thread=rz-agent-ddd 静默=30.0s 上限=30s msg_len=4 原文=timeout
2026-12-28T03:04:00.000000000Z 2026-12-28 03:04:00 | ERROR | x | core.model_gateway:117 | chat error: connection reset
2026-12-28T03:05:00.000000000Z 2026-12-28 03:05:00 | ERROR | x | core.model_gateway:179 | stream error: upstream closed
2026-12-28T03:06:00.000000000Z 2026-12-28 03:06:00 | INFO  | - | uvicorn.access | GET /health 200
'''


def test_platform_and_gateway_split():
  out = parse_qwen_logs(_SAMPLE, _SVC, _DEF)
  plat = out['stream_platform']
  gw = out['stream_gateway']
  assert len(plat) == 3  # 1 成功 + 2 失败；非 normal 的轮结束不另记
  assert len(gw) == 6    # 4 成功 + 2 失败
  assert any(i['time'] == '2026-12-28 09:38:09' for i in plat)  # UTC+8
  assert any(i['outcome'] == 'ok' and i['thread'] == 'rz-agent-aaa' for i in plat)
  assert any(i['type'] == '流错误' for i in plat)
  assert any(i['type'] == '首token超时' for i in plat)
  kinds = {i.get('call_kind') for i in gw if i['outcome'] == 'ok'}
  assert kinds == {'chat', 'stream', 'vision', 'embedding'}
  assert any(i['type'] == 'chat错误' for i in gw)
  assert any(i['type'] == 'stream错误' for i in gw)
  assert all(e['channel'] in ('platform', 'gateway') for e in out['errors'])
  assert len(out['errors']) == 4
  print('ok split')


def test_agent_stream_error_not_gateway():
  out = parse_qwen_logs(_SAMPLE, _SVC, _DEF)
  assert not any(i['type'] == 'stream错误' for i in out['stream_platform'])
  assert not any('Agent stream error' in (i.get('text') or '') for i in out['stream_gateway'])
  print('ok agent stream error channel')


def test_prometheus_instant_and_range():
  instant = parse_instant('{"status":"success","data":{"result":[{"value":[1,"1"]}]}}')
  assert instant == 1.0
  empty = parse_instant('{"status":"success","data":{"result":[]}}')
  assert empty is None
  nan = parse_instant('{"status":"success","data":{"result":[{"value":[1,"NaN"]}]}}')
  assert nan is None
  points = parse_range(
    '{"status":"success","data":{"result":[{"values":[[1798427733,"0.0038"],[1798428033,"NaN"]]}]}}',
    as_percent=True,
  )
  assert len(points) == 1
  assert points[0]['v'] == 0.38
  print('ok prometheus parse')


def test_card_thresholds():
  cards, status = build_cards({
    'up': 1, 'waiting': 0, 'running': 1, 'kv': 0.81, 'ttft_p95': 6, 'e2e_p95': 10,
  })
  by_key = {c['key']: c for c in cards}
  assert by_key['kv']['status'] == 'watch'
  assert by_key['kv']['value'] == 81.0
  assert by_key['ttft_p95']['status'] == 'watch'
  assert status == 'watch'
  cards, status = build_cards({
    'up': 0, 'waiting': 0, 'running': 0, 'kv': 0, 'ttft_p95': 1, 'e2e_p95': 1,
  })
  assert status == 'error'
  print('ok card thresholds')


if __name__ == '__main__':
  test_platform_and_gateway_split()
  test_agent_stream_error_not_gateway()
  test_prometheus_instant_and_range()
  test_card_thresholds()
  print('4 项通过')
