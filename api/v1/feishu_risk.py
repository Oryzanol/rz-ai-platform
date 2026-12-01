"""隐患识别机器人绑定 API（登录态，不加 require_permission）。

任何已登录用户可绑定/查看/解绑自己的隐患识别机器人账号；该机器人是**另一个飞书
组织**下的独立应用，open_id 命名空间与主机器人不同，落库字段也独立。
"""

from fastapi import APIRouter, HTTPException, Request

from service.auth.user_service import user_service
from service.feishu_risk import binding

router = APIRouter(prefix='/feishu-risk', tags=['feishu-risk'])


@router.get('/status')
async def feishu_risk_status(request: Request):
  """查看当前用户隐患识别机器人绑定状态。"""
  user = await user_service.get_by_id(request.state.user_id)
  if not user:
    raise HTTPException(404, '用户不存在')
  return {
    'ok': True,
    'data': {
      'lark_risk_bound': bool(user.get('lark_risk_open_id', '')),
      'lark_risk_name': user.get('lark_risk_name', ''),
    },
  }


@router.post('/connect')
async def feishu_risk_connect(request: Request):
  """生成一次性绑定码，用户到新飞书组织把验证码直接发给隐患识别机器人完成绑定。"""
  user_id = request.state.user_id
  code = binding.create_connect_code(user_id)
  return {
    'ok': True,
    'data': {'code': code, 'instruction': f'把验证码直接发给隐患识别机器人即可绑定：{code}'},
  }


@router.post('/unbind')
async def feishu_risk_unbind(request: Request):
  """解绑当前用户的隐患识别机器人账号。"""
  user_id = request.state.user_id
  await binding.unbind(user_id)
  return {'ok': True, 'message': '已解绑'}
