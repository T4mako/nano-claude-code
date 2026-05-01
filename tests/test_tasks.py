"""
Task Manager & BackgroundTaskManager & CronScheduler 测试脚本

运行方式：uv run tests/test_tasks.py
"""

import sys
import tempfile
import shutil
import json
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tasks.manager import TaskManager, TaskRecord, TASK_STATUSES, TASK_REMINDER_INTERVAL
from tasks.background import (
    BackgroundTaskManager,
    STATUS_RUNNING,
    STATUS_COMPLETED,
    STATUS_STOPPED,
    STATUS_FAILED,
)
from tasks.scheduler import (
    CronScheduler,
    cron_matches,
    _field_matches,
    AUTO_EXPIRY_DAYS,
)


# ─── helpers ───────────────────────────────────────────────────────────────────

def make_tmp_manager() -> tuple[TaskManager, Path]:
    """创建使用临时目录的 TaskManager，方便测试后清理。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_tasks"
    tm = TaskManager(tasks_dir=tmp_dir)
    return tm, tmp_dir


def cleanup(tmp_dir: Path):
    shutil.rmtree(tmp_dir, ignore_errors=True)


# ─── tests ─────────────────────────────────────────────────────────────────────

def test_create_and_get():
    """create 后 get 能读到任务，字段正确。"""
    tm, tmp = make_tmp_manager()
    try:
        raw = tm.create("实现登录", "用 JWT 做认证")
        rec = json.loads(raw)
        assert rec["id"] == 1
        assert rec["subject"] == "实现登录"
        assert rec["description"] == "用 JWT 做认证"
        assert rec["status"] == "pending"
        assert rec["blockedBy"] == []
        assert rec["blocks"] == []
        assert rec["owner"] == ""

        raw2 = tm.get(1)
        assert raw == raw2
        print("  PASS test_create_and_get")
    finally:
        cleanup(tmp)


def test_create_auto_increment_id():
    """连续创建 id 自增。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.create("任务二")
        tm.create("任务三")
        r1 = json.loads(tm.get(1))
        r2 = json.loads(tm.get(2))
        r3 = json.loads(tm.get(3))
        assert r1["id"] == 1 and r2["id"] == 2 and r3["id"] == 3
        print("  PASS test_create_auto_increment_id")
    finally:
        cleanup(tmp)


def test_create_empty_subject_raises():
    """空 subject 应抛异常。"""
    tm, tmp = make_tmp_manager()
    try:
        raised = False
        try:
            tm.create("")
        except ValueError:
            raised = True
        assert raised, "expected ValueError for empty subject"
        print("  PASS test_create_empty_subject_raises")
    finally:
        cleanup(tmp)


def test_get_nonexistent_raises():
    """获取不存在的任务应抛异常。"""
    tm, tmp = make_tmp_manager()
    try:
        raised = False
        try:
            tm.get(999)
        except ValueError:
            raised = True
        assert raised, "expected ValueError for missing task"
        print("  PASS test_get_nonexistent_raises")
    finally:
        cleanup(tmp)


def test_update_status():
    """更新状态后持久化正确。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.update(1, status="in_progress")
        rec = json.loads(tm.get(1))
        assert rec["status"] == "in_progress"

        tm.update(1, status="completed")
        rec = json.loads(tm.get(1))
        assert rec["status"] == "completed"
        print("  PASS test_update_status")
    finally:
        cleanup(tmp)


def test_update_invalid_status_raises():
    """无效状态应抛异常。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        raised = False
        try:
            tm.update(1, status="bogus")
        except ValueError:
            raised = True
        assert raised, "expected ValueError for invalid status"
        print("  PASS test_update_invalid_status_raises")
    finally:
        cleanup(tmp)


def test_update_owner():
    """更新 owner 后持久化正确。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.update(1, owner="alice")
        rec = json.loads(tm.get(1))
        assert rec["owner"] == "alice"
        print("  PASS test_update_owner")
    finally:
        cleanup(tmp)


def test_update_subject_and_description():
    """更新 subject 和 description。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("旧标题", "旧描述")
        tm.update(1, subject="新标题", description="新描述")
        rec = json.loads(tm.get(1))
        assert rec["subject"] == "新标题"
        assert rec["description"] == "新描述"
        print("  PASS test_update_subject_and_description")
    finally:
        cleanup(tmp)


