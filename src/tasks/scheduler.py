"""
CronScheduler -- 定时任务调度器。

通过标准 5 字段 cron 表达式调度未来任务，到时将 prompt 注入主对话循环。

Cron 表达式格式（5 字段）：
  +-------+-------+-------+-------+-------+
  | 分    | 时    | 日    | 月    | 周    |
  | 0-59  | 0-23  | 1-31  | 1-12  | 0-6   |
  +-------+-------+-------+-------+-------+
  示例：
    "*/5 * * * *"   -> 每 5 分钟
    "0 9 * * 1"     -> 每周一 9:00
    "30 14 * * *"   -> 每天 14:30

两种持久化模式：
  session-only  -> 内存列表，退出即丢失
  durable       -> 持久化到 .claude/scheduled_tasks.json

两种触发模式：
  recurring     -> 重复触发，7 天后自动过期
  one-shot      -> 触发一次后自动删除

架构：
  +-------------------------------+
  |  后台守护线程                  |
  |  （每秒检查一次）              |
  |                               |
  |  for each task:               |
  |    if cron_matches(now):      |
  |      入队通知                  |
  +-------------------------------+
           |
           v
  [notification_queue]
           |
     (在 agent_loop 顶部 drain)
           |
           v
  [作为 user 消息注入 LLM 调用]
"""

import json
import os
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from queue import Queue, Empty


# 自动过期天数
AUTO_EXPIRY_DAYS = 7

# 避免整点/半点触发的抖动分钟值
JITTER_MINUTES = [0, 30]
JITTER_OFFSET_MAX = 4  # 抖动范围（分钟）


# ─── Cron 表达式解析 ─────────────────────────────────────────────────────────

def cron_matches(expr: str, dt: datetime) -> bool:
    """
    检查 5 字段 cron 表达式是否匹配给定时间。

    字段：分 时 日 月 周
    支持：* (任意), */N (每隔N), N (精确值), N-M (范围), N,M (列表)
    """
    fields = expr.strip().split()
    if len(fields) != 5:
        return False

    # Python weekday: 0=周一; cron: 0=周日，需要转换
    cron_dow = (dt.weekday() + 1) % 7
    values = [dt.minute, dt.hour, dt.day, dt.month, cron_dow]
    ranges = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]

    for field, value, (lo, hi) in zip(fields, values, ranges):
        if not _field_matches(field, value, lo, hi):
            return False
    return True


def _field_matches(field: str, value: int, lo: int, hi: int) -> bool:
    """匹配单个 cron 字段。"""
    if field == "*":
        return True

    for part in field.split(","):
        step = 1
        # 处理步进：*/N 或 N-M/S
        if "/" in part:
            part, step_str = part.split("/", 1)
            step = int(step_str)

        if part == "*":
            # */N -- 检查值是否在步进网格上
            if (value - lo) % step == 0:
                return True
        elif "-" in part:
            # 范围：N-M
            start, end = part.split("-", 1)
            start, end = int(start), int(end)
            if start <= value <= end and (value - start) % step == 0:
                return True
        else:
            # 精确值
            if int(part) == value:
                return True
    return False


# ─── PID 文件锁 ──────────────────────────────────────────────────────────────

class CronLock:
    """
    基于 PID 文件的锁，防止多个会话同时触发同一个 cron 任务。

    写入当前进程 PID 到锁文件，启动时检查已有锁是否属于存活进程。
    """

    def __init__(self, lock_path: Path):
        self._lock_path = lock_path

    def acquire(self) -> bool:
        """
        尝试获取锁。成功返回 True。
        如果锁文件存在，检查其中的 PID 是否仍存活：
        - 进程存活 → 锁被占用，返回 False
        - 进程已死 → 过期锁，可接管
        """
        if self._lock_path.exists():
            try:
                stored_pid = int(self._lock_path.read_text().strip())
                os.kill(stored_pid, 0)  # 信号 0：仅检测进程是否存在
                return False  # 进程存活，锁被占用
            except (ValueError, ProcessLookupError, PermissionError, OSError):
                pass  # 过期锁，继续接管

        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock_path.write_text(str(os.getpid()))
        return True

    def release(self):
        """释放锁（仅当锁属于当前进程时）。"""
        try:
            if self._lock_path.exists():
                stored_pid = int(self._lock_path.read_text().strip())
                if stored_pid == os.getpid():
                    self._lock_path.unlink()
        except (ValueError, OSError):
            pass


