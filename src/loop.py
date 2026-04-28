
import json
import os
import sys
from dataclasses import dataclass, field

try:
    import readline
    readline.parse_and_bind("set bind-tty-special-chars off")
    readline.parse_and_bind("set input-meta on")
    readline.parse_and_bind("set output-meta on")
    readline.parse_and_bind("set convert-meta off")
    readline.parse_and_bind("set enable-meta-keybindings on")
except ImportError:
    pass

from dotenv import load_dotenv
from openai import OpenAI

from tools.registry import _tools, handlers
from tools.todo import TODO
from tools.message import normalize_messages
from utils.logging import save_log
from utils.system_prompt import SYSTEM
from compression.context import (
    CompactState,
    persist_large_output,
    pre_api_compress,
    compact_history,
    track_recent_file,
)

load_dotenv(override=True)

# 创建代理
client = OpenAI(
    base_url=os.getenv("BASE_URL"),
    api_key=os.getenv("API_KEY"),
)
MODEL = os.getenv("MODEL_ID", "")

# 上下文压缩状态（全局单例）
COMPACT_STATE = CompactState()


@dataclass
class LoopState:

    messages: list = field(default_factory=list) # 完整的消息历史记录
    turn_count: int = 0 # 本次会话中模型已完成的轮次


def turn(state: LoopState, user_text: str) -> str | None:

    state.messages.append({"role": "user", "content": user_text})

    while True:
        # API 调用前压缩（两层：旧工具结果 + 上下文过大时自动摘要）
        pre_api_compress(client, MODEL, state.messages, COMPACT_STATE)

        # API 调用
        response = client.chat.completions.create(
            model=MODEL,
            messages=normalize_messages(state.messages),
            tools=_tools,
            temperature=0.7,
        )

        msg = {
            "role": "assistant",
            "content": response.choices[0].message.content,
        }

        # 对返回的消息先判断是否有工具调用
        if response.choices[0].message.tool_calls:
            msg["tool_calls"] = [
                {
                    "id": c.id,
                    "type": "function",
                    "function": c.function,
                }
                for c in response.choices[0].message.tool_calls
            ]
        state.messages.append(msg)

        if not response.choices[0].message.tool_calls:
            state.turn_count += 1
            return response.choices[0].message.content

        used_todo = False   # 是否调用 Todo 工具
        manual_compact = False # 是否调用 Compact 工具
        compact_focus = None

        # 工具执行
        for tc in response.choices[0].message.tool_calls:
            raw = tc.function.arguments
            args = raw if isinstance(raw, dict) else (json.loads(raw) if raw else {})
            # 获取执行函数
            fn = handlers.get(tc.function.name)
            # 获取执行结果
            output = fn(**args) if fn else f"Unknown tool: {tc.function.name}"

            # 工具执行结果过长时持久化并替换为占位符
            output = persist_large_output(tc.id, output)

            # 为压缩后的摘要保存文件访问记录
            if tc.function.name == "read_file" and "path" in args:
                track_recent_file(COMPACT_STATE, args["path"])

            print(f"> {tc.function.name}:")
            print(output[:200])
            print()

            state.messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": output,
            })

            if tc.function.name == "todo":
                used_todo = True

            if tc.function.name == "compact":
                manual_compact = True
                compact_focus = args.get("focus")

        if manual_compact:
            print("[compression] manual compact triggered")
            state.messages[:] = compact_history(
                client, MODEL, state.messages, COMPACT_STATE, focus=compact_focus,
            )

        # 未更新计划时，记录并可能注入提醒
        if not used_todo:
            TODO.note_round_without_update()
            reminder = TODO.reminder()
            if reminder:
                state.messages.append({
                    "role": "user",
                    "content": reminder,
                })

def agent_loop(state: LoopState) -> None:
    log_path = save_log(state.messages, MODEL, state.turn_count, tools=_tools)

    try:
        while True:
            try:
                query = input("\033[36m>> \033[0m") # 获取用户输入
            except (EOFError, KeyboardInterrupt):
                break

            if query.strip().lower() in ("q", "exit", "quit"): # 用户退出
                print("\nBye.")
                break

            if not query.strip():
                continue

            response = turn(state, query)
            if response:
                print(response)
                print()

            save_log(state.messages, MODEL, state.turn_count, log_path, tools=_tools) # 会话日志保存
    finally:
        pass


if __name__ == "__main__":
    state = LoopState(
        messages=[{"role": "system", "content": SYSTEM}],
    )
    agent_loop(state)
