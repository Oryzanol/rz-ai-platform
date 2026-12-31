"""Qwen KPI 刷新与 Prometheus 双地址自检（纯 assert，不连 SSH / Docker）。

    python -m service.monitor.tests.test_qwen_refresh
"""
from __future__ import annotations

from service.monitor.collectors import (
  CollectError, _assert_prometheus_url, _split_qwen_bundle, resolve_prometheus_url,
)
from service.monitor.prometheus import INSTANT_QUERIES
from service.monitor.settings import (
  Defaults, MonitorConfig, ServiceConfig, SshConfig, load_config, service_refresh_seconds,
)


def _svc(**extra) -> ServiceConfig:
  return ServiceConfig(
    id='qwen35', name='Qwen3.5监控', enabled=True,
    collector='qwen', parser='qwen', container='rz-backend',
    extra={
      'prometheus_url': 'http://127.0.0.1:9090',
      'prometheus_url_local': 'http://rz-prometheus:9090',
      'kpi_refresh_seconds': 8,
      **extra,
    },
  )


def _cfg(mode: str, svc: ServiceConfig) -> MonitorConfig:
  return MonitorConfig(
    collect_mode=mode,
    ssh=SshConfig(host='10.0.0.1', port=22, user='range', identity_file=None),
    defaults=Defaults(),
    services=(svc,),
    source_path='test',
  )


def test_dual_prometheus_url():
  svc = _svc()
  assert resolve_prometheus_url(_cfg('ssh', svc), svc) == 'http://127.0.0.1:9090'
  assert resolve_prometheus_url(_cfg('local', svc), svc) == 'http://rz-prometheus:9090'
  print('ok dual prometheus url')


def test_prometheus_url_allowlist():
  _assert_prometheus_url('http://127.0.0.1:9090')
  _assert_prometheus_url('http://localhost:9090')
  _assert_prometheus_url('http://rz-prometheus:9090')
  _assert_prometheus_url('http://prometheus:9090')
  for bad in (
    'http://10.100.17.151:9090',
    'http://example.com:9090',
    'https://127.0.0.1:9090',
    'http://18116',
  ):
    try:
      _assert_prometheus_url(bad)
    except CollectError:
      continue
    raise AssertionError(f'应拒绝 {bad}')
  print('ok prometheus url allowlist')


def test_kpi_bundle_split():
  chunks = []
  for key in INSTANT_QUERIES:
    chunks.append(f'__QWEN_INSTANT_{key}__')
    chunks.append('{"status":"success","data":{"result":[]}}')
  sections = _split_qwen_bundle('\n'.join(chunks), kpi_only=True)
  assert set(sections) == {f'instant_{key}' for key in INSTANT_QUERIES}
  assert 'logs' not in sections
  print('ok kpi bundle split')


def test_yaml_refresh_and_urls():
  cfg = load_config()
  qwen = cfg.service_by_id('qwen35')
  dcim = cfg.service_by_id('dcim-ingest')
  rag = cfg.service_by_id('rag-deps')
  assert qwen is not None and dcim is not None and rag is not None
  assert cfg.defaults.refresh_seconds == 30
  assert service_refresh_seconds(cfg, qwen) == 8
  assert service_refresh_seconds(cfg, dcim) == 30
  assert service_refresh_seconds(cfg, rag) == 10
  assert qwen.extra.get('prometheus_url') == 'http://127.0.0.1:9090'
  assert qwen.extra.get('prometheus_url_local') == 'http://rz-prometheus:9090'
  assert cfg.collect_mode == 'ssh'
  print('ok yaml refresh and urls')


if __name__ == '__main__':
  test_dual_prometheus_url()
  test_prometheus_url_allowlist()
  test_kpi_bundle_split()
  test_yaml_refresh_and_urls()
  print('4 项通过')