def test_add_blocked_by():
    """addBlockedBy 正确更新 blockedBy 列表。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.create("任务二")
        tm.update(2, add_blocked_by=[1])
        rec = json.loads(tm.get(2))
        assert rec["blockedBy"] == [1]
        print("  PASS test_add_blocked_by")
    finally:
        cleanup(tmp)


def test_add_blocks_bidirectional():
    """addBlocks 双向更新：本任务的 blocks 和被阻塞任务的 blockedBy。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.create("任务二")
        tm.create("任务三")
        tm.update(1, add_blocks=[2, 3])

        r1 = json.loads(tm.get(1))
        assert sorted(r1["blocks"]) == [2, 3]

        r2 = json.loads(tm.get(2))
        assert r2["blockedBy"] == [1]

        r3 = json.loads(tm.get(3))
        assert r3["blockedBy"] == [1]
        print("  PASS test_add_blocks_bidirectional")
    finally:
        cleanup(tmp)


def test_complete_clears_dependency():
    """完成任务后自动从其他任务的 blockedBy 中清除。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.create("任务二")
        tm.create("任务三")
        tm.update(1, add_blocks=[2, 3])
        tm.update(2, add_blocked_by=[1])
        tm.update(3, add_blocked_by=[1])

        # 完成任务一
        tm.update(1, status="completed")

        r2 = json.loads(tm.get(2))
        r3 = json.loads(tm.get(3))
        assert 1 not in r2["blockedBy"]
        assert 1 not in r3["blockedBy"]
        print("  PASS test_complete_clears_dependency")
    finally:
        cleanup(tmp)


def test_list_all():
    """list_all 返回正确的 checklist 文本。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.create("任务二")
        tm.update(1, status="in_progress")
        tm.update(2, add_blocked_by=[1])

        output = tm.list_all()
        assert "[>]" in output and "#1" in output and "任务一" in output
        assert "[ ]" in output and "#2" in output and "任务二" in output
        assert "blocked by:" in output
        assert "1 in progress" in output
        assert "1 pending" in output
        print("  PASS test_list_all")
    finally:
        cleanup(tmp)


def test_list_all_empty():
    """无任务时返回 No tasks."""
    tm, tmp = make_tmp_manager()
    try:
        assert tm.list_all() == "No tasks."
        print("  PASS test_list_all_empty")
    finally:
        cleanup(tmp)


