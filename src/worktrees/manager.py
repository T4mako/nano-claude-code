"""
WorktreeManager -- Git Worktree 隔离执行管理器。

为每个任务创建独立的 git worktree 分支，在隔离的目录中并行执行代码变更。
索引文件 .worktrees/index.json 追踪所有 worktree 的状态。

核心理念："按目录隔离，按任务 ID 协调。"

Worktree 生命周期：
  create → enter → run (多次) → closeout (keep/remove)
"""

import json
import re
import subprocess
import time
from pathlib import Path

from worktrees.event_bus import EventBus


def detect_repo_root(cwd: Path) -> Path | None:
    """检测 git 仓库根目录。"""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd, capture_output=True, text=True, timeout=10,
        )
        root = Path(r.stdout.strip())
        return root if r.returncode == 0 and root.exists() else None
    except Exception:
        return None


class WorktreeManager:
    """
    Git Worktree 隔离执行管理器。

    为每个任务创建独立的 worktree 分支，在隔离目录中执行变更。
    通过 .worktrees/index.json 索引追踪所有 worktree 状态。
    """

    def __init__(self, repo_root: Path, task_manager, event_bus: EventBus):
        self.repo_root = repo_root
        self.tasks = task_manager
        self.events = event_bus
        self.dir = repo_root / ".worktrees"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.dir / "index.json"
        if not self.index_path.exists():
            self.index_path.write_text(
                json.dumps({"worktrees": []}, indent=2), encoding="utf-8",
            )
        self.git_available = self._check_git()

    def _check_git(self) -> bool:
        """检查当前目录是否在 git 仓库中。"""
        try:
            r = subprocess.run(
                ["git", "rev-parse", "--is-inside-work-tree"],
                cwd=self.repo_root, capture_output=True, text=True, timeout=10,
            )
            return r.returncode == 0
        except Exception:
            return False

    def _run_git(self, args: list[str]) -> str:
        """执行 git 命令并返回输出。"""
        if not self.git_available:
            raise RuntimeError("Not in a git repository.")
        r = subprocess.run(
            ["git", *args], cwd=self.repo_root,
            capture_output=True, text=True, timeout=120,
        )
        if r.returncode != 0:
            raise RuntimeError(
                (r.stdout + r.stderr).strip() or f"git {' '.join(args)} failed"
            )
        return (r.stdout + r.stderr).strip() or "(no output)"

    def _load_index(self) -> dict:
        return json.loads(self.index_path.read_text(encoding="utf-8"))

    def _save_index(self, data: dict):
        self.index_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8",
        )

    def _find(self, name: str) -> dict | None:
        """按名称查找 worktree 索引条目。"""
        for wt in self._load_index().get("worktrees", []):
            if wt.get("name") == name:
                return wt
        return None

    def _update_entry(self, name: str, **changes) -> dict:
        """更新索引中指定 worktree 的字段。"""
        idx = self._load_index()
        updated = None
        for item in idx.get("worktrees", []):
            if item.get("name") == name:
                item.update(changes)
                updated = item
                break
        self._save_index(idx)
        if not updated:
            raise ValueError(f"Worktree '{name}' not found in index")
        return updated

    @staticmethod
    def _validate_name(name: str):
        """校验 worktree 名称（1-40 字符，字母数字._-）。"""
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", name or ""):
            raise ValueError(
                "Invalid worktree name. Use 1-40 chars: letters, digits, ., _, -"
            )

    # ---- 公共 API ----

    def create(self, name: str, task_id: int | None = None,
               base_ref: str = "HEAD") -> str:
        """
        创建 git worktree 并绑定到任务。

        Args:
            name: worktree 名称（同时也是分支后缀）
            task_id: 可选的任务 ID，创建后自动绑定
            base_ref: 基准 ref（默认 HEAD）

        Returns:
            worktree 条目的 JSON 字符串
        """
        self._validate_name(name)
        if self._find(name):
            raise ValueError(f"Worktree '{name}' already exists")
        if task_id is not None and not self.tasks.exists(task_id):
            raise ValueError(f"Task {task_id} not found")

        path = self.dir / name
        branch = f"wt/{name}"

        self.events.emit("worktree.create.before", task_id=task_id, wt_name=name)
        try:
            self._run_git(["worktree", "add", "-b", branch, str(path), base_ref])

            entry = {
                "name": name,
                "path": str(path),
                "branch": branch,
                "task_id": task_id,
                "status": "active",
                "created_at": time.time(),
            }
            idx = self._load_index()
            idx["worktrees"].append(entry)
            self._save_index(idx)

            if task_id is not None:
                self.tasks.bind_worktree(task_id, name)

            self.events.emit("worktree.create.after", task_id=task_id, wt_name=name)
            return json.dumps(entry, indent=2, ensure_ascii=False)
        except Exception as e:
            self.events.emit(
                "worktree.create.failed", task_id=task_id, wt_name=name, error=str(e),
            )
            raise

    def list_all(self) -> str:
        """列出索引中所有 worktree。"""
        wts = self._load_index().get("worktrees", [])
        if not wts:
            return "No worktrees in index."
        lines = []
        for wt in wts:
            suffix = f" task={wt['task_id']}" if wt.get("task_id") else ""
            lines.append(
                f"[{wt.get('status', '?')}] {wt['name']} -> {wt['path']} "
                f"({wt.get('branch', '-')}){suffix}"
            )
        return "\n".join(lines)

    def status(self, name: str) -> str:
        """显示指定 worktree 的 git status。"""
        wt = self._find(name)
        if not wt:
            return f"Error: Unknown worktree '{name}'"
        path = Path(wt["path"])
        if not path.exists():
            return f"Error: Worktree path missing: {path}"
        r = subprocess.run(
            ["git", "status", "--short", "--branch"],
            cwd=path, capture_output=True, text=True, timeout=60,
        )
        return (r.stdout + r.stderr).strip() or "Clean worktree"

    def enter(self, name: str) -> str:
        """标记进入 worktree（更新访问时间）。"""
        wt = self._find(name)
        if not wt:
            return f"Error: Unknown worktree '{name}'"
        path = Path(wt["path"])
        if not path.exists():
            return f"Error: Worktree path missing: {path}"
        updated = self._update_entry(name, last_entered_at=time.time())
        self.events.emit(
            "worktree.enter", task_id=wt.get("task_id"), wt_name=name, path=str(path),
        )
        return json.dumps(updated, indent=2, ensure_ascii=False)

    def run(self, name: str, command: str) -> str:
        """在指定 worktree 目录中执行 shell 命令。"""
        dangerous = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]
        if any(d in command for d in dangerous):
            return "Error: Dangerous command blocked"

        wt = self._find(name)
        if not wt:
            return f"Error: Unknown worktree '{name}'"
        path = Path(wt["path"])
        if not path.exists():
            return f"Error: Worktree path missing: {path}"

        try:
            self._update_entry(
                name,
                last_entered_at=time.time(),
                last_command_at=time.time(),
                last_command_preview=command[:120],
            )
            self.events.emit(
                "worktree.run.before", task_id=wt.get("task_id"),
                wt_name=name, command=command[:120],
            )
            r = subprocess.run(
                command, shell=True, cwd=path,
                capture_output=True, text=True, timeout=300,
            )
            out = (r.stdout + r.stderr).strip()
            self.events.emit(
                "worktree.run.after", task_id=wt.get("task_id"), wt_name=name,
            )
            return out[:50000] if out else "(no output)"
        except subprocess.TimeoutExpired:
            self.events.emit(
                "worktree.run.timeout", task_id=wt.get("task_id"), wt_name=name,
            )
            return "Error: Timeout (300s)"

    def remove(
        self,
        name: str,
        force: bool = False,
        complete_task: bool = False,
        reason: str = "",
    ) -> str:
        """
        移除 worktree 并更新索引。

        Args:
            name: worktree 名称
            force: 强制移除（即使有未提交的更改）
            complete_task: 同时将绑定的任务标记为 completed
            reason: 移除原因
        """
        wt = self._find(name)
        if not wt:
            return f"Error: Unknown worktree '{name}'"

        task_id = wt.get("task_id")
        self.events.emit("worktree.remove.before", task_id=task_id, wt_name=name)

        try:
            args = ["worktree", "remove"]
            if force:
                args.append("--force")
            args.append(wt["path"])
            self._run_git(args)

            if complete_task and task_id is not None:
                self.tasks.update(task_id, status="completed")
                self.events.emit("task.completed", task_id=task_id, wt_name=name)

            if task_id is not None:
                self.tasks.record_closeout(task_id, "removed", reason, keep_binding=False)

            self._update_entry(
                name,
                status="removed",
                removed_at=time.time(),
                closeout={"action": "remove", "reason": reason, "at": time.time()},
            )
            self.events.emit("worktree.remove.after", task_id=task_id, wt_name=name)
            return f"Removed worktree '{name}'"
        except Exception as e:
            self.events.emit(
                "worktree.remove.failed", task_id=task_id, wt_name=name, error=str(e),
            )
            raise

    def keep(self, name: str) -> str:
        """标记 worktree 为保留状态（不删除）。"""
        wt = self._find(name)
        if not wt:
            return f"Error: Unknown worktree '{name}'"

        if wt.get("task_id") is not None:
            self.tasks.record_closeout(wt["task_id"], "kept", "", keep_binding=True)

        self._update_entry(
            name,
            status="kept",
            kept_at=time.time(),
            closeout={"action": "keep", "reason": "", "at": time.time()},
        )
        self.events.emit("worktree.keep", task_id=wt.get("task_id"), wt_name=name)
        return json.dumps(self._find(name), indent=2, ensure_ascii=False)

    def closeout(
        self,
        name: str,
        action: str,
        reason: str = "",
        force: bool = False,
        complete_task: bool = False,
    ) -> str:
        """
        高层 closeout 接口：根据 action 决定保留或移除。

        Args:
            name: worktree 名称
            action: "keep" 或 "remove"
            reason: 操作原因
            force: 移除时是否强制
            complete_task: 是否同时完成绑定的任务
        """
        if action == "keep":
            wt = self._find(name)
            if not wt:
                return f"Error: Unknown worktree '{name}'"
            if wt.get("task_id") is not None:
                self.tasks.record_closeout(
                    wt["task_id"], "kept", reason, keep_binding=True,
                )
                if complete_task:
                    self.tasks.update(wt["task_id"], status="completed")
            self._update_entry(
                name,
                status="kept",
                kept_at=time.time(),
                closeout={"action": "keep", "reason": reason, "at": time.time()},
            )
            self.events.emit(
                "worktree.closeout.keep", task_id=wt.get("task_id"),
                wt_name=name, reason=reason,
            )
            return json.dumps(self._find(name), indent=2, ensure_ascii=False)

        if action == "remove":
            self.events.emit(
                "worktree.closeout.remove", wt_name=name, reason=reason,
            )
            return self.remove(
                name, force=force, complete_task=complete_task, reason=reason,
            )

        raise ValueError("action must be 'keep' or 'remove'")
