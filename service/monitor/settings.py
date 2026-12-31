"""加载 config/monitor-targets.yaml。连接信息只来自该文件。"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_DEFAULT_PATH = _PROJECT_ROOT / 'config' / 'monitor-targets.yaml'
_EXAMPLE_PATH = _PROJECT_ROOT / 'config' / 'monitor-targets.example.yaml'

_CONTAINER_RE = r'^[A-Za-z0-9][A-Za-z0-9_.-]+$'


class MonitorConfigError(ValueError):
  """配置缺失或字段不合法。"""


@dataclass(frozen=True)
class SshConfig:
  host: str
  port: int
  user: str
  identity_file: str | None


@dataclass(frozen=True)
class Defaults:
  window_seconds: int = 120
  refresh_seconds: int = 30
  log_timezone: str = 'UTC'
  ssh_timeout_seconds: int = 90
  error_list_hours: int = 24
  error_retain_days: int = 30
  error_text_max_chars: int = 500


@dataclass(frozen=True)
class ServiceConfig:
  id: str
  name: str
  enabled: bool
  collector: str
  parser: str
  container: str | None = None
  docker_logs_stderr: bool = True
  url: str | None = None
  metrics: tuple[str, ...] = ()
  extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MonitorConfig:
  collect_mode: str
  ssh: SshConfig | None
  defaults: Defaults
  services: tuple[ServiceConfig, ...]
  source_path: str

  def enabled_services(self) -> list[ServiceConfig]:
    return [s for s in self.services if s.enabled]

  def service_by_id(self, service_id: str) -> ServiceConfig | None:
    for s in self.services:
      if s.id == service_id:
        return s
    return None


def service_refresh_seconds(cfg: MonitorConfig, svc: ServiceConfig) -> int:
  """页面轮询与采集间隔。Qwen 用 kpi_refresh_seconds，服务可自带 refresh_seconds。"""
  if svc.collector == 'qwen' and svc.extra.get('kpi_refresh_seconds') is not None:
    return int(svc.extra['kpi_refresh_seconds'])
  if svc.extra.get('refresh_seconds') is not None:
    return int(svc.extra['refresh_seconds'])
  return cfg.defaults.refresh_seconds


def config_path() -> Path:
  override = os.environ.get('MONITOR_TARGETS_FILE', '').strip()
  if override:
    return Path(override).expanduser()
  if _DEFAULT_PATH.is_file():
    return _DEFAULT_PATH
  return _EXAMPLE_PATH


def load_config(path: Path | None = None) -> MonitorConfig:
  cfg_path = path or config_path()
  if not cfg_path.is_file():
    raise MonitorConfigError(f'找不到监控配置: {cfg_path}')
  raw = yaml.safe_load(cfg_path.read_text(encoding='utf-8')) or {}
  if not isinstance(raw, dict):
    raise MonitorConfigError('监控配置必须是 YAML 映射')

  mode = str(raw.get('collect_mode') or 'auto').strip().lower()
  if mode not in ('ssh', 'local', 'auto'):
    raise MonitorConfigError(f'collect_mode 只能是 ssh / local / auto，收到 {mode!r}')

  ssh = _parse_ssh(raw.get('ssh'))
  if mode == 'ssh' and ssh is None:
    raise MonitorConfigError('collect_mode=ssh 时必须配置 ssh.host / ssh.user')

  defaults = _parse_defaults(raw.get('defaults') or {})
  services = tuple(_parse_service(item, i) for i, item in enumerate(raw.get('services') or []))
  if not services:
    raise MonitorConfigError('services 不能为空')
  ids = [s.id for s in services]
  if len(ids) != len(set(ids)):
    raise MonitorConfigError('services.id 不能重复')

  return MonitorConfig(
    collect_mode=mode,
    ssh=ssh,
    defaults=defaults,
    services=services,
    source_path=str(cfg_path),
  )


def _parse_ssh(raw: Any) -> SshConfig | None:
  if not raw:
    return None
  if not isinstance(raw, dict):
    raise MonitorConfigError('ssh 必须是映射')
  host = str(raw.get('host') or '').strip()
  user = str(raw.get('user') or '').strip()
  if not host or not user:
    raise MonitorConfigError('ssh.host 与 ssh.user 必填')
  port = int(raw.get('port') or 22)
  identity = raw.get('identity_file')
  identity_file = str(identity).strip() if identity else None
  return SshConfig(host=host, port=port, user=user, identity_file=identity_file)


def _parse_defaults(raw: Any) -> Defaults:
  if not isinstance(raw, dict):
    raise MonitorConfigError('defaults 必须是映射')
  window = int(raw.get('window_seconds') or 120)
  refresh = int(raw.get('refresh_seconds') or 30)
  timeout = int(raw.get('ssh_timeout_seconds') or 90)
  list_hours = int(raw.get('error_list_hours') or 24)
  retain_days = int(raw.get('error_retain_days') or 30)
  text_max = int(raw.get('error_text_max_chars') or 500)
  if window < 10 or window > 3600:
    raise MonitorConfigError('defaults.window_seconds 需在 10~3600')
  if refresh < 5 or refresh > 600:
    raise MonitorConfigError('defaults.refresh_seconds 需在 5~600')
  if list_hours < 1 or list_hours > 168:
    raise MonitorConfigError('defaults.error_list_hours 需在 1~168')
  if retain_days < 1 or retain_days > 365:
    raise MonitorConfigError('defaults.error_retain_days 需在 1~365')
  if text_max < 80 or text_max > 4000:
    raise MonitorConfigError('defaults.error_text_max_chars 需在 80~4000')
  tz = str(raw.get('log_timezone') or 'UTC').strip() or 'UTC'
  return Defaults(
    window_seconds=window,
    refresh_seconds=refresh,
    log_timezone=tz,
    ssh_timeout_seconds=timeout,
    error_list_hours=list_hours,
    error_retain_days=retain_days,
    error_text_max_chars=text_max,
  )


def _parse_service(raw: Any, index: int) -> ServiceConfig:
  if not isinstance(raw, dict):
    raise MonitorConfigError(f'services[{index}] 必须是映射')
  sid = str(raw.get('id') or '').strip()
  name = str(raw.get('name') or sid).strip()
  collector = str(raw.get('collector') or '').strip()
  if not sid or not collector:
    raise MonitorConfigError(f'services[{index}] 缺少 id 或 collector')
  parser = str(raw.get('parser') or collector).strip()
  container = raw.get('container')
  container_s = str(container).strip() if container else None
  if container_s and not re.fullmatch(_CONTAINER_RE, container_s):
    raise MonitorConfigError(f'非法容器名: {container_s}')
  metrics = tuple(str(m) for m in (raw.get('metrics') or []))
  known = {
    'id', 'name', 'enabled', 'collector', 'parser', 'container',
    'docker_logs_stderr', 'url', 'metrics',
  }
  extra = {k: v for k, v in raw.items() if k not in known}
  if collector == 'qwen' and extra.get('kpi_refresh_seconds') is not None:
    kpi_refresh = int(extra['kpi_refresh_seconds'])
    if kpi_refresh < 5 or kpi_refresh > 600:
      raise MonitorConfigError(f'{sid}.kpi_refresh_seconds 需在 5~600')
    extra['kpi_refresh_seconds'] = kpi_refresh
  if extra.get('refresh_seconds') is not None:
    svc_refresh = int(extra['refresh_seconds'])
    if svc_refresh < 5 or svc_refresh > 600:
      raise MonitorConfigError(f'{sid}.refresh_seconds 需在 5~600')
    extra['refresh_seconds'] = svc_refresh
  if collector == 'rag_deps':
    if not container_s:
      raise MonitorConfigError(f'{sid} 未配置 container')
    for key in ('embedding_probe', 'reranker_probe', 'mineru_probe'):
      url = str(extra.get(key) or '').strip()
      if not url:
        raise MonitorConfigError(f'{sid}.{key} 必填')
      extra[key] = url
    conc = int(extra.get('mineru_concurrency') or 3)
    if conc < 1 or conc > 64:
      raise MonitorConfigError(f'{sid}.mineru_concurrency 需在 1~64')
    extra['mineru_concurrency'] = conc
    slot_key = str(extra.get('mineru_slot_key') or '').strip()
    if not slot_key:
      raise MonitorConfigError(f'{sid}.mineru_slot_key 必填')
    extra['mineru_slot_key'] = slot_key
  return ServiceConfig(
    id=sid,
    name=name,
    enabled=bool(raw.get('enabled', True)),
    collector=collector,
    parser=parser,
    container=container_s,
    docker_logs_stderr=bool(raw.get('docker_logs_stderr', True)),
    url=str(raw['url']).strip() if raw.get('url') else None,
    metrics=metrics,
    extra=extra,
  )