# ─── 定时任务调度器 ──────────────────────────────────────────────────────────

class CronScheduler:
    """
    定时任务调度器。

    管理定时任务的创建、删除、列表，通过后台线程每秒检查是否到期，
    到期后将 prompt 入队通知，由主循环在下次 LLM 调用前 drain。
    """

    def __init__(self, tasks_dir: Path | None = None):
        self._tasks_dir = tasks_dir or Path.cwd() / ".claude"
        self._tasks_file = self._tasks_dir / "scheduled_tasks.json"
        self._lock_file = self._tasks_dir / "cron.lock"

        self.tasks: list[dict] = []       # 所有定时任务
        self.queue: Queue = Queue()       # 通知队列
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_check_minute = -1      # 避免同一分钟内重复触发
        self._cron_lock = CronLock(self._lock_file)

    def start(self):
        """加载持久化任务并启动后台检查线程。"""
        self._load_durable()
        self._thread = threading.Thread(target=self._check_loop, daemon=True)
        self._thread.start()
        count = len(self.tasks)
        if count:
            print(f"[Cron] 已加载 {count} 个定时任务")

    def stop(self):
        """停止后台线程并释放锁。"""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=2)
        self._cron_lock.release()

    # ---- 公共 API ----

    def create(self, cron_expr: str, prompt: str,
               recurring: bool = True, durable: bool = False) -> str:
        """
        创建定时任务。

        Args:
            cron_expr: 5 字段 cron 表达式
            prompt: 任务触发时注入的 prompt
            recurring: True=重复触发，False=触发一次后删除
            durable: True=持久化到磁盘，False=仅当前会话

        Returns:
            创建结果的 JSON 字符串
        """
        task_id = str(uuid.uuid4())[:8]
        now = time.time()

        task = {
            "id": task_id,
            "cron": cron_expr,
            "prompt": prompt,
            "recurring": recurring,
            "durable": durable,
            "createdAt": now,
        }

        # 重复任务如果 cron 在整点/半点，添加抖动偏移避免拥堵
        if recurring:
            task["jitter_offset"] = self._compute_jitter(cron_expr)

        self.tasks.append(task)

        if durable:
            self._save_durable()

        mode = "recurring" if recurring else "one-shot"
        store = "durable" if durable else "session-only"

        return json.dumps({
            "id": task_id,
            "cron": cron_expr,
            "mode": mode,
            "storage": store,
            "prompt": prompt,
        }, ensure_ascii=False, indent=2)

    def delete(self, task_id: str) -> str:
        """删除定时任务。"""
        before = len(self.tasks)
        self.tasks = [t for t in self.tasks if t["id"] != task_id]
        if len(self.tasks) < before:
            self._save_durable()
            return json.dumps({"message": f"已删除任务 {task_id}"}, ensure_ascii=False)
        return json.dumps({"error": f"任务 {task_id} 不存在"}, ensure_ascii=False)

    def list_tasks(self) -> str:
        """列出所有定时任务。"""
        if not self.tasks:
            return "没有定时任务。"

        lines = []
        for t in self.tasks:
            mode = "重复" if t["recurring"] else "单次"
            store = "持久" if t["durable"] else "会话"
            age_hours = (time.time() - t["createdAt"]) / 3600
            lines.append(
                f"  {t['id']}  {t['cron']}  [{mode}/{store}] "
                f"({age_hours:.1f}h): {t['prompt'][:60]}"
            )
        return "\n".join(lines)

    def drain_notifications(self) -> list[str]:
        """取出队列中所有待处理的通知。"""
        notifications = []
        while True:
            try:
                notifications.append(self.queue.get_nowait())
            except Empty:
                break
        return notifications

    def detect_missed_tasks(self) -> list[dict]:
        """
        启动时检查是否有任务在会话关闭期间应该触发。

        遍历每个持久化任务的 last_fired 到当前时间的窗口，
        如果窗口内存在 cron 匹配点则标记为遗漏。

        Returns:
            遗漏任务列表
        """
        now = datetime.now()
        missed = []

        for task in self.tasks:
            last_fired = task.get("last_fired")
            if last_fired is None:
                continue

            last_dt = datetime.fromtimestamp(last_fired)
            check = last_dt + timedelta(minutes=1)
            cap = min(now, last_dt + timedelta(hours=24))

            while check <= cap:
                if cron_matches(task["cron"], check):
                    missed.append({
                        "id": task["id"],
                        "cron": task["cron"],
                        "prompt": task["prompt"],
                        "missed_at": check.isoformat(),
                    })
                    break  # 找到一个遗漏点即可
                check += timedelta(minutes=1)

        return missed

    # ---- 内部方法 ----

    def _compute_jitter(self, cron_expr: str) -> int:
        """如果 cron 分钟字段是整点（:00）或半点（:30），返回 1-4 分钟的偏移。"""
        fields = cron_expr.strip().split()
        if len(fields) < 1:
            return 0
        minute_field = fields[0]
        try:
            minute_val = int(minute_field)
            if minute_val in JITTER_MINUTES:
                return (hash(cron_expr) % JITTER_OFFSET_MAX) + 1
        except ValueError:
            pass
        return 0

    def _check_loop(self):
        """后台线程：每秒检查一次是否有任务到期。"""
        while not self._stop_event.is_set():
            now = datetime.now()
            current_minute = now.hour * 60 + now.minute

            # 每分钟只检查一次，避免重复触发
            if current_minute != self._last_check_minute:
                self._last_check_minute = current_minute
                self._check_tasks(now)

            self._stop_event.wait(timeout=1)

    def _check_tasks(self, now: datetime):
        """检查所有任务，触发到期的任务。"""
        expired = []
        fired_oneshots = []

        for task in self.tasks:
            # 重复任务 7 天自动过期
            age_days = (time.time() - task["createdAt"]) / 86400
            if task["recurring"] and age_days > AUTO_EXPIRY_DAYS:
                expired.append(task["id"])
                continue

            # 应用抖动偏移
            check_time = now
            jitter = task.get("jitter_offset", 0)
            if jitter:
                check_time = now - timedelta(minutes=jitter)

            if cron_matches(task["cron"], check_time):
                notification = f"[定时任务 {task['id']}]: {task['prompt']}"
                self.queue.put(notification)
                task["last_fired"] = time.time()
                print(f"[Cron] 已触发: {task['id']}")

                if not task["recurring"]:
                    fired_oneshots.append(task["id"])

        # 清理过期和单次任务
        if expired or fired_oneshots:
            remove_ids = set(expired) | set(fired_oneshots)
            self.tasks = [t for t in self.tasks if t["id"] not in remove_ids]
            for tid in expired:
                print(f"[Cron] 自动过期: {tid}（超过 {AUTO_EXPIRY_DAYS} 天）")
            for tid in fired_oneshots:
                print(f"[Cron] 单次任务已完成并移除: {tid}")
            self._save_durable()

    def _load_durable(self):
        """从磁盘加载持久化任务。"""
        if not self._tasks_file.exists():
            return
        try:
            data = json.loads(self._tasks_file.read_text(encoding="utf-8"))
            self.tasks = [t for t in data if t.get("durable")]
        except Exception as e:
            print(f"[Cron] 加载任务失败: {e}")

    def _save_durable(self):
        """将持久化任务保存到磁盘。"""
        durable = [t for t in self.tasks if t.get("durable")]
        self._tasks_dir.mkdir(parents=True, exist_ok=True)
        self._tasks_file.write_text(
            json.dumps(durable, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )


# 全局单例
SCHEDULER = CronScheduler()
