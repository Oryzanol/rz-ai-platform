"""系统监控 API：只给管理员。前端只调这里，不直接 SSH / Docker。"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from core.rbac import require_permission
from service.monitor.settings import MonitorConfigError
from service.monitor.snapshot import get_day_errors, get_metrics, health_payload, list_services

router = APIRouter(prefix='/monitor')


@router.get('/health')
@require_permission('system:admin')
async def monitor_health(request: Request):
  return await health_payload()


@router.get('/services')
@require_permission('system:admin')
async def monitor_services(request: Request):
  try:
    return await list_services()
  except MonitorConfigError as e:
    raise HTTPException(500, str(e)) from e


@router.get('/services/{service_id}/metrics')
@require_permission('system:admin')
async def monitor_metrics(request: Request, service_id: str):
  try:
    return await get_metrics(service_id)
  except KeyError:
    raise HTTPException(404, f'服务不存在或未启用: {service_id}') from None
  except MonitorConfigError as e:
    raise HTTPException(500, str(e)) from e


@router.get('/services/{service_id}/errors')
@require_permission('system:admin')
async def monitor_day_errors(
  request: Request, service_id: str, date: str, channel: str = '',
):
  try:
    return await get_day_errors(service_id, date, channel or None)
  except KeyError:
    raise HTTPException(404, f'服务不存在或未启用: {service_id}') from None
  except ValueError as e:
    raise HTTPException(400, str(e)) from e
  except MonitorConfigError as e:
    raise HTTPException(500, str(e)) from e
