"""按 parser 名分发日志/健康检查结果。"""
from __future__ import annotations

from typing import Any, Callable

from service.monitor.parsers.dcim_ingest import parse_dcim_ingest
from service.monitor.parsers.qwen import parse_qwen
from service.monitor.parsers.rag_deps import parse_rag_deps
from service.monitor.settings import Defaults, ServiceConfig

ParserFn = Callable[[str, ServiceConfig, Defaults], dict[str, Any]]

PARSERS: dict[str, ParserFn] = {
  'dcim_ingest': parse_dcim_ingest,
  'qwen': parse_qwen,
  'rag_deps': parse_rag_deps,
}


def parse_payload(text: str, service: ServiceConfig, defaults: Defaults) -> dict[str, Any]:
  fn = PARSERS.get(service.parser)
  if fn is None:
    raise ValueError(f'未登记的 parser: {service.parser}')
  return fn(text, service, defaults)
