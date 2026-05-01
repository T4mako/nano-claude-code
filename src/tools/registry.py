import os
import shutil
import subprocess
from tools.sandbox import WORKDIR, safe_path
from tasks.manager import TASK_MANAGER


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
    "load_skill": _load_skill,
    "compact": _compact,
    "save_memory": _save_memory,
    "search_memory": _search_memory,
    "list_memories": _list_memories,
    "delete_memory": _delete_memory,
}


# 工具分类（单一来源：permission 模块从此处读取）
READ_ONLY_TOOLS = {"read_file", "load_skill", "compact", "sub_agent", "task_list", "task_get", "search_memory", "list_memories"}
WRITE_TOOLS     = {"write_file", "edit_file", "bash", "save_memory", "delete_memory", "task_create", "task_update"}