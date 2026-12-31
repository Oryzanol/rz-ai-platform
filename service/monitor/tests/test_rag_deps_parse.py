"""检索与解析日志、探活与刷新自检（纯 assert，不连 SSH / Docker）。

    python -m service.monitor.tests.test_rag_deps_parse
"""
from __future__ import annotations

from service.monitor.collectors import (
  CollectError, _assert_probe_url, _parse_slot, _probe_up, _rag_cards, _split_rag_bundle,
)
from service.monitor.parsers.rag_deps import parse_rag_logs
from service.monitor.settings import Defaults, ServiceConfig, load_config, service_refresh_seconds

_SVC = ServiceConfig(
  id='rag-deps', name='检索与解析', enabled=True,
  collector='rag_deps', parser='rag_deps', container='rz-backend',
)
_DEF = Defaults(window_seconds=120, refresh_seconds=30, log_timezone='UTC')

_SAMPLE = '''
2026-12-30T01:10:00.000000000Z 2026-12-30 01:10:00 | INFO  | - | core.model_gateway:283 | model=Qwen3-Embedding-8B embedding elapsed=0.42s count=8
2026-12-30T01:11:00.000000000Z 2026-12-30 01:11:00 | ERROR | x | core.model_gateway:278 | embedding error: connection reset
2026-12-30T01:12:00.000000000Z 2026-12-30 01:12:00 | WARNING | x | service.rag.pipeline.rag_service:1196 | [CrossEncoder] Reranker 调用失败，降级为原排序
2026-12-30T01:13:00.000000000Z 2026-12-30 01:13:00 | WARNING | x | service.rag.pipeline.rag_service:1149 | [CrossEncoder] RERANKER_BASE_URL 未配置，跳过精排
2026-12-30T01:14:00.000000000Z 2026-12-30 01:14:00 | INFO  | - | repository.ingestion.loader:806 | MinerU Gradio 开始解析: a.pdf (1.2 MB) -> http://example backend=vlm-engine is_ocr=True
2026-12-30T01:15:00.000000000Z 2026-12-30 01:15:00 | INFO  | - | repository.ingestion.loader:932 | MinerU Gradio 解析完成: a.pdf → markdown 120 chars
2026-12-30T01:16:00.000000000Z 2026-12-30 01:16:00 | WARNING | x | repository.ingestion.loader:537 | MinerU 本地 Gradio 解析失败，尝试云端: timeout
2026-12-30T01:17:00.000000000Z 2026-12-30 01:17:00 | WARNING | x | repository.ingestion.loader:546 | MinerU 解析失败，降级到 pypdf: boom
2026-12-30T01:18:00.000000000Z 2026-12-30 01:18:00 | WARNING | x | repository.ingestion.loader:717 | MinerU Gradio 并发闸不可用（fail-open）: redis down
2026-12-30T01:19:00.000000000Z 2026-12-30 01:19:00 | INFO  | - | uvicorn.access | GET /health 200
'''


def test_parse_channels_and_latency():
  out = parse_rag_logs(_SAMPLE, _SVC, _DEF)
  assert len(out['stream_embedding']) == 2
  assert any(i['outcome'] == 'ok' and i['elapsed_s'] == 0.42 for i in out['stream_embedding'])
  assert any(i['type'] == 'embedding错误' for i in out['stream_embedding'])
  assert len(out['stream_reranker']) == 2
  assert all(i['outcome'] == 'fail' for i in out['stream_reranker'])
  assert any(i['type'] == '成功' for i in out['stream_mineru'])
  assert any(i['type'] == '开始' for i in out['stream_mineru'])
  assert out['summary']['embedding_avg_s'] == 0.42
  assert out['summary']['embedding_p95_s'] == 0.42
  assert out['summary']['embedding_fail'] == 1
  assert out['summary']['reranker_fail'] == 2
  assert out['summary']['mineru_ok'] == 1
  assert out['summary']['mineru_degrade'] == 2
  assert out['summary']['mineru_fail'] == 1
  assert all(e['channel'] in ('embedding', 'reranker', 'mineru') for e in out['errors'])
  assert any(i['time'] == '2026-12-30 09:10:00' for i in out['stream_embedding'])
  print('ok parse channels and latency')


def test_bundle_and_probe():
  text = '\n'.join([
    '__RAG_LOGS__',
    'line',
    '__RAG_PROBE_embedding__',
    '200',
    '__RAG_PROBE_reranker__',
    '200',
    '__RAG_PROBE_mineru__',
    '000',
    '__RAG_SLOT__',
    '1',
  ])
  sections = _split_rag_bundle(text)
  assert sections['logs'] == 'line'
  assert _probe_up(sections['probe_embedding'])
  assert not _probe_up(sections['probe_mineru'])
  assert _parse_slot(sections['slot']) == 1
  assert _parse_slot('unknown') is None
  print('ok bundle and probe')


def test_probe_url_rules():
  _assert_probe_url('http://10.100.17.203:18888/v1/models')
  _assert_probe_url('http://10.100.17.203:7860/')
  for bad in (
    'https://10.100.17.203:18888/v1/models',
    'http://user:pass@10.100.17.203:18888/v1/models',
    'http://10.100.17.151:18116/v1',
    'http://10.100.17.151:2375/containers',
  ):
    try:
      _assert_probe_url(bad)
    except CollectError:
      continue
    raise AssertionError(f'应拒绝 {bad}')
  print('ok probe url rules')


def test_cards_probe_down_is_error():
  cards, status = _rag_cards(
    {
      'embedding_fail': 0, 'embedding_avg_s': None, 'embedding_p95_s': None,
      'reranker_fail': 0, 'mineru_fail': 0, 'mineru_degrade': 0,
    },
    {'embedding': True, 'reranker': True, 'mineru': False},
    0, 3,
  )
  by_key = {c['key']: c for c in cards}
  assert by_key['mineru_up']['value'] == '断开'
  assert by_key['mineru_slots']['value'] == '0 / 3'
  assert status == 'error'
  print('ok cards probe down')


def test_yaml_refresh():
  cfg = load_config()
  rag = cfg.service_by_id('rag-deps')
  assert rag is not None
  assert rag.name == '检索与解析'
  assert service_refresh_seconds(cfg, rag) == 10
  assert rag.extra.get('embedding_probe', '').startswith('http://')
  assert rag.extra.get('mineru_slot_key') == 'mineru:gradio:slots'
  assert cfg.collect_mode == 'ssh'
  print('ok yaml refresh')


if __name__ == '__main__':
  test_parse_channels_and_latency()
  test_bundle_and_probe()
  test_probe_url_rules()
  test_cards_probe_down_is_error()
  test_yaml_refresh()
  print('5 项通过')
