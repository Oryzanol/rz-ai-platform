"""变更预报工作流：每小时刷新快照，每天 11:00 推变更进度、19:00 推预报+进展（单群文件）。

三条预设同族：
- `change_forecast__all__hourly`：只 `collect()` + `store.save()`，**不建运行记录、不推送**
  （页面只读快照；刷新失败下次重试，不污染运行历史）。
- `change_forecast__all__progress`（11:00）：把当日「变更进度」（日常变更统计 xlsx +
  合成图）推到 `CHANGE_FORECAST_PUSH_CHAT_ID`。
- `change_forecast__all__daily`（19:00）：刷新快照 → 推明日「变更预报」xlsx + 概览图 +
  明细图 → 再推一次当日「变更进展」（统计 xlsx + 合成图）；统计推送失败只记 warning，
  不影响预报推送。所有图都**隔离在各自 xlsx 之后**、失败只 warning，不影响整轮状态。

**只推 `CHANGE_FORECAST_PUSH_CHAT_ID`，绝不逐园区群推送**（旧 `_push` 逐园区卡片已停用）。
该配置可**逗号分隔多群**（当前＝变更通报测试群 + 全国运营监控中心）：取数/生成 xlsx/画图
**只做一次**，再逐个群分发；某一个群失败只记 warning、不影响其它群。
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime

from models.scheduled_task import RunStatus
from service.scheduled_task import repository as repo
from service.scheduled_task.change_forecast import config, render, service, store, xlsx

logger = logging.getLogger(__name__)


async def generate_snapshot(now: datetime | None = None) -> dict:
  """collect + 落快照，返回快照 payload。供页面「立即生成」与每小时刷新调用。"""
  payload = await service.collect(now)
  await store.save(payload['date'], payload)
  return payload


def _norm_park(name: str) -> str:
  text = (name or '').strip()
  for suffix in ('数据中心', '园区'):
    if text.endswith(suffix):
      text = text[:-len(suffix)]
  return text


def _match_chat(park: str, mapping: dict[str, str]) -> str:
  """园区名匹配：去后缀后互相包含即命中（唯一命中才用，多个命中视为不匹配）。"""
  target = _norm_park(park)
  if not target:
    return ''
  hits = [chat for key, chat in mapping.items()
          if _norm_park(key) and (_norm_park(key) in target or target in _norm_park(key))]
  return hits[0] if len(hits) == 1 else ''


async def _push(payload: dict) -> tuple[list[str], list[str]]:
  """【已停用】逐园区推卡片。已被单群文件推送（`_push_forecast`）取代，仅留历史实现，
  勿在新增逻辑中调用 —— 它按 `config.park_chat_map()` 向各园区群推送，违反「只发测试群」。"""
  from service.feishu.reply import create_card
  mapping = config.park_chat_map()
  sent: list[str] = []
  skipped: list[str] = []
  for block in payload.get('parks') or []:
    park = block.get('park') or ''
    if not block.get('total'):
      continue
    chat_id = _match_chat(park, mapping)
    if not chat_id:
      skipped.append(park)
      continue
    try:
      await create_card(chat_id, render.park_markdown(block, payload.get('date', '')))
      sent.append(park)
    except Exception as e:        # noqa: BLE001 — 单园区推送失败不拖垮其余
      logger.warning('[ChangeForecast] 推送失败 park=%s: %s', park, e)
      skipped.append(park)
  return sent, skipped


def _as_chat_list(chat_ids: str | list[str]) -> list[str]:
  """入参统一成去重群列表：字符串按 `,`/`，` 切分，兼容单群旧调用。"""
  parts = (chat_ids.replace('，', ',').split(',')
           if isinstance(chat_ids, str) else list(chat_ids))
  out: list[str] = []
  for part in parts:
    chat = (part or '').strip()
    if chat and chat not in out:
      out.append(chat)
  return out


async def _push_forecast(chat_ids: str | list[str], full: dict) -> dict:
  """把快照的「明天」子集渲染成 xlsx + 概览图 + 明细图推到**多个群**，返回该子集 payload。

  xlsx 与两张图**只生成一次**，再逐群发送；某个群 xlsx 发送失败只记 warning、继续下一个群，
  全部群都失败才 raise（让定时任务 FAILED 并发通知）。每张图仍**各自独立 try/except**，失败只
  warning，不影响已发的 xlsx、另一张图与整轮状态。
  """
  from service.feishu.reply import create_file, create_image
  from service.scheduled_task.change_forecast import png

  targets = _as_chat_list(chat_ids)
  if not targets:
    raise RuntimeError('未配置推送群（CHANGE_FORECAST_PUSH_CHAT_ID）')

  window = service.tomorrow_window()
  payload = service.filter_window(full, window)
  payload['day'] = window['date']
  fname = f"变更预报_{window['date'].replace('-', '')}.xlsx"
  data = xlsx.to_bytes(payload)

  images: list[tuple[str, bytes]] = []
  for name, build in (('概览图', png.overview_to_bytes), ('明细图', png.detail_to_bytes)):
    try:
      images.append((name, build(payload)))
    except Exception as e:      # noqa: BLE001 — 单图生成失败不影响 xlsx 与另一张图
      logger.warning('[ChangeForecast] 变更预报%s生成失败: %s', name, e)

  pushed: list[str] = []
  failed: list[str] = []
  for chat in targets:
    try:
      await create_file(chat, data, fname)
    except Exception as e:      # noqa: BLE001 — 单群失败不拖垮其余群
      logger.warning('[ChangeForecast] 变更预报 xlsx 推送失败 chat=%s: %s', chat, e)
      failed.append(chat)
      continue
    for name, blob in images:
      try:
        await create_image(chat, blob)
      except Exception as e:    # noqa: BLE001 — 单图失败不影响 xlsx 与另一张图
        logger.warning('[ChangeForecast] 变更预报%s推送失败 chat=%s: %s', name, chat, e)
    pushed.append(chat)

  if not pushed:
    raise RuntimeError(f'变更预报推送全部失败：{",".join(failed)}')
  payload['images'] = len(images)
  payload['pushed'] = pushed
  payload['failed'] = failed
  return payload


async def _push_change_stats(chat_ids: str | list[str], now: datetime | None = None) -> dict:
  """推送当日「变更进展」（日常变更统计 xlsx + 合成图）到**多个群**，返回统计载荷。

  xlsx 与合成图**只生成一次**，再逐个群发送；某个群 xlsx 发送失败只记 warning、继续下一个群，
  全部群都失败才 raise（让定时任务 FAILED）。每张图仍**独立 try/except**：失败只 warning，
  不影响已发的 xlsx、其它群与整轮状态。图任一成功即 `image=True`。
  """
  from service.feishu.reply import create_file
  from service.scheduled_task.change_notice import build
  from service.scheduled_task.change_notice import workflow as change_workflow
  from service.scheduled_task.change_notice import xlsx as change_xlsx

  targets = _as_chat_list(chat_ids)
  if not targets:
    raise RuntimeError('未配置推送群（CHANGE_FORECAST_PUSH_CHAT_ID）')

  window = change_workflow.today_window(now)
  # 推送前主动刷新最近群消息（飞书可原地编辑，避免按旧正文推统计）。失败只告警、照常推送。
  try:
    await change_workflow.resync_recent()
  except Exception as e:
    logger.warning('[ChangeForecast] 推送前刷新群消息失败（继续推送）: %s', e)
  events = await change_workflow.collect_events(window['start_s'], window['end_s'])
  rows = build.to_rows(events, with_match=True)
  groups = build.overview(events)
  title = '变更统计明细'
  # 按园区分块 + 数据中心分组的版式（园区色带 + 首列纵向合并 + 统计概览）
  data = change_xlsx.to_bytes_grouped(rows, title=title, period=window['label'])
  fname = f"变更统计_{window['start'].strftime('%Y%m%d')}.xlsx"

  png: bytes | None = None
  try:
    from service.scheduled_task.change_notice import charts
    png = charts.combined_to_bytes(rows, title=title, period=window['label'])
  except Exception as e:        # noqa: BLE001 — 单图生成失败不影响 xlsx 与其它群
    logger.warning('[ChangeForecast] 变更统计图片生成失败: %s', e)

  from service.feishu.reply import create_image
  pushed: list[str] = []
  failed: list[str] = []
  image_ok = False
  for chat in targets:
    try:
      await create_file(chat, data, fname)
    except Exception as e:      # noqa: BLE001 — 单群失败不拖垮其余群
      logger.warning('[ChangeForecast] 变更统计 xlsx 推送失败 chat=%s: %s', chat, e)
      failed.append(chat)
      continue
    if png is not None:
      try:
        await create_image(chat, png)
        image_ok = True
      except Exception as e:    # noqa: BLE001 — 单图失败不影响 xlsx 与其它群
        logger.warning('[ChangeForecast] 变更统计图片推送失败 chat=%s: %s', chat, e)
    pushed.append(chat)

  if not pushed:
    raise RuntimeError(f'变更统计推送全部失败：{",".join(failed)}')

  return {'rows': len(rows), 'groups': groups, 'label': window['label'],
          'key': window['key'], 'image': image_ok, 'pushed': pushed, 'failed': failed}


async def _notify_outcome(task, run, status, final_text: str, error: str) -> None:
  recipients = [task.created_by]
  batch_key = ''
  if status == RunStatus.FAILED and task.created_by == repo.SYSTEM_USER_ID:
    recipients = await repo.alert_user_ids() or [task.created_by]
    batch_key = repo.alert_batch_key()
  if batch_key:
    title = '变更预报每日推送执行失败'
    body = f'「{task.name}」{(final_text or error).strip()[:120]}'
  else:
    title = (f"定时任务「{task.name}」执行"
             f"{'成功' if status == RunStatus.SUCCESS else '失败'}")
    body = (final_text or error).strip()[:80]
  for user_id in recipients:
    await repo.create_notification(
      user_id=user_id, task_id=task.task_id, task_name=task.name, run_id=run.run_id,
      status=status.value, title=title, body=body, batch_key=batch_key,
    )


async def _run_progress(task) -> None:
  """11:00：把当日「变更进度」（日常变更统计 xlsx）推到变更通报测试群。"""
  from service.scheduled_task.change_notice import workflow as change_workflow

  window = change_workflow.today_window()
  run_id = uuid.uuid4().hex
  thread_id = f'rz-agent-sched-{task.task_id}-{run_id}'
  run = await repo.create_run(task.task_id, run_id=run_id, thread_id=thread_id,
                              preset_key=task.template_id,
                              period_key=window['key'], period_label=window['label'])
  start_ts = time.time()
  error, final_text = '', ''
  counts: dict[str, int] | None = None
  try:
    chat_ids = config.push_chat_ids()
    if not chat_ids:
      raise RuntimeError('未配置 CHANGE_FORECAST_PUSH_CHAT_ID，无法推送变更进度')
    stats = await _push_change_stats(chat_ids)
    final_text = f"《变更统计（今日）》{stats['label']}：共 {stats['rows']} 条，已推送。"
    counts = {g['park']: g['total'] for g in stats['groups']}
    logger.info('[ChangeForecast] 变更进度推送完成 date=%s rows=%d',
                stats['key'], stats['rows'])
  except Exception as e:        # noqa: BLE001
    logger.exception('变更进度推送失败 task_id=%s', task.task_id)
    error = f'{type(e).__name__}: {str(e)[:400]}'

  duration_ms = int((time.time() - start_ts) * 1000)
  status = RunStatus.FAILED if error else RunStatus.SUCCESS
  await repo.finish_run(run.run_id, status=status, final_reply=final_text,
                        artifact_urls=[], error=error, duration_ms=duration_ms,
                        thread_id=thread_id, check_counts=counts)
  await _notify_outcome(task, run, status, final_text, error)


async def _run_daily(task) -> None:
  """19:00：推明日变更预报 xlsx + 再推一次当日变更进展（统计 xlsx）。"""
  run_id = uuid.uuid4().hex
  thread_id = f'rz-agent-sched-{task.task_id}-{run_id}'
  window = service.tomorrow_window()
  run = await repo.create_run(task.task_id, run_id=run_id, thread_id=thread_id,
                              preset_key=task.template_id,
                              period_key=window['date'], period_label=window['date'])
  start_ts = time.time()
  error, final_text = '', ''
  counts: dict[str, int] | None = None
  try:
    chat_ids = config.push_chat_ids()
    if not chat_ids:
      raise RuntimeError('未配置 CHANGE_FORECAST_PUSH_CHAT_ID，无法推送变更预报')
    full = await generate_snapshot()
    payload = await _push_forecast(chat_ids, full)
    final_text = render.summary_text(payload)
    counts = {p['park']: p['total'] for p in payload.get('parks') or []}
    # 变更进展（统计）推送失败不影响预报推送
    try:
      stats = await _push_change_stats(chat_ids)
      final_text += f"\n《变更统计（今日）》{stats['label']}：共 {stats['rows']} 条，已推送。"
    except Exception as e:      # noqa: BLE001
      logger.warning('[ChangeForecast] 变更统计推送失败（不影响预报）: %s', e)
      final_text += '\n变更统计推送失败。'
    logger.info('[ChangeForecast] 每日推送完成 date=%s total=%s',
                window['date'], payload['total'])
  except Exception as e:
    logger.exception('变更预报工作流失败 task_id=%s', task.task_id)
    error = f'{type(e).__name__}: {str(e)[:400]}'

  duration_ms = int((time.time() - start_ts) * 1000)
  status = RunStatus.FAILED if error else RunStatus.SUCCESS
  await repo.finish_run(run.run_id, status=status, final_reply=final_text,
                        artifact_urls=[], error=error, duration_ms=duration_ms,
                        thread_id=thread_id, check_counts=counts)
  await _notify_outcome(task, run, status, final_text, error)
  logger.info('[ChangeForecast] 每日推送结束 task_id=%s period=%s status=%s duration_ms=%s',
              task.task_id, window['date'], status.value, duration_ms)


async def run_change_forecast_task(task) -> None:
  """跑一轮变更预报。每小时只刷缓存；11:00 推进度；19:00 推预报+进展。**不抛异常**。"""
  template_id = getattr(task, 'template_id', '') or ''
  # 每小时缓存刷新：不建运行记录、不推送，失败下次重试
  if template_id.endswith('__hourly'):
    try:
      payload = await generate_snapshot()
      logger.info('[ChangeForecast] 缓存刷新完成 date=%s total=%s',
                  payload['date'], payload['total'])
    except Exception as e:        # noqa: BLE001
      logger.warning('[ChangeForecast] 缓存刷新失败: %s', e)
    return
  if template_id.endswith('__progress'):
    await _run_progress(task)
    return
  await _run_daily(task)