def test_list_all_hides_deleted():
    """已删除的任务不出现在 list_all 中。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.create("任务二")
        tm.update(1, status="deleted")

        output = tm.list_all()
        assert "任务一" not in output
        assert "任务二" in output
        print("  PASS test_list_all_hides_deleted")
    finally:
        cleanup(tmp)


def test_task_record_roundtrip():
    """TaskRecord 的 to_dict / from_dict 往返一致。"""
    rec = TaskRecord(
        id=1, subject="test", description="desc",
        status="in_progress", blocked_by=[2], blocks=[3], owner="bob",
    )
    d = rec.to_dict()
    rec2 = TaskRecord.from_dict(d)
    assert rec2.id == rec.id
    assert rec2.subject == rec.subject
    assert rec2.description == rec.description
    assert rec2.status == rec.status
    assert rec2.blocked_by == rec.blocked_by
    assert rec2.blocks == rec.blocks
    assert rec2.owner == rec.owner
    print("  PASS test_task_record_roundtrip")


def test_persistence_across_instances():
    """新 TaskManager 实例能读到前一个实例创建的任务（持久化验证）。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_persist"
    try:
        tm1 = TaskManager(tasks_dir=tmp_dir)
        tm1.create("持久任务", "跨实例存活")
        tm1.update(1, status="in_progress")

        # 新实例
        tm2 = TaskManager(tasks_dir=tmp_dir)
        raw = tm2.get(1)
        rec = json.loads(raw)
        assert rec["subject"] == "持久任务"
        assert rec["status"] == "in_progress"
        assert rec["description"] == "跨实例存活"
        print("  PASS test_persistence_across_instances")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_dependency_chain():
    """完整依赖链：1 -> 2 -> 3，逐个完成后解锁。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        tm.create("任务二")
        tm.create("任务三")
        tm.update(1, add_blocks=[2])
        tm.update(2, add_blocks=[3])

        r2 = json.loads(tm.get(2))
        r3 = json.loads(tm.get(3))
        assert r2["blockedBy"] == [1]
        assert r3["blockedBy"] == [2]

        # 完成 1 → 2 解锁
        tm.update(1, status="completed")
        r2 = json.loads(tm.get(2))
        assert 1 not in r2["blockedBy"]
        # 3 仍然被 2 阻塞
        r3 = json.loads(tm.get(3))
        assert 2 in r3["blockedBy"]

        # 完成 2 → 3 解锁
        tm.update(2, status="completed")
        r3 = json.loads(tm.get(3))
        assert 2 not in r3["blockedBy"]
        print("  PASS test_dependency_chain")
    finally:
        cleanup(tmp)


def test_reminder_not_triggered_early():
    """间隔内不触发提醒。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        for _ in range(TASK_REMINDER_INTERVAL - 1):
            tm.note_turn_without_use()
        assert tm.reminder() is None
        print("  PASS test_reminder_not_triggered_early")
    finally:
        cleanup(tmp)


def test_reminder_triggered_at_interval():
    """达到间隔时触发提醒并重置计数器。"""
    tm, tmp = make_tmp_manager()
    try:
        tm.create("任务一")
        for _ in range(TASK_REMINDER_INTERVAL):
            tm.note_turn_without_use()
        msg = tm.reminder()
        assert msg is not None
        assert "task_list" in msg
        # 触发后计数器已重置，再次调用应返回 None
        assert tm.reminder() is None
        print("  PASS test_reminder_triggered_at_interval")
    finally:
        cleanup(tmp)


def test_note_task_used_resets_counter():
    """使用 task 工具后计数器归零。"""
    tm, tmp = make_tmp_manager()
    try:
        for _ in range(TASK_REMINDER_INTERVAL - 1):
            tm.note_turn_without_use()
        tm.note_task_used()
        # 计数器已归零，再走不满一个间隔不应提醒
        for _ in range(TASK_REMINDER_INTERVAL - 1):
            tm.note_turn_without_use()
        assert tm.reminder() is None
        print("  PASS test_note_task_used_resets_counter")
    finally:
        cleanup(tmp)


# ─── BackgroundTaskManager 测试 ───────────────────────────────────────────────

def _make_bg_manager() -> BackgroundTaskManager:
    """创建使用临时工作目录的 BackgroundTaskManager。"""
    tmp = Path(tempfile.mkdtemp()) / "bg_workdir"
    tmp.mkdir(parents=True, exist_ok=True)
    return BackgroundTaskManager(workdir=tmp)


def test_bg_start_and_status():
    """启动后台任务后能通过 status 查询到运行状态。"""
    bg = _make_bg_manager()
    result = json.loads(bg.start("echo hello", description="测试 echo"))
    task_id = result["task_id"]
    assert result["status"] == STATUS_RUNNING
    assert result["pid"] > 0

    # 等待任务完成
    time.sleep(0.5)
    status_result = json.loads(bg.status(task_id))
    assert status_result["status"] == STATUS_COMPLETED
    assert status_result["exit_code"] == 0
    print("  PASS test_bg_start_and_status")


def test_bg_output_completed():
    """已完成的任务能获取输出内容。"""
    bg = _make_bg_manager()
    result = json.loads(bg.start("echo test_output_123"))
    task_id = result["task_id"]

    time.sleep(0.5)
    output_result = json.loads(bg.output(task_id))
    assert output_result["status"] == STATUS_COMPLETED
    assert "test_output_123" in output_result["output"]
    print("  PASS test_bg_output_completed")


