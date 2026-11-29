#!/usr/bin/env python3
"""只读取数：把「某自然日变更统计明细」与「未来 N 天变更预报」导出成 JSON（服务器 backend 容器里跑）。

用途：本地渲染三张图片（分析图 / 统计表格图 / 预报表格图）时，真实数据只在服务器
（PG 群消息 + 综合管理平台 mgmt），渲染留在本地做。本脚本**不写业务库、不推送、不出图**，
只取数并 `print(json.dumps(...))` 到 stdout。

    docker cp deploy/scripts/dump_change_data.py rz-backend:/tmp/
    docker exec -w /app rz-backend python /tmp/dump_change_data.py --date 2026-11-27 \
        > /tmp/change_data.json

`--date` 缺省＝今天；给了就按该自然日整天（00:00~次日 00:00）统计。
输出：{"stats": {"label","key","rows":[...]}, "forecast": {<整段未来 N 天 payload>}}
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

# 既支持「仓库内直接跑」，也支持 docker cp 到 /tmp 后用 `-w /app` 跑。
for _root in (Path.cwd(), Path(__file__).resolve().parent.parent.parent):
  if (_root / 'service').is_dir() and str(_root) not in sys.path:
    sys.path.insert(0, str(_root))

_TZ = ZoneInfo('Asia/Shanghai')


def _day_window(date_str: str) -> dict:
  """`--date YYYY-MM-DD` → 该自然日整天（00:00~次日 00:00）；与 change_notice/cli.py 口径一致。"""
  start = datetime.strptime(date_str, '%Y-%m-%d').replace(tzinfo=_TZ)
  end = start + timedelta(days=1)
  return {
    'start_s': int(start.timestamp()), 'end_s': int(end.timestamp()),
    'key': start.strftime('%Y-%m-%d'), 'label': start.strftime('%Y-%m-%d'),
  }


async def _stats(window: dict) -> dict:
  from service.scheduled_task.change_notice import build
  from service.scheduled_task.change_notice import workflow as change_workflow

  events = await change_workflow.collect_events(window['start_s'], window['end_s'])
  rows = build.to_rows(events)
  return {'label': window['label'], 'key': window['key'], 'rows': rows}


async def _forecast() -> dict:
  """整段未来 N 天 payload（含全部园区/数据中心，非只截明天）。"""
  from service.scheduled_task.change_forecast import service

  return await service.collect()


async def _main() -> int:
  ap = argparse.ArgumentParser(description='只读取数：变更统计明细 + 未来 N 天变更预报')
  ap.add_argument('--date', default='', help='自然日 YYYY-MM-DD（缺省今天）')
  args = ap.parse_args()

  # 变更预报取数走统一平台层（mgmt 能力），需先按开关注册平台（正常启动时由 lifespan 完成）。
  from service.query.bootstrap import register_enabled_platforms

  register_enabled_platforms()

  if args.date:
    window = _day_window(args.date)
  else:
    from service.scheduled_task.change_notice import workflow as change_workflow
    window = change_workflow.today_window()

  stats = await _stats(window)
  forecast = await _forecast()
  print(json.dumps({'stats': stats, 'forecast': forecast}, ensure_ascii=False))
  return 0


if __name__ == '__main__':
  sys.exit(asyncio.run(_main()))
