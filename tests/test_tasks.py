"""
Task Manager 测试脚本

运行方式：uv run tests/test_tasks.py
"""

import sys
import tempfile
import shutil
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tasks.manager import TaskManager, TaskRecord, TASK_STATUSES, TASK_REMINDER_INTERVAL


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


# ─── runner ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Running task tests...\n")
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
    print("\nAll tests passed.")
