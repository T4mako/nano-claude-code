import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from tools.sandbox import WORKDIR, safe_path
from tasks.manager import TASK_MANAGER
from tasks.background import BACKGROUND_MANAGER
from tasks.scheduler import SCHEDULER

# 任务认领事件日志路径
CLAIM_EVENTS_PATH = WORKDIR / ".tasks" / "claim_events.jsonl"
_claim_lock = threading.Lock()


def _resolve_shell() -> str:
    """Pick a shell executable that exists on the current platform."""
    if os.name == "nt":
        # Windows: prefer COMSPEC (usually cmd.exe)
        return os.environ.get("COMSPEC") or shutil.which("cmd.exe") or "cmd.exe"

    # POSIX: prefer bash, then sh
    return shutil.which("bash") or shutil.which("sh") or "/bin/sh"


_SHELL = _resolve_shell()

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
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read file contents, optionally limited to N lines.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Write content to a file, creating parent directories as needed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace the first occurrence of exact text in a file.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                },
                "required": ["path", "old_text", "new_text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "sub_agent",
            "description": "Spawn a subagent with fresh context. It shares the filesystem but not conversation history.",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string", "description": "Full instructions for the subagent"},
                    "description": {"type": "string", "description": "Short label for the subtask"},
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "load_skill",
            "description": "Load the full body of a named skill into the current context.",
            "parameters": {
                "type": "object",
                "properties": {"name": {"type": "string"}},
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_create",
            "description": "Create a new persistent task. Tasks survive across sessions.",
            "parameters": {
                "type": "object",
                "properties": {
                    "subject": {"type": "string", "description": "Brief task title."},
                    "description": {"type": "string", "description": "Detailed task description."},
                    "activeForm": {"type": "string", "description": "Optional present-continuous label for in_progress tasks."},
                },
                "required": ["subject"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_update",
            "description": "Update a task's status, owner, or dependencies.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer", "description": "The task ID to update."},
                    "status": {
                        "type": "string",
                        "enum": ["pending", "in_progress", "completed", "deleted"],
                        "description": "New status for the task.",
                    },
                    "owner": {"type": "string", "description": "Set when a teammate claims the task."},
                    "subject": {"type": "string", "description": "New subject (rename)."},
                    "description": {"type": "string", "description": "New description."},
                    "addBlockedBy": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "Task IDs that must complete before this one.",
                    },
                    "addBlocks": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "Task IDs that this task blocks (bidirectional).",
                    },
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_list",
            "description": "List all tasks with status and dependency summary.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "task_get",
            "description": "Get full details of a task by ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer", "description": "The task ID."},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "background_run",
            "description": "Run a shell command in the background. Returns immediately with a task ID. Use background_output to read results later.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "Shell command to run in background."},
                    "description": {"type": "string", "description": "Short label for the background task."},
                    "timeout": {"type": "integer", "description": "Timeout in seconds. 0 means no limit."},
                },
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "background_output",
            "description": "Get output from a background task. Use block=true to wait for completion.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer", "description": "The background task ID."},
                    "block": {"type": "boolean", "description": "Whether to block until the task completes."},
                    "timeout": {"type": "integer", "description": "Max seconds to wait when blocking."},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "background_stop",
            "description": "Stop a running background task by its ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer", "description": "The background task ID to stop."},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "background_list",
            "description": "List all background tasks with their status.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cron_create",
            "description": "Schedule a recurring or one-shot task with a cron expression. The prompt is injected into the conversation when the schedule matches.",
            "parameters": {
                "type": "object",
                "properties": {
                    "cron": {"type": "string", "description": "5-field cron expression: 'min hour dom month dow'"},
                    "prompt": {"type": "string", "description": "The prompt to inject when the task fires."},
                    "recurring": {"type": "boolean", "description": "true=repeat until 7-day expiry, false=fire once then delete. Default true."},
                    "durable": {"type": "boolean", "description": "true=persist to .claude/scheduled_tasks.json, false=session-only. Default false."},
                },
                "required": ["cron", "prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cron_delete",
            "description": "Delete a scheduled task by ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "string", "description": "The scheduled task ID to delete."},
                },
                "required": ["task_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cron_list",
            "description": "List all scheduled (cron) tasks with their status.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "spawn_teammate",
            "description": "Spawn a persistent named teammate that runs in its own thread with its own agent loop. Unlike sub_agent, a teammate stays alive and can receive messages via inbox.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Unique name for the teammate."},
                    "role": {"type": "string", "description": "Role description (e.g. 'coder', 'reviewer')."},
                    "prompt": {"type": "string", "description": "Initial task instruction for the teammate."},
                },
                "required": ["name", "role", "prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_teammates",
            "description": "List all teammates with their name, role, and status.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "send_message",
            "description": "Send a message to a teammate's inbox. The teammate will read it on its next work cycle.",
            "parameters": {
                "type": "object",
                "properties": {
                    "to": {"type": "string", "description": "Recipient teammate name."},
                    "content": {"type": "string", "description": "Message content."},
                    "msg_type": {
                        "type": "string",
                        "enum": ["message", "broadcast", "shutdown_request", "shutdown_response", "task_assignment", "task_result", "status_update"],
                        "description": "Message type. Default: 'message'.",
                    },
                },
                "required": ["to", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_inbox",
            "description": "Read and drain your own inbox. Returns all pending messages and clears the inbox.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "broadcast",
            "description": "Send a message to all teammates (excluding yourself).",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string", "description": "Message content to broadcast."},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shutdown_request",
            "description": "Request a teammate to shut down gracefully. Creates a protocol request with request_id for tracking. The teammate will decide whether to approve.",
            "parameters": {
                "type": "object",
                "properties": {
                    "teammate": {"type": "string", "description": "Teammate name to request shutdown."},
                },
                "required": ["teammate"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "plan_approval",
            "description": "Approve or reject a teammate's submitted plan. Provide request_id, approve boolean, and optional feedback.",
            "parameters": {
                "type": "object",
                "properties": {
                    "request_id": {"type": "string", "description": "The plan approval request ID."},
                    "approve": {"type": "boolean", "description": "true to approve, false to reject."},
                    "feedback": {"type": "string", "description": "Optional feedback for the teammate."},
                },
                "required": ["request_id", "approve"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_status",
            "description": "Check the status of a protocol request (shutdown or plan approval) by request_id.",
            "parameters": {
                "type": "object",
                "properties": {
                    "request_id": {"type": "string", "description": "The request ID to check."},
                },
                "required": ["request_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_requests",
            "description": "List all protocol requests (shutdown and plan approval) with their status.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compact",
            "description": (
                "Summarize the conversation so far to free up context space. "
                "The full history is saved to disk before summarizing. "
                "Call this when the conversation feels too long or repetitive."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "focus": {
                        "type": "string",
                        "description": "Optional key topic to preserve in the summary.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "save_memory",
            "description": (
                "Save a persistent memory to disk. Memories survive across sessions. "
                "Use types: user (role/preferences), feedback (corrections/approvals), "
                "project (goals/initiatives), reference (external resources). "
                "If a memory with the same name exists, it is overwritten."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Short identifier for the memory (used as filename).",
                    },
                    "body": {
                        "type": "string",
                        "description": "The memory content.",
                    },
                    "type": {
                        "type": "string",
                        "enum": ["user", "feedback", "project", "reference"],
                        "description": "Memory category.",
                    },
                    "description": {
                        "type": "string",
                        "description": "One-line summary for the index.",
                    },
                },
                "required": ["name", "body"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_memory",
            "description": "Search all persisted memories by keyword. Returns matching entries.",
            "parameters": {
                "type": "object",
                "properties": {
                    "keyword": {
                        "type": "string",
                        "description": "Keyword to search across name, description, and body.",
                    },
                },
                "required": ["keyword"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_memories",
            "description": "List all persisted memories (name, type, description).",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_memory",
            "description": "Delete a persisted memory by name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Name of the memory to delete."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "idle",
            "description": "Signal that you have no more work. Enters idle polling phase where you auto-claim new tasks from the task board.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "claim_task",
            "description": "Claim a task from the task board by ID. Only pending tasks without an owner can be claimed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "task_id": {"type": "integer", "description": "The task ID to claim."},
                },
                "required": ["task_id"],
            },
        },
    },
    # ---- Worktree 隔离执行工具 ----
    {
        "type": "function",
        "function": {
            "name": "worktree_create",
            "description": "Create a git worktree for isolated task execution. Optionally bind to a task ID.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Worktree name (1-40 chars: letters, digits, ., _, -)."},
                    "task_id": {"type": "integer", "description": "Optional task ID to bind."},
                    "base_ref": {"type": "string", "description": "Base git ref (default: HEAD)."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "worktree_list",
            "description": "List all worktrees tracked in .worktrees/index.json.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "worktree_enter",
            "description": "Enter or reopen a worktree lane before working in it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Worktree name."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "worktree_status",
            "description": "Show git status for one worktree.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Worktree name."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "worktree_run",
            "description": "Run a shell command in a named worktree directory.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Worktree name."},
                    "command": {"type": "string", "description": "Shell command to run."},
                },
                "required": ["name", "command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "worktree_closeout",
            "description": "Close out a worktree lane: keep it for follow-up or remove it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Worktree name."},
                    "action": {"type": "string", "enum": ["keep", "remove"], "description": "Keep or remove the worktree."},
                    "reason": {"type": "string", "description": "Reason for closeout."},
                    "force": {"type": "boolean", "description": "Force remove even with uncommitted changes."},
                    "complete_task": {"type": "boolean", "description": "Mark bound task as completed."},
                },
                "required": ["name", "action"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "worktree_keep",
            "description": "Mark a worktree as kept without removing it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Worktree name."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "worktree_remove",
            "description": "Remove a worktree and optionally mark its bound task completed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Worktree name."},
                    "force": {"type": "boolean", "description": "Force remove."},
                    "complete_task": {"type": "boolean", "description": "Mark bound task as completed."},
                    "reason": {"type": "string", "description": "Reason for removal."},
                },
                "required": ["name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "worktree_events",
            "description": "List recent worktree lifecycle events.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {"type": "integer", "description": "Max events to return (default 20)."},
                },
            },
        },
    },
    # ---- MCP 工具管理 ----
    {
        "type": "function",
        "function": {
            "name": "mcp_list_servers",
            "description": "List all connected MCP servers and their available tools.",
            "parameters": {
                "type": "object",
                "properties": {},
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mcp_connect",
            "description": "Connect to an MCP server at runtime. The server process is started via stdio.",
            "parameters": {
                "type": "object",
                "properties": {
                    "server_name": {"type": "string", "description": "Unique name for the server."},
                    "command": {"type": "string", "description": "Command to start the server (e.g. 'npx', 'python')."},
                    "args": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Command arguments.",
                    },
                },
                "required": ["server_name", "command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "mcp_disconnect",
            "description": "Disconnect from an MCP server by name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "server_name": {"type": "string", "description": "The server name to disconnect."},
                },
                "required": ["server_name"],
            },
        },
    },
]

# 具体执行逻辑
def _bash(command: str, timeout: int = 120) -> str:
    # 危险命令检查已移至 permission/validator.py（由 loop.py 在执行前调用）
    try:
        r = subprocess.run(
            command, shell=True, executable=_SHELL, cwd=WORKDIR,
            capture_output=True, text=True, timeout=timeout,
        )
        out = (r.stdout + r.stderr).strip()
        return out[:50000] if out else "(no output)"
    except subprocess.TimeoutExpired:
        return "Error: Timeout (120s)"
    except FileNotFoundError as e:
        return f"Error: Shell not found ({_SHELL}): {e}"
    except Exception as e:
        return f"Error: {e}"


def _read_file(path: str, limit: int | None = None) -> str:
    try:
        text = safe_path(path).read_text(encoding="utf-8")
        lines = text.splitlines()
        if limit and limit < len(lines):
            lines = lines[:limit] + [f"... ({len(lines) - limit} more lines)"]
        return "\n".join(lines)[:50000]
    except Exception as e:
        return f"Error: {e}"


def _write_file(path: str, content: str) -> str:
    try:
        fp = safe_path(path)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} bytes to {path}"
    except Exception as e:
        return f"Error: {e}"


def _edit_file(path: str, old_text: str, new_text: str) -> str:
    try:
        fp = safe_path(path)
        content = fp.read_text(encoding="utf-8")
        if old_text not in content:
            return f"Error: Text not found in {path}"
        fp.write_text(content.replace(old_text, new_text, 1))
        return f"Edited {path}"
    except Exception as e:
        return f"Error: {e}"


def _sub_agent(prompt: str, description: str = "") -> str:
    """Delegate to a subagent with fresh context isolation."""
    from agents.subagent import run_subagent

    return run_subagent(prompt, description)


def _load_skill(name: str) -> str:
    from tools.skills import SKILL_REGISTRY
    return SKILL_REGISTRY.load_full_text(name)


def _compact(focus: str = "") -> str:
    # 占位符——实际的压缩操作将在本循环返回后由循环处理
    return "Compacting conversation..."


# Task 工具（持久化任务图）
# 后台任务工具
def _background_run(command: str, description: str = "", timeout: int = 0) -> str:
    return BACKGROUND_MANAGER.start(command, description, timeout)


def _background_output(task_id: int, block: bool = False, timeout: int = 30) -> str:
    return BACKGROUND_MANAGER.output(task_id, block, timeout)


def _background_stop(task_id: int) -> str:
    return BACKGROUND_MANAGER.stop(task_id)


def _background_list() -> str:
    return BACKGROUND_MANAGER.list_all()


# Cron 定时任务工具
def _cron_create(cron: str, prompt: str, recurring: bool = True, durable: bool = False) -> str:
    return SCHEDULER.create(cron, prompt, recurring, durable)


def _cron_delete(task_id: str) -> str:
    return SCHEDULER.delete(task_id)


def _cron_list() -> str:
    return SCHEDULER.list_tasks()


# Agent Teams 工具（使用全局单例，延迟初始化）
_BUS = None
_TEAM = None
_REQUEST_STORE = None

def _init_teams():
    """延迟初始化 MessageBus、RequestStore 和 TeammateManager。"""
    global _BUS, _TEAM, _REQUEST_STORE
    if _BUS is None:
        from agents.message_bus import MessageBus
        inbox_dir = WORKDIR / ".team" / "inbox"
        _BUS = MessageBus(inbox_dir)
    if _REQUEST_STORE is None:
        from agents.protocols import RequestStore
        _REQUEST_STORE = RequestStore(WORKDIR / ".team" / "requests")
    if _TEAM is None:
        from agents.teammate_manager import TeammateManager
        _TEAM = TeammateManager(WORKDIR / ".team", _BUS, workdir=WORKDIR, request_store=_REQUEST_STORE)
    return _BUS, _TEAM, _REQUEST_STORE


def _spawn_teammate(name: str, role: str, prompt: str) -> str:
    _, team, _ = _init_teams()
    return team.spawn(name, role, prompt)


def _list_teammates() -> str:
    _, team, _ = _init_teams()
    return team.list_all()


def _send_message(to: str, content: str, msg_type: str = "message") -> str:
    bus, _, _ = _init_teams()
    return bus.send("lead", to, content, msg_type)


def _read_inbox() -> str:
    bus, _, _ = _init_teams()
    msgs = bus.read_inbox("lead")
    return json.dumps(msgs, ensure_ascii=False, indent=2)


def _broadcast(content: str) -> str:
    bus, team, _ = _init_teams()
    return bus.broadcast("lead", content, team.member_names())


# 协议工具
def _shutdown_request(teammate: str) -> str:
    from agents.protocols import create_shutdown_request
    bus, _, req_store = _init_teams()
    return create_shutdown_request(req_store, bus, teammate)


def _plan_approval(request_id: str, approve: bool, feedback: str = "") -> str:
    from agents.protocols import handle_plan_review
    bus, _, req_store = _init_teams()
    return handle_plan_review(req_store, bus, request_id, approve, feedback)


def _request_status(request_id: str) -> str:
    from agents.protocols import check_request_status
    _, _, req_store = _init_teams()
    return check_request_status(req_store, request_id)


def _list_requests() -> str:
    from agents.protocols import list_requests
    _, _, req_store = _init_teams()
    return list_requests(req_store)


def _task_create(subject: str, description: str = "", activeForm: str = "") -> str:
    return TASK_MANAGER.create(subject, description)


def _task_update(task_id: int, status: str = None, owner: str = None,
                 subject: str = None, description: str = None,
                 addBlockedBy: list = None, addBlocks: list = None) -> str:
    return TASK_MANAGER.update(task_id, status, owner, subject, description, addBlockedBy, addBlocks)


def _task_list() -> str:
    return TASK_MANAGER.list_all()


def _task_get(task_id: int) -> str:
    return TASK_MANAGER.get(task_id)


# 任务认领相关函数（供 teammate 和 lead 使用）

def _append_claim_event(payload: dict):
    """追加认领事件到 claim_events.jsonl。"""
    CLAIM_EVENTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CLAIM_EVENTS_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(payload, ensure_ascii=False) + "\n")


def is_claimable_task(task: dict, role: str | None = None) -> bool:
    """判断任务是否可认领：status=pending、无 owner、无 blocker、角色匹配。"""
    required_role = task.get("claim_role") or task.get("required_role") or ""
    if required_role and (not role or role != required_role):
        return False
    return (
        task.get("status") == "pending"
        and not task.get("owner")
        and not task.get("blockedBy")
    )


def scan_unclaimed_tasks(tasks_dir: Path | None = None, role: str | None = None) -> list[dict]:
    """扫描 .tasks/ 目录，找出所有可认领的任务。"""
    tasks_dir = tasks_dir or (WORKDIR / ".tasks")
    tasks_dir.mkdir(parents=True, exist_ok=True)
    unclaimed = []
    for f in sorted(tasks_dir.glob("task_*.json")):
        try:
            task = json.loads(f.read_text(encoding="utf-8"))
            if is_claimable_task(task, role):
                unclaimed.append(task)
        except (json.JSONDecodeError, OSError):
            continue
    return unclaimed


def claim_task(task_id: int, owner: str, role: str | None = None,
               source: str = "manual") -> str:
    """
    线程安全地认领任务。
    更新任务文件的 owner 和 status，记录认领事件。
    """
    tasks_dir = WORKDIR / ".tasks"
    with _claim_lock:
        path = tasks_dir / f"task_{task_id}.json"
        if not path.exists():
            return f"Error: Task {task_id} not found"
        try:
            task = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            return f"Error: {e}"

        if not is_claimable_task(task, role):
            return f"Error: Task {task_id} is not claimable for role={role or '(any)'}"

        task["owner"] = owner
        task["status"] = "in_progress"
        task["claimed_at"] = time.time()
        task["claim_source"] = source
        path.write_text(json.dumps(task, indent=2, ensure_ascii=False), encoding="utf-8")

    _append_claim_event({
        "event": "task.claimed",
        "task_id": task_id,
        "owner": owner,
        "role": role,
        "source": source,
        "ts": time.time(),
    })
    return f"Claimed task #{task_id} for {owner} via {source}"


def _idle() -> str:
    """占位符——实际的空闲轮询逻辑由 TeammateManager 处理。"""
    return "Entering idle phase. Will poll for new tasks."


def _claim_task_handler(task_id: int) -> str:
    """Lead 或 teammate 认领任务。"""
    return claim_task(task_id, owner="lead", source="manual")


# Worktree 工具处理器

def _worktree_create(name: str, task_id: int | None = None, base_ref: str = "HEAD") -> str:
    _, wt = _init_worktrees()
    return wt.create(name, task_id, base_ref)


def _worktree_list() -> str:
    _, wt = _init_worktrees()
    return wt.list_all()


def _worktree_enter(name: str) -> str:
    _, wt = _init_worktrees()
    return wt.enter(name)


def _worktree_status(name: str) -> str:
    _, wt = _init_worktrees()
    return wt.status(name)


def _worktree_run(name: str, command: str) -> str:
    _, wt = _init_worktrees()
    return wt.run(name, command)


def _worktree_closeout(name: str, action: str, reason: str = "",
                       force: bool = False, complete_task: bool = False) -> str:
    _, wt = _init_worktrees()
    return wt.closeout(name, action, reason, force, complete_task)


def _worktree_keep(name: str) -> str:
    _, wt = _init_worktrees()
    return wt.keep(name)


def _worktree_remove(name: str, force: bool = False,
                     complete_task: bool = False, reason: str = "") -> str:
    _, wt = _init_worktrees()
    return wt.remove(name, force, complete_task, reason)


def _worktree_events(limit: int = 20) -> str:
    ev, _ = _init_worktrees()
    return ev.list_recent(limit)


# MCP 管理工具（延迟初始化路由器单例）
_MCP_ROUTER = None


def get_mcp_router():
    """获取全局 MCP 路由器实例（延迟初始化）。"""
    global _MCP_ROUTER
    if _MCP_ROUTER is None:
        from mcp.router import MCPToolRouter
        _MCP_ROUTER = MCPToolRouter()
    return _MCP_ROUTER


def _mcp_list_servers() -> str:
    router = get_mcp_router()
    servers = router.list_servers()
    if not servers:
        return "没有已连接的 MCP 服务器。"
    lines = []
    for s in servers:
        status = "已连接" if s["connected"] else "已断开"
        lines.append(f"- {s['name']} [{status}]: {s['tool_count']} 个工具 ({s['command']})")
    return "\n".join(lines)


def _mcp_connect(server_name: str, command: str, args: list[str] | None = None) -> str:
    from mcp.client import MCPClient
    router = get_mcp_router()
    if server_name in router.clients:
        return f"Error: 服务器 '{server_name}' 已存在，请先断开。"
    client = MCPClient(server_name, command, args)
    if not client.connect():
        return f"Error: 无法连接到 MCP 服务器 '{server_name}'。"
    tools = client.list_tools()
    router.register_client(client)
    return f"已连接到 MCP 服务器 '{server_name}'，发现 {len(tools)} 个工具。"


def _mcp_disconnect(server_name: str) -> str:
    router = get_mcp_router()
    if router.unregister_client(server_name):
        return f"已断开 MCP 服务器 '{server_name}'。"
    return f"Error: 未找到服务器 '{server_name}'。"


def handle_mcp_or_native(tool_name: str, tool_input: dict) -> str:
    """统一路由：MCP 工具走路由器，原生工具走 handlers 映射表。"""
    router = get_mcp_router()
    if router.is_mcp_tool(tool_name):
        return router.call(tool_name, tool_input)
    fn = handlers.get(tool_name)
    return fn(**tool_input) if fn else f"Unknown tool: {tool_name}"


def build_tool_pool() -> list[dict]:
    """组装完整工具池：原生工具 + MCP 工具。

    原生工具优先——名称冲突时 MCP 工具被跳过，
    确保本地核心行为始终可预测。
    """
    all_tools = list(_tools)
    router = get_mcp_router()
    mcp_tools = router.get_all_tools()
    native_names = {t["function"]["name"] for t in all_tools}
    for tool in mcp_tools:
        if tool["function"]["name"] not in native_names:
            all_tools.append(tool)
    return all_tools


# Worktree 工具（延迟初始化单例）
_EVENT_BUS = None
_WORKTREES = None

def _init_worktrees():
    """延迟初始化 EventBus 和 WorktreeManager。"""
    global _EVENT_BUS, _WORKTREES
    if _EVENT_BUS is None:
        from worktrees.event_bus import EventBus
        from tools.sandbox import WORKDIR
        _EVENT_BUS = EventBus(WORKDIR / ".worktrees" / "events.jsonl")
    if _WORKTREES is None:
        from worktrees.manager import WorktreeManager, detect_repo_root
        from tools.sandbox import WORKDIR
        repo_root = detect_repo_root(WORKDIR) or WORKDIR
        _WORKTREES = WorktreeManager(repo_root, TASK_MANAGER, _EVENT_BUS)
    return _EVENT_BUS, _WORKTREES


# Memory 工具（使用全局单例，由 loop.py 注入）
_MEMORY = None

def _init_memory():
    global _MEMORY
    if _MEMORY is None:
        from memory import MemoryManager
        _MEMORY = MemoryManager()
    return _MEMORY

def _save_memory(name: str, body: str, type: str = "project", description: str = "") -> str:
    mem = _init_memory()
    entry = mem.save(name, body, type, description)
    return f"Saved memory '{entry.name}' ({entry.type})"

def _search_memory(keyword: str) -> str:
    mem = _init_memory()
    results = mem.search(keyword)
    if not results:
        return "No memories found."
    return "\n\n".join(
        f"[{e.type}] {e.name}: {e.body[:300]}" for e in results
    )

def _list_memories() -> str:
    mem = _init_memory()
    entries = mem.load_all()
    if not entries:
        return "No memories saved."
    return "\n".join(
        f"- [{e.type}] {e.name}: {e.description}" for e in entries
    )

def _delete_memory(name: str) -> str:
    mem = _init_memory()
    if mem.delete(name):
        return f"Deleted memory '{name}'"
    return f"Memory '{name}' not found"


# 工具映射表
handlers: dict[str, callable] = {
    "bash": _bash,
    "read_file": _read_file,
    "write_file": _write_file,
    "edit_file": _edit_file,
    "sub_agent": _sub_agent,
    "task_create": _task_create,
    "task_update": _task_update,
    "task_list": _task_list,
    "task_get": _task_get,
    "background_run": _background_run,
    "background_output": _background_output,
    "background_stop": _background_stop,
    "background_list": _background_list,
    "cron_create": _cron_create,
    "cron_delete": _cron_delete,
    "cron_list": _cron_list,
    "spawn_teammate": _spawn_teammate,
    "list_teammates": _list_teammates,
    "send_message": _send_message,
    "read_inbox": _read_inbox,
    "broadcast": _broadcast,
    "shutdown_request": _shutdown_request,
    "plan_approval": _plan_approval,
    "request_status": _request_status,
    "list_requests": _list_requests,
    "load_skill": _load_skill,
    "compact": _compact,
    "save_memory": _save_memory,
    "search_memory": _search_memory,
    "list_memories": _list_memories,
    "delete_memory": _delete_memory,
    "idle": _idle,
    "claim_task": _claim_task_handler,
    "worktree_create": _worktree_create,
    "worktree_list": _worktree_list,
    "worktree_enter": _worktree_enter,
    "worktree_status": _worktree_status,
    "worktree_run": _worktree_run,
    "worktree_closeout": _worktree_closeout,
    "worktree_keep": _worktree_keep,
    "worktree_remove": _worktree_remove,
    "worktree_events": _worktree_events,
    "mcp_list_servers": _mcp_list_servers,
    "mcp_connect": _mcp_connect,
    "mcp_disconnect": _mcp_disconnect,
}


# 工具分类（单一来源：permission 模块从此处读取）
READ_ONLY_TOOLS = {"read_file", "load_skill", "compact", "sub_agent", "task_list", "task_get", "search_memory", "list_memories", "background_output", "background_list", "cron_list", "list_teammates", "read_inbox", "request_status", "list_requests", "idle", "worktree_list", "worktree_status", "worktree_enter", "worktree_events", "mcp_list_servers"}
WRITE_TOOLS     = {"write_file", "edit_file", "bash", "save_memory", "delete_memory", "task_create", "task_update", "background_run", "background_stop", "cron_create", "cron_delete", "spawn_teammate", "send_message", "broadcast", "shutdown_request", "plan_approval", "claim_task", "worktree_create", "worktree_run", "worktree_closeout", "worktree_keep", "worktree_remove", "mcp_connect", "mcp_disconnect"}