def test_bg_output_block():
    """阻塞模式下能等待任务完成并获取输出。"""
    bg = _make_bg_manager()
    # Windows 下用 ping 模拟延迟；Unix 下用 sleep
    result = json.loads(bg.start("echo blocking_test"))
    task_id = result["task_id"]

    output_result = json.loads(bg.output(task_id, block=True, timeout=5))
    assert output_result["status"] == STATUS_COMPLETED
    assert "blocking_test" in output_result["output"]
    print("  PASS test_bg_output_block")


def test_bg_stop():
    """停止正在运行的任务。"""
    bg = _make_bg_manager()
    # 用 ping 命令模拟长运行任务
    result = json.loads(bg.start("ping localhost -n 60", description="长任务"))
    task_id = result["task_id"]
    assert result["status"] == STATUS_RUNNING

    # 短暂等待确认进程已启动
    time.sleep(0.3)
    stop_result = json.loads(bg.stop(task_id))
    assert "已停止" in stop_result.get("message", "")

    # 验证状态已更新
    status_result = json.loads(bg.status(task_id))
    assert status_result["status"] == STATUS_STOPPED
    print("  PASS test_bg_stop")


def test_bg_stop_already_finished():
    """停止已经结束的任务应返回提示信息。"""
    bg = _make_bg_manager()
    result = json.loads(bg.start("echo done"))
    task_id = result["task_id"]
    time.sleep(0.5)

    stop_result = json.loads(bg.stop(task_id))
    assert "已经结束" in stop_result.get("message", "")
    print("  PASS test_bg_stop_already_finished")


def test_bg_stop_nonexistent():
    """停止不存在的任务应返回错误。"""
    bg = _make_bg_manager()
    stop_result = json.loads(bg.stop(999))
    assert "不存在" in stop_result.get("error", "")
    print("  PASS test_bg_stop_nonexistent")


def test_bg_output_nonexistent():
    """获取不存在任务的输出应返回错误。"""
    bg = _make_bg_manager()
    output_result = json.loads(bg.output(999))
    assert "不存在" in output_result.get("error", "")
    print("  PASS test_bg_output_nonexistent")


def test_bg_status_nonexistent():
    """查询不存在任务的状态应返回错误。"""
    bg = _make_bg_manager()
    status_result = json.loads(bg.status(999))
    assert "不存在" in status_result.get("error", "")
    print("  PASS test_bg_status_nonexistent")


def test_bg_list():
    """list_all 能列出所有任务。"""
    bg = _make_bg_manager()
    bg.start("echo one", description="第一个")
    bg.start("echo two", description="第二个")
    time.sleep(0.5)

    listing = bg.list_all()
    assert "echo one" in listing
    assert "echo two" in listing
    assert "第一个" in listing
    assert "第二个" in listing
    print("  PASS test_bg_list")


def test_bg_list_empty():
    """没有后台任务时 list_all 返回提示。"""
    bg = _make_bg_manager()
    assert "没有后台任务" in bg.list_all()
    print("  PASS test_bg_list_empty")


def test_bg_multiple_tasks():
    """多个后台任务并行运行，各自独立。"""
    bg = _make_bg_manager()
    r1 = json.loads(bg.start("echo aaa"))
    r2 = json.loads(bg.start("echo bbb"))
    r3 = json.loads(bg.start("echo ccc"))

    assert r1["task_id"] != r2["task_id"] != r3["task_id"]

    time.sleep(0.5)

    o1 = json.loads(bg.output(r1["task_id"]))
    o2 = json.loads(bg.output(r2["task_id"]))
    o3 = json.loads(bg.output(r3["task_id"]))

    assert "aaa" in o1["output"]
    assert "bbb" in o2["output"]
    assert "ccc" in o3["output"]
    print("  PASS test_bg_multiple_tasks")


