
import json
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

from openai import OpenAI

from tools.registry import _tools, handlers, build_tool_pool, handle_mcp_or_native, get_mcp_router
from tools.sandbox import WORKDIR
from tasks.manager import TASK_MANAGER
from tasks.scheduler import SCHEDULER
# from utils.logging import save_log
from context import SystemPromptBuilder, normalize_messages
from permission import PermissionManager, MODES
from hook import HookManager
from compression.context import (
    CompactState,
    persist_large_output,
    pre_api_compress,
    compact_history,
    track_recent_file,
)
from memory import MemoryManager
from utils.error_recovery import RecoveryState, call_with_recovery, APIRetryError
from utils.model_config import get_model_config




# 创建代理
MODEL_CONFIG = get_model_config(WORKDIR)
client = OpenAI(
    base_url=MODEL_CONFIG.base_url,
    api_key=MODEL_CONFIG.api_key,
)
MODEL = MODEL_CONFIG.model

# 上下文压缩状态（全局单例）
COMPACT_STATE = CompactState()

# 权限管理器（全局单例，模式可在运行时通过 /mode 切换）
PERMS = PermissionManager(mode="default")

# Hook 管理器（全局单例，从 .hooks.json 加载配置）
HOOKS = HookManager()

# Memory 管理器（全局单例）
MEMORY = MemoryManager()

# 系统提示词构建器（全局单例）
PROMPT_BUILDER = SystemPromptBuilder(
    workdir=WORKDIR,
    tools=_tools,
    memory_manager=MEMORY,
)

# 错误恢复状态（全局单例）
RECOVERY_STATE = RecoveryState()


@dataclass
class LoopState:

    messages: list = field(default_factory=list) # 完整的消息历史记录
    turn_count: int = 0 # 本次会话中模型已完成的轮次


