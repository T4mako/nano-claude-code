import json
import os

from openai import OpenAI
from tools.registry import _tools as PARENT_TOOLS

client = OpenAI(
    base_url=os.getenv("BASE_URL"),
    api_key=os.getenv("API_KEY"),
)
MODEL = os.getenv("MODEL_ID", "")

# Subagent 只获取父 Agent 工具的一部分，避免权限过大。
_EXCLUDED = {"task", "todo"}
SUBAGENT_TOOLS = [
    t for t in PARENT_TOOLS if t["function"]["name"] not in _EXCLUDED
]

# Subagent 系统提示词
SUBAGENT_SYSTEM = (
    f"You are a coding subagent at {os.getcwd()} (Windows). "
    "Complete the given task, then summarize your findings. "
)


def run_subagent(prompt: str, description: str = "") -> str:
    # 生成一个具有全新上下文的子代理，并返回其最终文本响应。
    from tools.message import normalize_messages
    from tools.registry import handlers

    messages: list[dict] = [
        {"role": "system", "content": SUBAGENT_SYSTEM},
        {"role": "user", "content": prompt},
    ]

    for _ in range(30):  # 最大轮数限制
        response = client.chat.completions.create(
            model=MODEL,
            messages=normalize_messages(messages),
            tools=SUBAGENT_TOOLS,
            temperature=0.7,
        )

        choice = response.choices[0].message

        # No tool calls → this is the final summary text
        if not choice.tool_calls:
            return choice.content or "(no response)"

        # Track assistant message with tool calls
        msg: dict = {"role": "assistant", "content": choice.content}
        msg["tool_calls"] = [
            {"id": c.id, "type": "function", "function": c.function}
            for c in choice.tool_calls
        ]
        messages.append(msg)

        # Execute each tool and append results
        for tc in choice.tool_calls:
            raw = tc.function.arguments
            args = raw if isinstance(raw, dict) else (json.loads(raw) if raw else {})
            fn = handlers.get(tc.function.name)
            output = fn(**args) if fn else f"Unknown tool: {tc.function.name}"
            if len(output) > 50000:
                output = output[:50000] + "\n... (truncated)"
            messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": output,
            })

    return "(subagent reached turn limit)"