def test_bg_task_with_timeout():
    """超时的任务会被停止。"""
    bg = _make_bg_manager()
    # ping 60 次会远超 1 秒
    result = json.loads(bg.start("ping localhost -n 60", timeout=1))
    task_id = result["task_id"]

    # 等待超时触发
    time.sleep(2)
    status_result = json.loads(bg.status(task_id))
    assert status_result["status"] == STATUS_STOPPED
    print("  PASS test_bg_task_with_timeout")


def test_bg_failed_task():
    """执行失败的命令状态为 failed。"""
    bg = _make_bg_manager()
    # 执行一个不存在的命令
    result = json.loads(bg.start("this_command_definitely_does_not_exist_12345"))
    task_id = result["task_id"]

    time.sleep(0.5)
    status_result = json.loads(bg.status(task_id))
    assert status_result["status"] == STATUS_FAILED
    assert status_result["exit_code"] != 0
    print("  PASS test_bg_failed_task")


def test_bg_output_elapsed_time():
    """输出结果中包含耗时信息。"""
    bg = _make_bg_manager()
    result = json.loads(bg.start("echo time_test"))
    task_id = result["task_id"]
    time.sleep(0.5)

    output_result = json.loads(bg.output(task_id))
    assert "elapsed_seconds" in output_result
    assert output_result["elapsed_seconds"] >= 0
    print("  PASS test_bg_output_elapsed_time")


# ─── Cron 表达式解析测试 ─────────────────────────────────────────────────────

def test_cron_matches_every_minute():
    """* * * * * 应匹配任意时间。"""
    assert cron_matches("* * * * *", datetime(2026, 5, 1, 14, 30))
    assert cron_matches("* * * * *", datetime(2026, 1, 1, 0, 0))
    print("  PASS test_cron_matches_every_minute")


def test_cron_matches_exact_time():
    """精确时间匹配。"""
    # 14:30
    assert cron_matches("30 14 * * *", datetime(2026, 5, 1, 14, 30))
    assert not cron_matches("30 14 * * *", datetime(2026, 5, 1, 14, 31))
    assert not cron_matches("30 14 * * *", datetime(2026, 5, 1, 15, 30))
    print("  PASS test_cron_matches_exact_time")


def test_cron_matches_step():
    """*/N 步进匹配。"""
    # 每 5 分钟
    assert cron_matches("*/5 * * * *", datetime(2026, 5, 1, 14, 0))
    assert cron_matches("*/5 * * * *", datetime(2026, 5, 1, 14, 15))
    assert cron_matches("*/5 * * * *", datetime(2026, 5, 1, 14, 55))
    assert not cron_matches("*/5 * * * *", datetime(2026, 5, 1, 14, 1))
    assert not cron_matches("*/5 * * * *", datetime(2026, 5, 1, 14, 13))
    print("  PASS test_cron_matches_step")


def test_cron_matches_range():
    """N-M 范围匹配。"""
    # 工作日 9-17 点
    assert cron_matches("0 9-17 * * 1-5", datetime(2026, 5, 1, 9, 0))   # 周五 9:00
    assert cron_matches("0 9-17 * * 1-5", datetime(2026, 5, 1, 17, 0))  # 周五 17:00
    assert not cron_matches("0 9-17 * * 1-5", datetime(2026, 5, 1, 8, 0))   # 8:00 不在范围内
    # 周末不匹配 (周六 weekday=5, cron_dow=6; 周日 weekday=6, cron_dow=0)
    # 2026-05-02 是周六
    assert not cron_matches("0 9-17 * * 1-5", datetime(2026, 5, 2, 10, 0))
    print("  PASS test_cron_matches_range")


def test_cron_matches_list():
    """N,M 列表匹配。"""
    # 周一和周五
    # 2026-05-01 是周五 (weekday=4, cron_dow=5)
    assert cron_matches("0 9 * * 1,5", datetime(2026, 5, 4, 9, 0))   # 周一
    assert cron_matches("0 9 * * 1,5", datetime(2026, 5, 1, 9, 0))   # 周五
    assert not cron_matches("0 9 * * 1,5", datetime(2026, 5, 5, 9, 0))  # 周二
    print("  PASS test_cron_matches_list")


