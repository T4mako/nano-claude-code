"""
上下文压缩 —— 三层策略，保持活跃上下文尽量精简。

第一层：persist_large_output()
        超过 PERSIST_THRESHOLD 的工具输出保存到磁盘，替换为简短预览。

第二层：micro_compact()
        较早的工具结果（最近 KEEP_RECENT 个之外）压缩为一行占位符。

第三层：compact_history()
        整个对话过长时，调用模型生成摘要，从摘要继续工作。

三层均可自动触发，也可通过 "compact" 工具手动触发。
"""

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import os

from openai import OpenAI
from tools.sandbox import WORKDIR
from utils.compress_prompt import COMPRESS_SYSTEM

# 压缩参数

CONTEXT_LIMIT = int(os.getenv("CONTEXT_LIMIT", 100_000))  # 上下文窗口
KEEP_RECENT_TOOL_RESULTS = 10    # 保留最近 N 个工具结果完整不动
PERSIST_THRESHOLD = 30_000      # 字符数 —— 单条工具输出写盘阈值
PREVIEW_CHARS = 2_000           # 持久化后上下文里保留的预览字符数

TRANSCRIPT_DIR = WORKDIR / ".transcripts"
TOOL_RESULTS_DIR = WORKDIR / ".task_outputs" / "tool-results"


# 压缩状态
@dataclass
class CompactState:
    has_compacted: bool = False       # 是否已执行过压缩
    last_summary: str = ""            # 上次压缩生成的摘要
    recent_files: list[str] = field(default_factory=list)  # 最近读取的文件


# 文件访问记录
def track_recent_file(state: CompactState, path: str) -> None:
    """记录最近读取的文件路径，最多保留 5 个。"""
    if path in state.recent_files:
        state.recent_files.remove(path)
    state.recent_files.append(path)
    if len(state.recent_files) > 5:
        state.recent_files[:] = state.recent_files[-5:]


# 第一层：持久化大型工具输出
def persist_large_output(tool_use_id: str, output: str) -> str:
    """将过长的工具输出保存到磁盘，返回简短预览。

    小输出（≤ PERSIST_THRESHOLD 字符）原样返回，不做任何处理。
    """
    if len(output) <= PERSIST_THRESHOLD:
        return output

    TOOL_RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stored_path = TOOL_RESULTS_DIR / f"{tool_use_id}.txt"

    # 已存在则不覆盖（幂等）
    if not stored_path.exists():
        stored_path.write_text(output, encoding="utf-8")

    preview = output[:PREVIEW_CHARS]
    rel_path = stored_path.relative_to(WORKDIR)
    return (
        "<persisted-output>\n"
        f"Full output saved to: {rel_path}\n"
        f"Preview:\n{preview}\n"
        "</persisted-output>"
    )


# 上下文大小估算
def estimate_context_size(messages: list) -> int:
    """基于字符数的粗略上下文大小估算。"""
    return len(json.dumps(messages, default=str, ensure_ascii=False))


# 压缩旧工具结果
def micro_compact(messages: list) -> list:
    """将较早的工具结果压缩为一行占位符。

    最近 KEEP_RECENT_TOOL_RESULTS 条工具消息保持完整，其余就地缩短。
    """
    tool_indices = [
        i for i, m in enumerate(messages)
        if m.get("role") == "tool"
    ]

    if len(tool_indices) <= KEEP_RECENT_TOOL_RESULTS:
        return messages

    # 需要压缩的索引（最后 KEEP_RECENT 个以外的所有）
    for idx in tool_indices[:-KEEP_RECENT_TOOL_RESULTS]:
        msg = messages[idx]
        content = msg.get("content", "")
        if not isinstance(content, str) or len(content) <= 120:
            continue
        messages[idx] = {
            **msg,
            "content": "[Earlier tool result compacted. Re-run the tool if you need full detail.]",
        }

    return messages


# API 调用前的压缩入口
def pre_api_compress(
    client: OpenAI,
    model: str,
    messages: list,
    state: CompactState,
) -> list:
    """API 调用前的压缩，内部依次执行两层压缩：
    1. micro_compact  —— 压缩旧工具结果
    2. 自动 compact   —— 上下文过大时触发完整摘要
    """
    messages[:] = micro_compact(messages)

    if estimate_context_size(messages) > CONTEXT_LIMIT:
        print("[compression] auto-compact triggered")
        messages[:] = compact_history(client, model, messages, state)

    return messages


# 压缩前对话记录持久化
def write_transcript(messages: list) -> Path:
    """压缩前将完整对话保存为 JSONL 文件，便于审计或重启。"""
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)
    path = TRANSCRIPT_DIR / f"transcript_{int(time.time())}.jsonl"
    with path.open("w", encoding="utf-8") as f:
        for message in messages:
            f.write(json.dumps(message, default=str, ensure_ascii=False) + "\n")
    return path


# 第三层：完整历史压缩
def summarize_history(client: OpenAI, model: str, messages: list) -> str:
    """调用模型对对话生成结构化摘要。"""
    # 截断到约 8 万字符，确保摘要 prompt 本身能放进上下文
    conversation = json.dumps(messages, default=str, ensure_ascii=False)[:80_000]

    # 压缩提示词
    prompt = f"{COMPRESS_SYSTEM}\n\n{conversation}"

    response = client.chat.completions.create(
        model=model,
        messages=[{"role": "user", "content": prompt}],
        max_tokens=2000,
    )
    content = response.choices[0].message.content
    if not content:
        raise RuntimeError("压缩模型返回空内容，无法执行摘要")
    return content.strip()


def compact_history(
    client: OpenAI,
    model: str,
    messages: list,
    state: CompactState,
    focus: str | None = None,
) -> list:
    """用结构化摘要替换整个对话。

    1. 将完整对话写入磁盘（用于审计或恢复）。
    2. 调用模型生成对话摘要。
    3. 返回一条包含摘要的 user 消息，作为 agent 继续工作的起点。
    """
    # 压缩前大小
    before_size = estimate_context_size(messages)
    msg_count = len(messages)

    # 丢弃前先保存完整记录到磁盘
    transcript_path = write_transcript(messages)
    print(f"[compression] transcript saved → {transcript_path}")

    summary = summarize_history(client, model, messages)

    # 保留调用方指定的重点内容
    if focus:
        summary += f"\n\nFocus to preserve next: {focus}"

    # 保留最近访问的文件，方便压缩后重新打开
    if state.recent_files:
        recent_lines = "\n".join(f"- {p}" for p in state.recent_files)
        summary += f"\n\nRecent files to reopen if needed:\n{recent_lines}"

    state.has_compacted = True
    state.last_summary = summary

    new_messages = [{
        "role": "user",
        "content": (
            "This conversation was compacted so the agent can continue working.\n\n"
            f"{summary}"
        ),
    }]

    # 压缩后大小与压缩比
    after_size = estimate_context_size(new_messages)
    ratio = (1 - after_size / before_size) * 100 if before_size else 0
    print(
        f"[compression] {msg_count} messages, "
        f"{before_size:,} → {after_size:,} chars "
        f"({ratio:.1f}% reduced)"
    )

    return new_messages
