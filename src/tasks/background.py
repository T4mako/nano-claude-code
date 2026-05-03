"""
BackgroundTaskManager -- 后台任务管理器。

在后台运行 shell 命令，支持查询状态、获取输出、停止任务。
每个后台任务关联一个子进程，输出写入临时文件以便异步读取。

用法：
    bg = BackgroundTaskManager()
    task_id = bg.start("ping localhost -n 10")
    print(bg.status(task_id))
    print(bg.output(task_id))
    bg.stop(task_id)
"""

import os
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path


def _resolve_shell() -> str:
    """根据平台选择 shell。"""
    if os.name == "nt":
        return os.environ.get("COMSPEC") or shutil.which("cmd.exe") or "cmd.exe"
    return shutil.which("bash") or shutil.which("sh") or "/bin/sh"


_SHELL = _resolve_shell()

# 任务状态
STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_STOPPED = "stopped"
STATUS_FAILED = "failed"


@dataclass
class BackgroundTask:
    """一个后台任务的结构化表示。"""
    id: int
    command: str
    status: str = STATUS_RUNNING
    pid: int | None = None
    output_file: str = ""      # 输出文件路径
    started_at: float = 0.0    # 启动时间戳
    ended_at: float | None = None
    exit_code: int | None = None
    description: str = ""      # 简短描述


