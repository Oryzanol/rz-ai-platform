"""被压缩消息的原文归档与回读（对齐 DeerFlow task_continuity，存储换成 JSONL）

压缩会把「旧消息」整条删掉、只留一段 LLM 摘要 —— 摘要是有损的，实体名/编号/数值
都可能被改写（实测：模型把「惠州园区」的工单号前缀 HZ 展开成「杭州」）。所以事实不
能只靠摘要承载：**原文必须可寻址、可按需取回**。

对齐 DeerFlow `agents/task_continuity/archive.py` 的语义（与存储后端无关的部分）：
- 只归档可见文本 + tool_calls 参数；排除 SystemMessage、隐藏注入、reasoning/图片块；
- `source_id = 'r' + sha256({role, message_id, name, text})[:32]`，对**未截断全文**
  哈希 → 截断不改变 id，重复 capture 幂等；
- 归档目录按会话隔离（`{AGENT_ANALYSIS_DATA_DIR}/{thread_id}/task_history/`），
  读取路径由当前请求的 thread_id 决定，天然不跨会话；
- **摘要生成成功之后**才归档（DeerFlow 注释：为一段不存在的摘要 flush 会导致下轮
  重复工作）。

与 DeerFlow 的差异（rz 单进程、单会话量级小）：
- 存储用 JSONL 追加，不引 SQLite/FTS5；检索用纯 Python 的中文 bigram 倒排
  （分词逻辑照搬它的 `_tokens`，英文整词 + 中文 2-gram）；
- 不存 delegation/skill 台账、不做多租户目录层级。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from core.sandbox.datasets import thread_dir

logger = logging.getLogger(__name__)

# 容量上限（照搬 DeerFlow task_continuity_config 的默认值）
MAX_BATCHES = 32
MAX_RECORDS_PER_BATCH = 256
MAX_RECORD_CHARS = 16000
# 单条超长工具结果的归档上限（上限比单条消息宽：它整份就是一次查询的结果，
# 截了就没法「回读全文」了；受工具自身 AGENT_MAX_TOOL_OUTPUT_CHARS 约束）
MAX_TOOL_SOURCE_CHARS = 200000

SOURCE_ID_PATTERN = re.compile(r'r[a-f0-9]{32}')
_EXCERPT_CHARS = 600
_READ_PAGE_CHARS = 4000

# 中文 bigram 分词：只保留字母数字与汉字
_WORD_RE = re.compile(r'[^\W_]+')
_CJK_RE = re.compile(r'[\u3400-\u9fff]')


def digest(value: Any) -> str:
  """稳定哈希（中文不转义、key 排序），用于 source_id / batch_id。"""
  payload = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
  return hashlib.sha256(payload.encode()).hexdigest()


def bigrams(text: str) -> list[str]:
  """检索用 token：英文整词小写，中文切 2-gram（照搬 DeerFlow `_tokens`）。"""
  tokens: list[str] = []
  for word in _WORD_RE.findall(text.casefold()):
    if _CJK_RE.search(word):
      if len(word) == 1:
        tokens.append(word)
      else:
        tokens.extend(word[i:i + 2] for i in range(len(word) - 1))
    else:
      tokens.append(word)
  return list(dict.fromkeys(tokens))


def _message_text(content: Any) -> str:
  """取消息可见文本；list content 只保留 str 与 text 块（丢弃 reasoning/图片）。"""
  if isinstance(content, str):
    return content
  if isinstance(content, list):
    parts = []
    for block in content:
      if isinstance(block, str):
        parts.append(block)
      elif isinstance(block, dict) and block.get('type') == 'text':
        parts.append(block.get('text') or '')
    return '\n'.join(p for p in parts if p)
  if content is None:
    return ''
  return str(content)


def records(messages: list, cap: int = MAX_RECORD_CHARS) -> list[dict]:
  """把消息归一化为归档条目（排除不可信/无信息的注入消息）。"""
  out: list[dict] = []
  for message in messages:
    if isinstance(message, dict):
      role = message.get('type') or message.get('role') or ''
      kwargs = message.get('additional_kwargs') or {}
      message_id = message.get('id')
      name = message.get('name')
      tool_calls = message.get('tool_calls') or []
      content = message.get('content')
    else:
      role = getattr(message, 'type', '') or ''
      kwargs = getattr(message, 'additional_kwargs', None) or {}
      message_id = getattr(message, 'id', None)
      name = getattr(message, 'name', None)
      tool_calls = getattr(message, 'tool_calls', None) or []
      content = getattr(message, 'content', None)

    # 只归档 Human/AI/Tool；框架注入的隐藏块与 ephemeral 数据没有归档价值
    if role not in ('human', 'ai', 'tool'):
      continue
    if kwargs.get('hide_from_ui') or (name or '').startswith('__'):
      continue

    text = _message_text(content)
    if tool_calls:
      text += ('\nTool calls: ' + json.dumps(
        [{'name': c.get('name'), 'args': c.get('args'), 'id': c.get('id')}
         for c in tool_calls if isinstance(c, dict)],
        ensure_ascii=False, default=str,
      ))
    if not text.strip():
      continue

    source = {'role': role, 'message_id': str(message_id or ''), 'name': name or '', 'text': text}
    out.append({
      'id': 'r' + digest(source)[:32],
      'role': role,
      'message_id': source['message_id'],
      'name': source['name'],
      'text': text[:cap],
      'truncated': len(text) > cap,
    })
  return out


def history_file(thread_id: str) -> Path:
  """该会话的归档文件路径。"""
  return thread_dir(thread_id) / 'task_history' / 'history.jsonl'


def load_batches(thread_id: str) -> list[dict]:
  """读取该会话的全部归档批次（损坏行跳过，不影响其余）。"""
  path = history_file(thread_id)
  if not thread_id or not path.is_file():
    return []
  batches: list[dict] = []
  try:
    with path.open('r', encoding='utf-8') as fh:
      for line in fh:
        line = line.strip()
        if not line:
          continue
        try:
          row = json.loads(line)
        except (ValueError, TypeError):
          continue
        if isinstance(row, dict) and isinstance(row.get('sources'), list):
          batches.append(row)
  except OSError as e:
    logger.warning('读取历史归档失败 thread=%s: %s', thread_id, e)
    return []
  return batches


def capture(thread_id: str, messages: list) -> dict:
  """归档即将被删的那批消息，返回要写进 state 的 task_history。

  返回 `{'batches': [...], 'omitted_records': int, 'status': 'available'|'unavailable'}`。
  幂等：同一批内容重复 capture 不会重复落盘。容量超限时淘汰最旧批次。
  """
  sources = records(messages)
  if not sources or not thread_id:
    return _empty_history()

  omitted = max(0, len(sources) - MAX_RECORDS_PER_BATCH)
  sources = sources[-MAX_RECORDS_PER_BATCH:]
  batches = _append_batch(thread_id, sources)
  if batches is None:
    return _empty_history()

  logger.info(
    '历史归档完成 thread=%s: 本批 %d 条（截断 %d 条），累计 %d 批',
    thread_id, len(sources), omitted, len(batches),
  )
  return {
    'batches': [b['batch_id'] for b in batches],
    'omitted_records': omitted,
    'status': 'available',
  }


def store_source(
  thread_id: str, name: str, text: str, role: str = 'tool',
  cap: int = MAX_TOOL_SOURCE_CHARS,
) -> str | None:
  """把单条超长工具结果的**全文**存入归档，返回 source_id（供 history_read 回读）。

  用于「工具结果超出上下文预算」时替代按字符硬切：归档留全文，上下文里只放结构化
  摘要 + source_id。存档失败返回 None（调用方回退到旧的截断行为）。
  """
  if not thread_id or not text:
    return None
  source = {'role': role, 'message_id': '', 'name': name or '', 'text': text}
  record = {
    'id': 'r' + digest(source)[:32],
    'role': role,
    'message_id': '',
    'name': name or '',
    'text': text[:cap],
    'truncated': len(text) > cap,
  }
  batches = _append_batch(thread_id, [record])
  if batches is None:
    return None
  logger.info(
    '工具结果全文已归档 thread=%s tool=%s %d 字符 → %s',
    thread_id, name, len(text), record['id'],
  )
  return record['id']


def _append_batch(thread_id: str, sources: list[dict]) -> list[dict] | None:
  """追加一个批次（幂等 + 淘汰最旧），返回全部批次；失败返回 None。"""
  if not sources:
    return None
  batch_id = digest([thread_id, sources])
  batches = load_batches(thread_id)
  if any(b.get('batch_id') == batch_id for b in batches):
    return batches
  batches.append({'batch_id': batch_id, 'created': int(time.time()), 'sources': sources})
  batches = batches[-MAX_BATCHES:]
  try:
    path = history_file(thread_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.jsonl.tmp')
    with tmp.open('w', encoding='utf-8') as fh:
      for b in batches:
        fh.write(json.dumps(b, ensure_ascii=False) + '\n')
    tmp.replace(path)
  except OSError as e:
    logger.warning('写入历史归档失败 thread=%s: %s', thread_id, e)
    return None
  return batches


def _empty_history() -> dict:
  return {'batches': [], 'omitted_records': 0, 'status': 'unavailable'}


def normalize_task_history(value: object) -> dict:
  """校验/限界 state 里的 task_history（损坏则标 unavailable，不抛错）。"""
  if not isinstance(value, dict) or not value:
    return {}
  batches = value.get('batches')
  if not isinstance(batches, list):
    return _empty_history()
  valid = [b for b in batches[-MAX_BATCHES:]
           if isinstance(b, str) and re.fullmatch(r'[a-f0-9]{64}', b)]
  omitted = value.get('omitted_records')
  if not isinstance(omitted, int) or isinstance(omitted, bool) or omitted < 0:
    omitted = 0
  status = value.get('status')
  if status not in ('available', 'unavailable'):
    status = 'unavailable'
  return {'batches': list(dict.fromkeys(valid)), 'omitted_records': omitted, 'status': status}


def search(thread_id: str, query: str, limit: int = 8) -> dict:
  """在归档里按关键词检索（中文 bigram），返回带 source_id 的摘录。"""
  terms = bigrams(query or '')[:32]
  if not terms:
    return {'status': 'empty_query', 'results': []}
  batches = load_batches(thread_id)
  if not batches:
    return {'status': 'unavailable', 'results': []}

  hits: list[tuple[int, dict]] = []
  for batch in batches:
    for source in batch.get('sources', []):
      text = source.get('text') or ''
      source_grams = set(bigrams(text[:4000]))
      score = sum(1 for t in terms if t in source_grams)
      if score:
        hits.append((score, {**source, 'text': text[:_EXCERPT_CHARS], 'batch_id': batch.get('batch_id')}))

  hits.sort(key=lambda x: -x[0])
  return {'status': 'available', 'results': [s for _, s in hits[:limit]]}


def read(thread_id: str, source_id: str, offset: int = 0) -> dict:
  """按 source_id 读归档原文（分页 4000 字）。"""
  if not SOURCE_ID_PATTERN.fullmatch(source_id or '') or offset < 0:
    return {'status': 'invalid_source_or_offset', 'results': []}
  for batch in load_batches(thread_id):
    for source in batch.get('sources', []):
      if source.get('id') == source_id:
        text = source.get('text') or ''
        page = text[offset:offset + _READ_PAGE_CHARS]
        return {
          'status': 'available',
          'results': [{
            'id': source_id,
            'role': source.get('role'),
            'name': source.get('name'),
            'truncated': source.get('truncated', False),
            'text': page,
            'next_offset': offset + _READ_PAGE_CHARS if offset + _READ_PAGE_CHARS < len(text) else None,
          }],
        }
  return {'status': 'source_unavailable', 'results': []}
