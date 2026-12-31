"""在本机或经 SSH 执行采集命令。collect_mode 只在这里分流。"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

from service.monitor.settings import MonitorConfig, ServiceConfig, SshConfig


class CollectError(RuntimeError):
  """采集命令失败。"""


def resolve_collect_mode(cfg: MonitorConfig, service: ServiceConfig) -> str:
  mode = cfg.collect_mode
  if mode in ('ssh', 'local'):
    return mode
  if service.container and _local_container_exists(service.container):
    return 'local'
  return 'ssh'


def run_collect(
  cfg: MonitorConfig,
  service: ServiceConfig,
  argv: list[str],
  *,
  merge_stderr: bool = False,
  remote_filter: str | None = None,
) -> str:
  """执行采集命令并返回文本。

  argv 是不含 shell 的参数列表。merge_stderr 时在目标侧做 2>&1。
  remote_filter 是目标侧 grep -E 的模式，用来丢掉无关日志。
  """
  mode = resolve_collect_mode(cfg, service)
  timeout = cfg.defaults.ssh_timeout_seconds
  if mode == 'local':
    return _run_local(argv, timeout=timeout, merge_stderr=merge_stderr, remote_filter=remote_filter)
  if cfg.ssh is None:
    raise CollectError('当前需要 SSH 采集，但配置里没有 ssh 段')
  return _run_ssh(
    cfg.ssh, argv, timeout=timeout, merge_stderr=merge_stderr, remote_filter=remote_filter,
  )


def local_container_exists(container: str) -> bool:
  return _local_container_exists(container)


def _local_container_exists(container: str) -> bool:
  try:
    proc = subprocess.run(
      ['docker', 'inspect', '-f', '{{.Id}}', container],
      capture_output=True, text=True, timeout=8, check=False,
    )
  except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
    return False
  return proc.returncode == 0 and bool(proc.stdout.strip())


def _run_local(
  argv: list[str], *, timeout: int, merge_stderr: bool, remote_filter: str | None,
) -> str:
  cmd = _shell_pipeline(argv, merge_stderr=merge_stderr, remote_filter=remote_filter)
  try:
    proc = subprocess.run(
      ['bash', '-lc', cmd],
      capture_output=True, text=True, timeout=timeout, check=False,
    )
  except FileNotFoundError as e:
    raise CollectError(f'本机找不到命令: {e}') from e
  except subprocess.TimeoutExpired as e:
    raise CollectError(f'本机采集超时（{timeout}s）') from e
  return _check_output(proc, where='本机')


def _run_ssh(
  ssh: SshConfig,
  argv: list[str],
  *,
  timeout: int,
  merge_stderr: bool,
  remote_filter: str | None,
) -> str:
  remote = _shell_pipeline(argv, merge_stderr=merge_stderr, remote_filter=remote_filter)
  cmd = [
    'ssh',
    '-o', 'BatchMode=yes',
    '-o', 'ConnectTimeout=8',
    '-o', 'StrictHostKeyChecking=yes',
    '-p', str(ssh.port),
  ]
  if ssh.identity_file:
    key = str(Path(ssh.identity_file).expanduser())
    if not os.path.isfile(key):
      raise CollectError(f'SSH 密钥不存在: {key}')
    cmd.extend(['-i', key])
  cmd.append(f'{ssh.user}@{ssh.host}')
  cmd.append(remote)
  try:
    proc = subprocess.run(
      cmd, capture_output=True, text=True, timeout=timeout, check=False,
    )
  except FileNotFoundError as e:
    raise CollectError('本机找不到 ssh 命令') from e
  except subprocess.TimeoutExpired as e:
    raise CollectError(f'SSH 采集超时（{timeout}s）') from e
  return _check_output(proc, where=f'SSH {ssh.user}@{ssh.host}')


def _shell_pipeline(argv: list[str], *, merge_stderr: bool, remote_filter: str | None) -> str:
  quoted = ' '.join(shlex.quote(a) for a in argv)
  if merge_stderr:
    quoted = f'{quoted} 2>&1'
  # pipefail：docker/ssh 失败不能被后面的 grep 吞掉
  cmd = f'set -o pipefail; {quoted}'
  if remote_filter:
    # grep 无匹配返回 1，当成空日志而不是采集失败
    cmd = f'{cmd} | grep -E {shlex.quote(remote_filter)}; status=$?; [ $status -eq 0 ] || [ $status -eq 1 ]'
  return cmd


def _check_output(proc: subprocess.CompletedProcess[str], *, where: str) -> str:
  if proc.returncode != 0:
    err = (proc.stderr or proc.stdout or '').strip()
    raise CollectError(f'{where} 采集失败（exit {proc.returncode}）: {err[:500]}')
  return proc.stdout or ''