def test_cron_matches_invalid_expr():
    """无效表达式不匹配。"""
    assert not cron_matches("", datetime.now())
    assert not cron_matches("only two", datetime.now())
    assert not cron_matches("1 2 3", datetime.now())
    print("  PASS test_cron_matches_invalid_expr")


def test_cron_matches_dow():
    """day-of-week 字段匹配。"""
    # 2026-05-04 是周一 (weekday=0, cron_dow=1)
    assert cron_matches("0 9 * * 1", datetime(2026, 5, 4, 9, 0))    # 周一
    assert not cron_matches("0 9 * * 1", datetime(2026, 5, 5, 9, 0))  # 周二
    # 2026-05-03 是周日 (weekday=6, cron_dow=0)
    assert cron_matches("0 9 * * 0", datetime(2026, 5, 3, 9, 0))    # 周日
    print("  PASS test_cron_matches_dow")


def test_field_matches_step_with_range():
    """字段步进+范围组合。"""
    # 0-30/10: 0, 10, 20, 30
    assert _field_matches("0-30/10", 0, 0, 59)
    assert _field_matches("0-30/10", 10, 0, 59)
    assert _field_matches("0-30/10", 20, 0, 59)
    assert _field_matches("0-30/10", 30, 0, 59)
    assert not _field_matches("0-30/10", 5, 0, 59)
    assert not _field_matches("0-30/10", 35, 0, 59)
    print("  PASS test_field_matches_step_with_range")


# ─── CronScheduler 测试 ──────────────────────────────────────────────────────

