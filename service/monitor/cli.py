"""本机核对采集：打印 JSON，不启 HTTP。会写入 Mongo 快照和错误日志。

    python -m service.monitor.cli
    python -m service.monitor.cli --service dcim-ingest
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from config.mongodb_conn import mongodb_manager
from service.monitor.snapshot import get_metrics, list_services
from service.monitor.worker import run_once


async def _run(service: str) -> dict:
  mongodb_manager.connect()
  await run_once(service or None)
  listing = await list_services()
  ids = [service] if service else [s['id'] for s in listing['services']]
  out = {'list': listing, 'metrics': {}}
  for sid in ids:
    out['metrics'][sid] = await get_metrics(sid)
  return out


def main(argv: list[str] | None = None) -> int:
  parser = argparse.ArgumentParser(description='系统监控采集核对')
  parser.add_argument('--service', default='', help='只采指定服务；缺省采全部启用服务')
  args = parser.parse_args(argv)
  out = asyncio.run(_run(args.service))
  json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
  sys.stdout.write('\n')
  failed = any(m.get('status') == 'error' for m in out['metrics'].values())
  return 1 if failed else 0


if __name__ == '__main__':
  raise SystemExit(main())
