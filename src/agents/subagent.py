import json

from openai import OpenAI
from tools.registry import _tools as PARENT_TOOLS
from tools.sandbox import WORKDIR
from utils.model_config import get_model_config
from utils.subagent_prompt import SUBAGENT_SYSTEM

MODEL_CONFIG = get_model_config(WORKDIR)
client = OpenAI(
    base_url=MODEL_CONFIG.base_url,
    api_key=MODEL_CONFIG.api_key,
)
MODEL = MODEL_CONFIG.model

# Subagent 只获取父 Agent 工具的一部分，避免权限过大。
_EXCLUDED = {"sub_agent", "task_create", "task_update", "task_list", "task_get"}
SUBAGENT_TOOLS = [
    t for t in PARENT_TOOLS if t["function"]["name"] not in _EXCLUDED
]

def run_subagent(prompt: str, description: str = "") -> str:
    # 生成一个具有全新上下文的子代理，并返回其最终文本响应。
    from context.messages import normalize_messages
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