def turn(state: LoopState, user_text: str) -> str | None:

    state.messages.append({"role": "user", "content": user_text})

    # compact 函数（传给恢复器）
    def do_compact():
        return compact_history(client, MODEL, state.messages, COMPACT_STATE)

    while True:
        # API 调用前压缩（两层：旧工具结果 + 上下文过大时自动摘要）
        pre_api_compress(client, MODEL, state.messages, COMPACT_STATE)

        # 带错误恢复的 API 调用
        try:
            response, action = call_with_recovery(
                client=client,
                model=MODEL,
                state_messages=state.messages,
                tools=build_tool_pool(),
                compact_fn=do_compact,
                recovery_state=RECOVERY_STATE,
                temperature=0.7,
            )
        except APIRetryError as e:
            print(f"[Error] {e}")
            return None

        # 策略 1: 输出截断 → 追加续写消息后重新调用
        if action == "continue":
            state.messages.append({
                "role": "assistant",
                "content": response.choices[0].message.content,
            })
            from utils.error_recovery import CONTINUATION_MESSAGE
            state.messages.append({"role": "user", "content": CONTINUATION_MESSAGE})
            continue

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

        used_task = False    # 是否调用 Task 工具
        manual_compact = False # 是否调用 Compact 工具
        compact_focus = None

        # 工具执行（hook → 权限管道：deny → mode → allow → ask）
        for tc in response.choices[0].message.tool_calls:
            raw = tc.function.arguments
            args = raw if isinstance(raw, dict) else (json.loads(raw) if raw else {})
            tool_name = tc.function.name

            # ---- PreToolUse hook（权限检查之前） ----
            pre = HOOKS.run("PreToolUse", tool_name, tool_input=args)
            # hook 可以替换工具输入
            if pre.updated_input:
                args = pre.updated_input
            # hook 阻止：跳过权限检查和工具执行
            if pre.blocked:
                output = f"Blocked by hook: {pre.block_reason}"
                print(f"  [HOOK BLOCKED] {tool_name}: {pre.block_reason}")
                output = persist_large_output(tc.id, output)
                state.messages.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": output,
                })
                continue
            # 收集 PreToolUse 注入的消息（延迟到工具执行后一起追加）
            hook_msgs = list(pre.messages) + list(pre.additional_context)

            # ---- 权限检查 ----
            decision = PERMS.check(tool_name, args)

            if decision["behavior"] == "deny":
                output = f"Permission denied: {decision['reason']}"
                print(f"  [DENIED] {tool_name}: {decision['reason']}")

            elif decision["behavior"] == "ask":
                if PERMS.ask_user(tool_name, args):
                    output = handle_mcp_or_native(tool_name, args)
                    print(f"> {tool_name}: {str(output)[:200]}")
                    print()
                else:
                    output = f"Permission denied by user for {tool_name}"
                    print(f"  [USER DENIED] {tool_name}")

            else:  # allow
                output = handle_mcp_or_native(tool_name, args)
                print(f"> {tool_name}: {str(output)[:200]}")
                print()

            # 工具执行结果过长时持久化并替换为占位符
            output = persist_large_output(tc.id, output)

            # ---- PostToolUse hook（工具执行之后） ----
            post = HOOKS.run(
                "PostToolUse", tool_name,
                tool_input=args, tool_output=str(output),
            )
            # 追加 PreToolUse + PostToolUse 注入的消息
            for msg in hook_msgs + post.messages + post.additional_context:
                state.messages.append({
                    "role": "user",
                    "content": f"[Hook note] {msg}",
                })

            # 为压缩后的摘要保存文件访问记录
            if tool_name == "read_file" and "path" in args:
                track_recent_file(COMPACT_STATE, args["path"])

            state.messages.append({
                "role": "tool",
                "tool_call_id": tc.id,
                "content": output,
            })

            if tool_name in ("task_create", "task_update", "task_list", "task_get",
                              "background_run", "background_output", "background_stop", "background_list",
                              "cron_create", "cron_delete", "cron_list",
                              "spawn_teammate", "list_teammates", "send_message", "read_inbox", "broadcast",
                              "shutdown_request", "plan_approval", "request_status", "list_requests"):
                used_task = True
                TASK_MANAGER.note_task_used()

            if tool_name == "compact":
                manual_compact = True
                compact_focus = args.get("focus")

        if manual_compact:
            print("[compression] manual compact triggered")
            state.messages[:] = compact_history(
                client, MODEL, state.messages, COMPACT_STATE, focus=compact_focus,
            )

        # 每隔几轮提醒检查任务状态
        if not used_task:
            TASK_MANAGER.note_turn_without_use()
        reminder = TASK_MANAGER.reminder()
        if reminder:
            state.messages.append({"role": "user", "content": reminder})

