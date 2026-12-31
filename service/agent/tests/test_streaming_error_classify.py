"""LLM 异常 stop 标签归类自检（纯 assert，不连网不连库）：

`python -m service.agent.tests.test_streaming_error_classify`

起因：2026-12-25 生产 Agent 轮报 `Server disconnected without sending a response`
落进兜底分支，日志 `stop=` 是原始异常字符串、没法聚合统计「模型问题 vs 网络问题」。
现在统一归成稳定标签：llm_context_too_long / llm_timeout / llm_network_reset /
llm_upstream_5xx / llm_error:<Type>。
"""

from service.agent.streaming import _classify_llm_error


class _RemoteProtocolError(Exception):
  pass


class _APIConnectionError(Exception):
  pass


class _APITimeoutError(_APIConnectionError):
  pass


class _InternalServerError(Exception):
  status_code = 502


def main():
  # 真实形态：APIConnectionError 包着 RemoteProtocolError（__cause__ 链）
  conn = _APIConnectionError('Connection error.')
  conn.__cause__ = _RemoteProtocolError(
    'Server disconnected without sending a response.')
  assert _classify_llm_error(conn) == 'llm_network_reset', _classify_llm_error(conn)

  # 裸 RemoteProtocolError / ConnectionResetError 也归类为网络断连
  assert _classify_llm_error(_RemoteProtocolError('boom')) == 'llm_network_reset'
  assert _classify_llm_error(ConnectionResetError('reset')) == 'llm_network_reset'

  # APITimeoutError 是 APIConnectionError 子类：必须先判超时（顺序不可换）
  assert _classify_llm_error(_APITimeoutError('Request timed out.')) == 'llm_timeout'

  assert _classify_llm_error(Exception('maximum context length is 200000')) \
    == 'llm_context_too_long'
  assert _classify_llm_error(_InternalServerError('Error code: 502')) \
    == 'llm_upstream_5xx'
  assert _classify_llm_error(ValueError('boom')) == 'llm_error:ValueError'
  print('test_streaming_error_classify OK')


if __name__ == '__main__':
  main()