class BackgroundTaskManager:
    """
    后台任务管理器。

    管理多个并行运行的 shell 进程，提供启动、查询、获取输出、停止等操作。
    输出通过临时文件缓冲，支持阻塞与非阻塞读取。
    """

    def __init__(self, workdir: Path | None = None):
        self.workdir = workdir or Path.cwd()
        self._tasks: dict[int, BackgroundTask] = {}
        self._processes: dict[int, subprocess.Popen] = {}
        self._stdout_handles: dict[int, object] = {}  # 保存 stdout 文件句柄
        self._next_id = 1
        self._lock = threading.Lock()

    def _tmp_dir(self) -> Path:
        """返回临时输出目录，不存在则创建。"""
        d = Path(tempfile.gettempdir()) / "mini_claude_bg_tasks"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def start(self, command: str, description: str = "", timeout: int = 0) -> str:
        """
        在后台启动一个 shell 命令。

        Args:
            command: 要执行的 shell 命令
            description: 简短描述（可选）
            timeout: 超时秒数，0 表示不限制

        Returns:
            JSON 字符串，包含任务 ID 和基本信息
        """
        import json

        with self._lock:
            task_id = self._next_id
            self._next_id += 1

        out_file = self._tmp_dir() / f"bg_task_{task_id}.txt"

        try:
            stdout_fh = open(out_file, "w", encoding="utf-8")
            proc = subprocess.Popen(
                command,
                shell=True,
                executable=_SHELL,
                cwd=self.workdir,
                stdout=stdout_fh,
                stderr=subprocess.STDOUT,
            )
        except Exception as e:
            return json.dumps({
                "error": f"启动失败: {e}",
            }, ensure_ascii=False)

        with self._lock:
            self._stdout_handles[task_id] = stdout_fh

        task = BackgroundTask(
            id=task_id,
            command=command,
            status=STATUS_RUNNING,
            pid=proc.pid,
            output_file=str(out_file),
            started_at=time.time(),
            description=description,
        )

        with self._lock:
            self._tasks[task_id] = task
            self._processes[task_id] = proc

        # 启动后台监控线程，进程结束后自动更新状态
        monitor = threading.Thread(
            target=self._monitor_process,
            args=(task_id, timeout),
            daemon=True,
        )
        monitor.start()

        return json.dumps({
            "task_id": task_id,
            "pid": proc.pid,
            "status": STATUS_RUNNING,
            "command": command,
            "description": description,
            "output_file": str(out_file),
        }, ensure_ascii=False, indent=2)

    def _monitor_process(self, task_id: int, timeout: int) -> None:
        """监控进程状态，结束后更新任务信息。"""
        proc = self._processes.get(task_id)
        if proc is None:
            return

        try:
            if timeout > 0:
                proc.wait(timeout=timeout)
            else:
                proc.wait()
            exit_code = proc.returncode
            status = STATUS_COMPLETED if exit_code == 0 else STATUS_FAILED
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            exit_code = -1
            status = STATUS_STOPPED
        except Exception:
            exit_code = -1
            status = STATUS_FAILED

        # 关闭 stdout 文件句柄，确保缓冲区刷新到磁盘
        with self._lock:
            fh = self._stdout_handles.pop(task_id, None)
        if fh:
            try:
                fh.close()
            except OSError:
                pass

        with self._lock:
            task = self._tasks.get(task_id)
            if task:
                task.status = status
                task.exit_code = exit_code
                task.ended_at = time.time()

    def output(self, task_id: int, block: bool = False, timeout: int = 30) -> str:
        """
        获取后台任务的输出。

        Args:
            task_id: 任务 ID
            block: 是否阻塞等待任务完成
            timeout: 阻塞模式下的最大等待秒数

        Returns:
            任务输出文本（截断至 50000 字符）
        """
        import json

        task = self._tasks.get(task_id)
        if not task:
            return json.dumps({
                "error": f"任务 {task_id} 不存在",
            }, ensure_ascii=False)

        # 阻塞模式：等待进程结束
        if block:
            proc = self._processes.get(task_id)
            if proc and proc.poll() is None:
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    return json.dumps({
                        "error": f"等待超时（{timeout}s），任务仍在运行",
                        "status": task.status,
                        "partial_output": self._read_output(task, 10000),
                    }, ensure_ascii=False, indent=2)

        # 读取输出文件
        output_text = self._read_output(task, 50000)

        elapsed = time.time() - task.started_at
        if task.ended_at:
            elapsed = task.ended_at - task.started_at

        return json.dumps({
            "task_id": task_id,
            "status": task.status,
            "exit_code": task.exit_code,
            "elapsed_seconds": round(elapsed, 1),
            "output": output_text,
        }, ensure_ascii=False, indent=2)

    def _read_output(self, task: BackgroundTask, limit: int = 50000) -> str:
        """读取任务输出文件。"""
        try:
            path = Path(task.output_file)
            if path.exists():
                text = path.read_text(encoding="utf-8")
                if len(text) > limit:
                    return text[:limit] + f"\n... (截断，共 {len(text)} 字符)"
                return text
        except Exception as e:
            return f"(读取输出失败: {e})"
        return ""

    def stop(self, task_id: int) -> str:
        """
        停止一个正在运行的后台任务。

        Args:
            task_id: 任务 ID

        Returns:
            JSON 字符串，包含停止结果
        """
        import json

        task = self._tasks.get(task_id)
        if not task:
            return json.dumps({
                "error": f"任务 {task_id} 不存在",
            }, ensure_ascii=False)

        if task.status != STATUS_RUNNING:
            return json.dumps({
                "message": f"任务 {task_id} 已经结束（状态: {task.status}）",
                "status": task.status,
            }, ensure_ascii=False)

        proc = self._processes.get(task_id)
        if proc and proc.poll() is None:
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception as e:
                return json.dumps({
                    "error": f"停止失败: {e}",
                }, ensure_ascii=False)

        with self._lock:
            task.status = STATUS_STOPPED
            task.ended_at = time.time()

        return json.dumps({
            "message": f"任务 {task_id} 已停止",
            "task_id": task_id,
            "status": STATUS_STOPPED,
        }, ensure_ascii=False)

    def list_all(self) -> str:
        """
        列出所有后台任务。

        Returns:
            可读的任务列表文本
        """
        if not self._tasks:
            return "没有后台任务。"

        lines = []
        for task_id in sorted(self._tasks.keys()):
            t = self._tasks[task_id]
            status_icon = {
                STATUS_RUNNING: "[运行中]",
                STATUS_COMPLETED: "[已完成]",
                STATUS_STOPPED: "[已停止]",
                STATUS_FAILED: "[失败]",
            }.get(t.status, "[未知]")

            elapsed = time.time() - t.started_at
            if t.ended_at:
                elapsed = t.ended_at - t.started_at

            line = f"  {status_icon} #{t.id}: {t.command[:60]}"
            if t.description:
                line += f" ({t.description})"
            line += f"  [{elapsed:.0f}s]"
            if t.exit_code is not None:
                line += f" exit={t.exit_code}"
            lines.append(line)

        return "\n".join(lines)

    def status(self, task_id: int) -> str:
        """
        获取单个后台任务的状态。

        Args:
            task_id: 任务 ID

        Returns:
            JSON 字符串，包含任务状态信息
        """
        import json

        task = self._tasks.get(task_id)
        if not task:
            return json.dumps({
                "error": f"任务 {task_id} 不存在",
            }, ensure_ascii=False)

        elapsed = time.time() - task.started_at
        if task.ended_at:
            elapsed = task.ended_at - task.started_at

        return json.dumps({
            "task_id": task.id,
            "command": task.command,
            "status": task.status,
            "pid": task.pid,
            "exit_code": task.exit_code,
            "elapsed_seconds": round(elapsed, 1),
            "description": task.description,
        }, ensure_ascii=False, indent=2)


# 全局单例
BACKGROUND_MANAGER = BackgroundTaskManager()