def agent_loop(state: LoopState) -> None:
    # log_path = save_log(state.messages, MODEL, state.turn_count, tools=build_tool_pool())

    try:
        while True:
            # ---- Drain 定时任务通知 ----
            notifications = SCHEDULER.drain_notifications()
            for note in notifications:
                print(f"[Cron 通知] {note[:120]}")
                state.messages.append({"role": "user", "content": note})

            # ---- Drain Agent Teams 收件箱 ----
            from tools.registry import _init_teams
            bus, _, _ = _init_teams()
            inbox_msgs = bus.read_inbox("lead")
            if inbox_msgs:
                inbox_text = json.dumps(inbox_msgs, ensure_ascii=False, indent=2)
                print(f"[团队收件箱] 收到 {len(inbox_msgs)} 条消息")
                state.messages.append({
                    "role": "user",
                    "content": f"<inbox>{inbox_text}</inbox>",
                })

            try:
                query = input("\033[36m>> \033[0m") # 获取用户输入
            except (EOFError, KeyboardInterrupt):
                break

            if query.strip().lower() in ("q", "exit", "quit"): # 用户退出
                print("\nBye.")
                break

            if not query.strip():
                continue

            # /mode 命令：切换权限模式
            if query.startswith("/mode"):
                parts = query.split()
                if len(parts) == 2 and parts[1] in MODES:
                    PERMS.mode = parts[1]
                    print(f"[Switched to {parts[1]} mode]")
                else:
                    print(f"Usage: /mode <{'|'.join(MODES)}>")
                continue

            # /rules 命令：显示当前规则
            if query.strip() == "/rules":
                for i, rule in enumerate(PERMS.rules):
                    print(f"  {i}: {rule}")
                continue

            # /mcp 命令：显示 MCP 服务器状态
            if query.strip() == "/mcp":
                router = get_mcp_router()
                servers = router.list_servers()
                if servers:
                    for s in servers:
                        status = "已连接" if s["connected"] else "已断开"
                        print(f"  {s['name']} [{status}]: {s['tool_count']} 个工具")
                else:
                    print("  （没有已连接的 MCP 服务器）")
                continue

            # /tools 命令：显示完整工具池
            if query.strip() == "/tools":
                for tool in build_tool_pool():
                    name = tool["function"]["name"]
                    prefix = "[MCP] " if name.startswith("mcp__") else "       "
                    desc = tool["function"].get("description", "")[:60]
                    print(f"  {prefix}{name}: {desc}")
                continue

            response = turn(state, query)
            if response:
                print(response)
                print()

            # save_log(state.messages, MODEL, state.turn_count, log_path, tools=build_tool_pool()) # 会话日志保存
    finally:
        pass


def main() -> None:
    # 启动时选择权限模式
    print(f"Permission modes: {', '.join(MODES)}")
    mode_input = input("Mode [default]: ").strip().lower() or "default"
    if mode_input in MODES:
        PERMS.mode = mode_input
    print(f"[Permission mode: {PERMS.mode}]")

    state = LoopState(
        messages=[{"role": "system", "content": PROMPT_BUILDER.build()}],
    )

    # 记忆已由 PROMPT_BUILDER.build() 自动注入
    entries = MEMORY.load_all()
    if entries:
        print(f"[Memory] loaded {len(entries)} entries")

    # ---- SessionStart hook ----
    start_result = HOOKS.run("SessionStart")
    for msg in start_result.messages:
        print(f"  [Hook] {msg}")
    for ctx in start_result.additional_context:
        state.messages.append({
            "role": "system",
            "content": f"[Hook context] {ctx}",
        })

    # ---- 启动定时任务调度器 ----
    SCHEDULER.start()
    missed = SCHEDULER.detect_missed_tasks()
    if missed:
        print(f"[Cron] 发现 {len(missed)} 个错过的定时任务：")
        for m in missed:
            print(f"  - {m['id']} ({m['cron']}): {m['prompt'][:60]}")

    # ---- 初始化 MCP ----
    from mcp import MCPClient, PluginLoader
    _plugin_loader = PluginLoader()
    _mcp_router = get_mcp_router()
    found_plugins = _plugin_loader.scan()
    if found_plugins:
        print(f"[Plugin] 已加载: {', '.join(found_plugins)}")
        for server_name, config in _plugin_loader.get_mcp_servers().items():
            mc = MCPClient(
                server_name,
                config.get("command", ""),
                config.get("args", []),
                config.get("env"),
            )
            if mc.connect():
                tools = mc.list_tools()
                _mcp_router.register_client(mc)
                print(f"[MCP] 已连接 {server_name} ({len(tools)} 个工具)")
            else:
                print(f"[MCP] 连接失败: {server_name}")
    mcp_count = len(_mcp_router.get_all_tools())
    print(f"[工具池: {len(build_tool_pool())} 个工具 ({mcp_count} 来自 MCP)]")

    try:
        agent_loop(state)
    finally:
        SCHEDULER.stop()
        _mcp_router.disconnect_all()


if __name__ == "__main__":
    main()