def _make_scheduler() -> tuple[CronScheduler, Path]:
    """创建使用临时目录的 CronScheduler。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_cron"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    scheduler = CronScheduler(tasks_dir=tmp_dir)
    return scheduler, tmp_dir


def test_cron_create_session_only():
    """创建会话级单次任务。"""
    s, tmp = _make_scheduler()
    try:
        result = json.loads(s.create("* * * * *", "测试任务", recurring=False))
        assert result["mode"] == "one-shot"
        assert result["storage"] == "session-only"
        assert result["cron"] == "* * * * *"
        assert result["prompt"] == "测试任务"
        assert len(result["id"]) == 8
        print("  PASS test_cron_create_session_only")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_create_recurring():
    """创建重复定时任务。"""
    s, tmp = _make_scheduler()
    try:
        result = json.loads(s.create("*/5 * * * *", "每5分钟", recurring=True))
        assert result["mode"] == "recurring"
        assert len(s.tasks) == 1
        assert s.tasks[0]["recurring"] is True
        print("  PASS test_cron_create_recurring")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_create_durable():
    """持久化任务会写入磁盘。"""
    s, tmp = _make_scheduler()
    try:
        s.create("0 9 * * *", "每天9点", durable=True)
        # 检查文件是否创建
        tasks_file = tmp / "scheduled_tasks.json"
        assert tasks_file.exists()
        data = json.loads(tasks_file.read_text(encoding="utf-8"))
        assert len(data) == 1
        assert data[0]["prompt"] == "每天9点"
        assert data[0]["durable"] is True
        print("  PASS test_cron_create_durable")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_delete():
    """删除定时任务。"""
    s, tmp = _make_scheduler()
    try:
        result = json.loads(s.create("* * * * *", "任务一"))
        task_id = result["id"]
        assert len(s.tasks) == 1

        delete_result = json.loads(s.delete(task_id))
        assert "已删除" in delete_result["message"]
        assert len(s.tasks) == 0
        print("  PASS test_cron_delete")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_delete_nonexistent():
    """删除不存在的任务。"""
    s, tmp = _make_scheduler()
    try:
        result = json.loads(s.delete("nonexist"))
        assert "不存在" in result["error"]
        print("  PASS test_cron_delete_nonexistent")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_list():
    """列出所有定时任务。"""
    s, tmp = _make_scheduler()
    try:
        s.create("* * * * *", "任务一")
        s.create("*/5 * * * *", "任务二")
        listing = s.list_tasks()
        assert "任务一" in listing
        assert "任务二" in listing
        print("  PASS test_cron_list")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_list_empty():
    """无定时任务时返回提示。"""
    s, tmp = _make_scheduler()
    try:
        assert "没有定时任务" in s.list_tasks()
        print("  PASS test_cron_list_empty")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_notification_queue():
    """手动入队通知能被 drain。"""
    s, tmp = _make_scheduler()
    try:
        s.queue.put("[测试通知]: hello")
        s.queue.put("[测试通知]: world")
        notes = s.drain_notifications()
        assert len(notes) == 2
        assert "hello" in notes[0]
        assert "world" in notes[1]
        # 再次 drain 应为空
        assert s.drain_notifications() == []
        print("  PASS test_cron_notification_queue")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_persistence_load():
    """新实例能加载前一个实例创建的持久化任务。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_persist_cron"
    try:
        s1 = CronScheduler(tasks_dir=tmp_dir)
        s1.create("0 9 * * *", "持久任务", durable=True)
        s1.create("* * * * *", "非持久任务", durable=False)

        # 新实例应只加载 durable 任务
        s2 = CronScheduler(tasks_dir=tmp_dir)
        s2._load_durable()
        assert len(s2.tasks) == 1
        assert s2.tasks[0]["prompt"] == "持久任务"
        assert s2.tasks[0]["durable"] is True
        print("  PASS test_cron_persistence_load")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_cron_multiple_tasks():
    """多个定时任务独立管理。"""
    s, tmp = _make_scheduler()
    try:
        r1 = json.loads(s.create("* * * * *", "任务A"))
        r2 = json.loads(s.create("*/5 * * * *", "任务B"))
        r3 = json.loads(s.create("0 9 * * *", "任务C"))
        assert len(s.tasks) == 3
        assert r1["id"] != r2["id"] != r3["id"]

        # 删除中间一个
        s.delete(r2["id"])
        assert len(s.tasks) == 2
        prompts = [t["prompt"] for t in s.tasks]
        assert "任务A" in prompts
        assert "任务C" in prompts
        assert "任务B" not in prompts
        print("  PASS test_cron_multiple_tasks")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_fires_on_match():
    """调度器在 cron 匹配时将通知入队。"""
    s, tmp = _make_scheduler()
    try:
        # 创建一个每分钟都触发的任务
        s.create("* * * * *", "触发测试", recurring=True)

        # 模拟检查当前时间
        now = datetime.now()
        s._check_tasks(now)

        notes = s.drain_notifications()
        assert len(notes) == 1
        assert "触发测试" in notes[0]
        print("  PASS test_cron_fires_on_match")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_one_shot_auto_remove():
    """单次任务触发后自动移除。"""
    s, tmp = _make_scheduler()
    try:
        s.create("* * * * *", "单次任务", recurring=False)
        assert len(s.tasks) == 1

        # 触发
        now = datetime.now()
        s._check_tasks(now)

        # 单次任务应被移除
        assert len(s.tasks) == 0

        # 通知应已入队
        notes = s.drain_notifications()
        assert len(notes) == 1
        assert "单次任务" in notes[0]
        print("  PASS test_cron_one_shot_auto_remove")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_no_fire_when_no_match():
    """cron 不匹配时不触发。"""
    s, tmp = _make_scheduler()
    try:
        # 指定一个不会匹配当前时间的表达式
        # 使用当前不可能的时间组合
        now = datetime.now()
        impossible_hour = (now.hour + 12) % 24
        s.create(f"0 {impossible_hour} 31 2 *", "不会触发", recurring=True)

        s._check_tasks(now)
        notes = s.drain_notifications()
        assert len(notes) == 0
        print("  PASS test_cron_no_fire_when_no_match")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_jitter_computation():
    """整点/半点的 cron 应计算抖动偏移。"""
    s, tmp = _make_scheduler()
    try:
        # :00 和 :30 应有抖动
        j0 = s._compute_jitter("0 * * * *")
        j30 = s._compute_jitter("30 * * * *")
        assert 1 <= j0 <= 4
        assert 1 <= j30 <= 4

        # 其他分钟不应有抖动
        j15 = s._compute_jitter("15 * * * *")
        j45 = s._compute_jitter("45 * * * *")
        assert j15 == 0
        assert j45 == 0
        print("  PASS test_cron_jitter_computation")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_durable_save_load_roundtrip():
    """持久化任务的保存和加载往返一致。"""
    s, tmp = _make_scheduler()
    try:
        s.create("0 9 * * *", "早报", recurring=True, durable=True)
        s.create("*/10 * * * *", "检查", recurring=True, durable=True)

        # 重新加载
        s2 = CronScheduler(tasks_dir=tmp)
        s2._load_durable()
        assert len(s2.tasks) == 2
        prompts = {t["prompt"] for t in s2.tasks}
        assert prompts == {"早报", "检查"}
        for t in s2.tasks:
            assert t["durable"] is True
            assert t["recurring"] is True
        print("  PASS test_cron_durable_save_load_roundtrip")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_cron_detect_missed_tasks():
    """检测错过的定时任务。"""
    s, tmp = _make_scheduler()
    try:
        s.create("* * * * *", "应该触发", recurring=True, durable=True)
        # 模拟：任务上次在 2 分钟前触发
        s.tasks[0]["last_fired"] = time.time() - 120

        missed = s.detect_missed_tasks()
        # * * * * * 每分钟都匹配，2 分钟的窗口内必然有遗漏
        assert len(missed) >= 1
        assert missed[0]["prompt"] == "应该触发"
        print("  PASS test_cron_detect_missed_tasks")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ─── runner ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Running task tests...\n")

    # TaskManager 测试
    print("[TaskManager]")
    test_create_and_get()
    test_create_auto_increment_id()
    test_create_empty_subject_raises()
    test_get_nonexistent_raises()
    test_update_status()
    test_update_invalid_status_raises()
    test_update_owner()
    test_update_subject_and_description()
    test_add_blocked_by()
    test_add_blocks_bidirectional()
    test_complete_clears_dependency()
    test_list_all()
    test_list_all_empty()
    test_list_all_hides_deleted()
    test_task_record_roundtrip()
    test_persistence_across_instances()
    test_dependency_chain()
    test_reminder_not_triggered_early()
    test_reminder_triggered_at_interval()
    test_note_task_used_resets_counter()

    # BackgroundTaskManager 测试
    print("\n[BackgroundTaskManager]")
    test_bg_start_and_status()
    test_bg_output_completed()
    test_bg_output_block()
    test_bg_stop()
    test_bg_stop_already_finished()
    test_bg_stop_nonexistent()
    test_bg_output_nonexistent()
    test_bg_status_nonexistent()
    test_bg_list()
    test_bg_list_empty()
    test_bg_multiple_tasks()
    test_bg_task_with_timeout()
    test_bg_failed_task()
    test_bg_output_elapsed_time()

    # Cron 表达式解析测试
    print("\n[Cron 表达式解析]")
    test_cron_matches_every_minute()
    test_cron_matches_exact_time()
    test_cron_matches_step()
    test_cron_matches_range()
    test_cron_matches_list()
    test_cron_matches_invalid_expr()
    test_cron_matches_dow()
    test_field_matches_step_with_range()

    # CronScheduler 测试
    print("\n[CronScheduler]")
    test_cron_create_session_only()
    test_cron_create_recurring()
    test_cron_create_durable()
    test_cron_delete()
    test_cron_delete_nonexistent()
    test_cron_list()
    test_cron_list_empty()
    test_cron_notification_queue()
    test_cron_persistence_load()
    test_cron_multiple_tasks()
    test_cron_fires_on_match()
    test_cron_one_shot_auto_remove()
    test_cron_no_fire_when_no_match()
    test_cron_jitter_computation()
    test_cron_durable_save_load_roundtrip()
    test_cron_detect_missed_tasks()

    print("\nAll tests passed.")
