# 从 loop 开始

和大模型交互的过程是一个 **loop** 的过程，循环的最小单位是 **turn** （一轮）

```json
// 用户输入
"messages": [
{"role": "system","content": "You are a helpful coding assistant."},
{"role": "user","content": "hello"}]

// 模型返回
"messages": [
{"role": "system","content": "You are a helpful coding assistant at E:\\Study\\=my repo\\mini-claude-code. Answer clearly and concisely."},
{"role": "user","content": "hello"},
{"role": "assistant","content": "\n\nHello! How can I help you today?"}]
```

# 工具调用

一个简单的工具注册如下，工具拥有其 **元信息**，包括名称、描述、参数等信息

```python
# 工具元信息
_tools = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Run a shell command in the workspace.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },...
]

# 具体执行逻辑
def _bash(command: str, timeout: int = 120) -> str:
    check_command(command)
    try:
        r = subprocess.run(
            command, shell=True, cwd=WORKDIR,
            capture_output=True, text=True, timeout=timeout,
        )
        out = (r.stdout + r.stderr).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"
...

# 工具映射表
handlers: dict[str, callable] = {
    "bash": _bash,
}
```

> 工具映射表的作用在于，如果要添加新的工具，只要将工具注册进映射表即可

这些元信息会被发送给模型，模型决定调用哪些工具

```json
// 发送给模型的 json
{"messages": [...],
  "tools": [
    {
      "type": "function",
      "function": {
        "name": "bash",
        "description": "Run a shell command in the workspace.",
        "parameters": {
          "type": "object",
          "properties": {
            "command": {
              "type": "string" 
            }
          },
          "required": [
            "command"
          ]
        }
      }
    },...]
}
```

需要工具调用时的模型返回 json：

```json
{
  "role": "assistant",
  "content": null,
  "tool_calls": [
    {
      "id": "chatcmpl-tool-95552f2bb1c3072f",
      "type": "function",
      "function": {
        "arguments": "{\"command\": \"dir\"}",
        "name": "bash"
      }
    }
  ]
},
```

> id 是什么？怎么来的？
>
> 通常由推理框架（API 层）生成

具体的工具调用：

```python
# 工具执行
for tc in response.choices[0].message.tool_calls:
    raw = tc.function.arguments
    args = raw if isinstance(raw, dict) else (json.loads(raw) if raw else {})
    # 获取执行函数
    fn = handlers.get(tc.function.name)
    # 获取执行结果
    output = fn(**args) if fn else f"Unknown tool: {tc.function.name}"

    # 工具结果截断
    if len(output) > 50000:
        output = output[:50000] + "\n... (truncated)"

    print(f"> {tc.function.name}:")
    print(output[:200])
    print()

    state.messages.append({
        "role": "tool",
        "tool_call_id": tc.id,
        "content": output,
    })
```

假设我们有 `bash`，`read_file`，`write_file` 和 `edit_file` 这几个工具，不同工具如何保证不会冲突以及安全性问题？

  