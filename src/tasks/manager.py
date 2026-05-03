"""
Task Manager -- 持久化任务图，跨会话复用。

存储结构：
  .tasks/
    task_1.json
    task_2.json
    ...

每个任务是独立的 JSON 文件，携带依赖关系（blockedBy / blocks）。
任务完成后自动从其他任务的 blockedBy 中清除。

与 todo（内存中的临时计划）不同，task 持久化到磁盘，支持依赖图。
"""

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

TASK_STATUSES = ("pending", "in_progress", "completed", "deleted")
TASK_REMINDER_INTERVAL = 6

_STATUS_MARKERS = {
    "pending": "[ ]",
    "in_progress": "[>]",
    "completed": "[x]",
    "deleted": "[-]",
}


@dataclass
class TaskRecord:
    """一条任务的结构化表示（含 worktree 绑定信息）。"""
    id: int
    subject: str
    description: str = ""
    status: str = "pending"
    blocked_by: list[int] = field(default_factory=list)
    blocks: list[int] = field(default_factory=list)
    owner: str = ""
    # worktree 隔离执行字段
    worktree: str = ""
    worktree_state: str = "unbound"  # unbound / active / kept / removed
    last_worktree: str = ""
    closeout: dict | None = None

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "subject": self.subject,
            "description": self.description,
            "status": self.status,
            "blockedBy": list(self.blocked_by),
            "blocks": list(self.blocks),
            "owner": self.owner,
            "worktree": self.worktree,
            "worktree_state": self.worktree_state,
            "last_worktree": self.last_worktree,
        }
        if self.closeout is not None:
            d["closeout"] = self.closeout
        return d

    @staticmethod
    def from_dict(d: dict) -> "TaskRecord":
        return TaskRecord(
            id=d["id"],
            subject=d["subject"],
            description=d.get("description", ""),
            status=d.get("status", "pending"),
            blocked_by=d.get("blockedBy", []),
            blocks=d.get("blocks", []),
            owner=d.get("owner", ""),
            worktree=d.get("worktree", ""),
            worktree_state=d.get("worktree_state", "unbound"),
            last_worktree=d.get("last_worktree", ""),
            closeout=d.get("closeout"),
        )


