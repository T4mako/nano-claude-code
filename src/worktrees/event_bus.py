"""
EventBus -- 追加式生命周期事件日志。

记录 worktree 的创建、进入、执行、关闭等事件，
用于可观测性和调试。存储为 JSONL 格式。
"""

import json
import time
from pathlib import Path


class EventBus:
    """追加式事件日志，写入 .worktrees/events.jsonl。"""

    def __init__(self, event_log_path: Path):
        self.path = event_log_path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("", encoding="utf-8")

    def emit(self, event: str, task_id: int | None = None,
             wt_name: str | None = None, error: str | None = None,
             **extra):
        """写入一条事件到日志文件。"""
        payload: dict = {"event": event, "ts": time.time()}
        if task_id is not None:
            payload["task_id"] = task_id
        if wt_name:
            payload["worktree"] = wt_name
        if error:
            payload["error"] = error
        payload.update(extra)
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False) + "\n")

    def list_recent(self, limit: int = 20) -> str:
        """返回最近 N 条事件的 JSON 字符串。"""
        n = max(1, min(int(limit or 20), 200))
        lines = self.path.read_text(encoding="utf-8").splitlines()
        items = []
        for line in lines[-n:]:
            try:
                items.append(json.loads(line))
            except Exception:
                items.append({"event": "parse_error", "raw": line})
        return json.dumps(items, indent=2, ensure_ascii=False)