class TaskManager:
    """
    持久化任务管理器。

    用法：
        tm = TaskManager()
        rec = tm.create("实现登录", "用 JWT 做认证")
        tm.update(rec.id, status="in_progress")
        tm.update(rec.id, status="completed")
        print(tm.list_all())
    """

    def __init__(self, tasks_dir: Path | None = None):
        if tasks_dir:
            self.tasks_dir = tasks_dir
        else:
            from tools.sandbox import WORKDIR
            self.tasks_dir = WORKDIR / ".tasks"
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        self._next_id = self._max_id() + 1
        self._turns_since_use = 0  # 距离上次使用 task 工具的轮数

    def _max_id(self) -> int:
        ids = []
        for f in self.tasks_dir.glob("task_*.json"):
            try:
                ids.append(int(f.stem.split("_")[1]))
            except (IndexError, ValueError):
                continue
        return max(ids) if ids else 0

    def _task_file(self, task_id: int) -> Path:
        return self.tasks_dir / f"task_{task_id}.json"

    def _load(self, task_id: int) -> TaskRecord:
        path = self._task_file(task_id)
        if not path.exists():
            raise ValueError(f"Task {task_id} not found")
        return TaskRecord.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def _save(self, record: TaskRecord) -> None:
        path = self._task_file(record.id)
        path.write_text(json.dumps(record.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")

    def _clear_dependency(self, completed_id: int) -> None:
        """任务完成后，从所有其他任务的 blockedBy 中移除该 id。"""
        for f in self.tasks_dir.glob("task_*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            blocked_by = data.get("blockedBy", [])
            if completed_id in blocked_by:
                blocked_by.remove(completed_id)
                data["blockedBy"] = blocked_by
                f.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    def note_task_used(self) -> None:
        """本轮使用了 task 工具，重置计数器。"""
        self._turns_since_use = 0

    def note_turn_without_use(self) -> None:
        """本轮未使用 task 工具，计数器 +1。"""
        self._turns_since_use += 1

    def reminder(self) -> str | None:
        """超过提醒间隔时返回提醒消息，否则 None。"""
        if self._turns_since_use < TASK_REMINDER_INTERVAL:
            return None
        self._turns_since_use = 0
        return (
            "<reminder>Check your task list before continuing. "
            "Use task_list to review, task_update to mark progress.</reminder>"
        )

    # ---- public API ----

    def exists(self, task_id: int) -> bool:
        """检查任务是否存在。"""
        return self._task_file(task_id).exists()

    def bind_worktree(self, task_id: int, worktree: str, owner: str = "") -> str:
        """将任务绑定到一个 worktree 执行隔离目录。"""
        record = self._load(task_id)
        record.worktree = worktree
        record.last_worktree = worktree
        record.worktree_state = "active"
        if owner:
            record.owner = owner
        if record.status == "pending":
            record.status = "in_progress"
        self._save(record)
        return json.dumps(record.to_dict(), indent=2, ensure_ascii=False)

    def unbind_worktree(self, task_id: int) -> str:
        """解除任务的 worktree 绑定。"""
        record = self._load(task_id)
        record.worktree = ""
        record.worktree_state = "unbound"
        self._save(record)
        return json.dumps(record.to_dict(), indent=2, ensure_ascii=False)

    def record_closeout(self, task_id: int, action: str, reason: str = "",
                        keep_binding: bool = False) -> str:
        """记录 closeout 操作（kept 或 removed）。"""
        record = self._load(task_id)
        record.closeout = {
            "action": action,
            "reason": reason,
            "at": time.time(),
        }
        record.worktree_state = action
        if not keep_binding:
            record.worktree = ""
        self._save(record)
        return json.dumps(record.to_dict(), indent=2, ensure_ascii=False)

    def create(self, subject: str, description: str = "", active_form: str = "") -> str:
        """创建新任务，返回 JSON 字符串。"""
        subject = subject.strip()
        if not subject:
            raise ValueError("subject is required")
        record = TaskRecord(
            id=self._next_id,
            subject=subject,
            description=description.strip(),
        )
        self._save(record)
        self._next_id += 1
        return json.dumps(record.to_dict(), indent=2, ensure_ascii=False)

    def get(self, task_id: int) -> str:
        """获取任务详情，返回 JSON 字符串。"""
        return json.dumps(self._load(task_id).to_dict(), indent=2, ensure_ascii=False)

    def update(
        self,
        task_id: int,
        status: str | None = None,
        owner: str | None = None,
        subject: str | None = None,
        description: str | None = None,
        add_blocked_by: list[int] | None = None,
        add_blocks: list[int] | None = None,
    ) -> str:
        """更新任务字段，返回 JSON 字符串。"""
        record = self._load(task_id)

        if subject is not None:
            record.subject = subject.strip()
        if description is not None:
            record.description = description.strip()
        if owner is not None:
            record.owner = owner

        if status:
            if status not in TASK_STATUSES:
                raise ValueError(f"Invalid status: {status}")
            record.status = status
            if status == "completed":
                self._clear_dependency(task_id)

        if add_blocked_by:
            record.blocked_by = list(set(record.blocked_by + add_blocked_by))

        if add_blocks:
            record.blocks = list(set(record.blocks + add_blocks))
            # 双向更新：被阻塞任务的 blockedBy 也要加上本任务
            for blocked_id in add_blocks:
                try:
                    blocked = self._load(blocked_id)
                    if task_id not in blocked.blocked_by:
                        blocked.blocked_by.append(task_id)
                        self._save(blocked)
                except ValueError:
                    pass

        self._save(record)
        return json.dumps(record.to_dict(), indent=2, ensure_ascii=False)

    def list_all(self) -> str:
        """列出所有任务，返回可读的 checklist 文本。"""
        records = []
        for f in sorted(self.tasks_dir.glob("task_*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                records.append(TaskRecord.from_dict(data))
            except (OSError, json.JSONDecodeError):
                continue

        if not records:
            return "No tasks."

        lines = []
        for r in records:
            if r.status == "deleted":
                continue
            marker = _STATUS_MARKERS.get(r.status, "[?]")
            line = f"{marker} #{r.id}: {r.subject}"
            if r.owner:
                line += f" owner={r.owner}"
            if r.worktree:
                line += f" wt={r.worktree}"
            if r.blocked_by:
                line += f" (blocked by: {r.blocked_by})"
            if r.status == "in_progress" and r.description:
                line += f" ({r.description})"
            lines.append(line)

        if not lines:
            return "No tasks."

        pending = sum(1 for r in records if r.status == "pending")
        in_progress = sum(1 for r in records if r.status == "in_progress")
        completed = sum(1 for r in records if r.status == "completed")
        lines.append(f"\n({pending} pending, {in_progress} in progress, {completed} completed)")

        return "\n".join(lines)


# 全局单例
TASK_MANAGER = TaskManager()
