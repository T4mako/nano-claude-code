"""
Agent Teams 测试脚本

测试 MessageBus 和 TeammateManager 的核心功能。
运行方式：uv run tests/test_agent_teams.py
"""

import sys
import json
import tempfile
import shutil
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from agents.message_bus import MessageBus, VALID_MSG_TYPES
from agents.teammate_manager import (
    TeammateManager,
    TeammateRecord,
    STATUS_IDLE,
    STATUS_WORKING,
    STATUS_SHUTDOWN,
    MAX_WORK_TURNS,
    TEAMMATE_EXCLUDED_TOOLS,
)


# ─── helpers ──────────────────────────────────────────────────────────────────

def make_tmp_bus() -> tuple[MessageBus, Path]:
    """创建使用临时目录的 MessageBus。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_bus"
    bus = MessageBus(tmp_dir)
    return bus, tmp_dir


def make_tmp_team() -> tuple[TeammateManager, MessageBus, Path]:
    """创建使用临时目录的 TeammateManager。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_team"
    inbox_dir = tmp_dir / "inbox"
    bus = MessageBus(inbox_dir)
    team = TeammateManager(tmp_dir, bus, workdir=tmp_dir)
    return team, bus, tmp_dir


def cleanup(tmp_dir: Path):
    shutil.rmtree(tmp_dir, ignore_errors=True)


# ─── MessageBus 测试 ─────────────────────────────────────────────────────────

def test_bus_send_and_read():
    """发送消息后能读取到，读取后 inbox 被清空。"""
    bus, tmp = make_tmp_bus()
    try:
        bus.send("alice", "bob", "你好", "message")
        bus.send("alice", "bob", "世界", "message")

        msgs = bus.read_inbox("bob")
        assert len(msgs) == 2
        assert msgs[0]["content"] == "你好"
        assert msgs[0]["from"] == "alice"
        assert msgs[0]["to"] == "bob"
        assert msgs[0]["type"] == "message"
        assert "timestamp" in msgs[0]
        assert msgs[1]["content"] == "世界"

        # drain 后再读应为空
        assert bus.read_inbox("bob") == []
        print("  PASS test_bus_send_and_read")
    finally:
        cleanup(tmp)


def test_bus_send_invalid_type():
    """发送无效消息类型应返回错误。"""
    bus, tmp = make_tmp_bus()
    try:
        result = json.loads(bus.send("a", "b", "c", "invalid_type"))
        assert "error" in result
        print("  PASS test_bus_send_invalid_type")
    finally:
        cleanup(tmp)


def test_bus_read_empty_inbox():
    """读取不存在的 inbox 应返回空列表。"""
    bus, tmp = make_tmp_bus()
    try:
        assert bus.read_inbox("nobody") == []
        print("  PASS test_bus_read_empty_inbox")
    finally:
        cleanup(tmp)


def test_bus_peek_inbox():
    """peek 不清空 inbox，read 会清空。"""
    bus, tmp = make_tmp_bus()
    try:
        bus.send("a", "b", "msg1")
        bus.send("a", "b", "msg2")

        peeked = bus.peek_inbox("b")
        assert len(peeked) == 2

        # peek 不清空
        peeked2 = bus.peek_inbox("b")
        assert len(peeked2) == 2

        # read 会清空
        msgs = bus.read_inbox("b")
        assert len(msgs) == 2
        assert bus.peek_inbox("b") == []
        print("  PASS test_bus_peek_inbox")
    finally:
        cleanup(tmp)


def test_bus_broadcast():
    """广播消息给所有人（排除发送者）。"""
    bus, tmp = make_tmp_bus()
    try:
        recipients = ["alice", "bob", "charlie"]
        result = json.loads(bus.broadcast("alice", "大家好", recipients))
        assert result["broadcast"] is True
        assert result["recipients_count"] == 2  # 排除 alice

        # bob 和 charlie 应该收到消息
        bob_msgs = bus.read_inbox("bob")
        assert len(bob_msgs) == 1
        assert bob_msgs[0]["type"] == "broadcast"

        charlie_msgs = bus.read_inbox("charlie")
        assert len(charlie_msgs) == 1

        # alice 不应该收到
        assert bus.read_inbox("alice") == []
        print("  PASS test_bus_broadcast")
    finally:
        cleanup(tmp)


def test_bus_has_messages():
    """has_messages 正确反映 inbox 状态。"""
    bus, tmp = make_tmp_bus()
    try:
        assert bus.has_messages("bob") is False

        bus.send("a", "bob", "hi")
        assert bus.has_messages("bob") is True

        bus.read_inbox("bob")
        assert bus.has_messages("bob") is False
        print("  PASS test_bus_has_messages")
    finally:
        cleanup(tmp)


def test_bus_clear_inbox():
    """clear_inbox 清空 inbox。"""
    bus, tmp = make_tmp_bus()
    try:
        bus.send("a", "b", "msg1")
        bus.send("a", "b", "msg2")
        assert bus.has_messages("b") is True

        bus.clear_inbox("b")
        assert bus.has_messages("b") is False
        assert bus.read_inbox("b") == []
        print("  PASS test_bus_clear_inbox")
    finally:
        cleanup(tmp)


def test_bus_multiple_agents():
    """多个 Agent 的 inbox 互不干扰。"""
    bus, tmp = make_tmp_bus()
    try:
        bus.send("lead", "alice", "任务A")
        bus.send("lead", "bob", "任务B")
        bus.send("lead", "charlie", "任务C")

        alice_msgs = bus.read_inbox("alice")
        assert len(alice_msgs) == 1
        assert alice_msgs[0]["content"] == "任务A"

        bob_msgs = bus.read_inbox("bob")
        assert len(bob_msgs) == 1
        assert bob_msgs[0]["content"] == "任务B"

        charlie_msgs = bus.read_inbox("charlie")
        assert len(charlie_msgs) == 1
        assert charlie_msgs[0]["content"] == "任务C"

        print("  PASS test_bus_multiple_agents")
    finally:
        cleanup(tmp)


def test_bus_extra_fields():
    """extra 参数的字段会被合并到消息中。"""
    bus, tmp = make_tmp_bus()
    try:
        bus.send("a", "b", "test", "task_assignment", extra={"priority": "high"})
        msgs = bus.read_inbox("b")
        assert len(msgs) == 1
        assert msgs[0]["priority"] == "high"
        assert msgs[0]["type"] == "task_assignment"
        print("  PASS test_bus_extra_fields")
    finally:
        cleanup(tmp)


# ─── TeammateRecord 测试 ─────────────────────────────────────────────────────

def test_teammate_record_roundtrip():
    """TeammateRecord 的序列化往返一致。"""
    rec = TeammateRecord(name="alice", role="coder", status=STATUS_WORKING)
    d = rec.to_dict()
    rec2 = TeammateRecord.from_dict(d)
    assert rec2.name == "alice"
    assert rec2.role == "coder"
    assert rec2.status == STATUS_WORKING
    print("  PASS test_teammate_record_roundtrip")


# ─── TeammateManager 测试 ────────────────────────────────────────────────────

def test_team_config_persistence():
    """队伍配置的保存和加载往返一致。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_persist_team"
    try:
        inbox_dir = tmp_dir / "inbox"
        bus = MessageBus(inbox_dir)

        # 创建并保存
        team1 = TeammateManager(tmp_dir, bus, workdir=tmp_dir)
        # 模拟添加成员（不实际 spawn 线程）
        member = TeammateRecord(name="alice", role="coder", status=STATUS_IDLE)
        team1._members.append(member)
        team1._save_config()

        # 新实例加载
        team2 = TeammateManager(tmp_dir, bus, workdir=tmp_dir)
        assert len(team2._members) == 1
        assert team2._members[0].name == "alice"
        assert team2._members[0].role == "coder"
        assert team2._members[0].status == STATUS_IDLE
        print("  PASS test_team_config_persistence")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_team_list_empty():
    """无队友时 list_all 返回提示。"""
    team, bus, tmp = make_tmp_team()
    try:
        assert "没有队友" in team.list_all()
        print("  PASS test_team_list_empty")
    finally:
        cleanup(tmp)


def test_team_list_with_members():
    """有队友时 list_all 显示正确信息。"""
    team, bus, tmp = make_tmp_team()
    try:
        team._members = [
            TeammateRecord(name="alice", role="coder", status=STATUS_IDLE),
            TeammateRecord(name="bob", role="reviewer", status=STATUS_WORKING),
        ]
        listing = team.list_all()
        assert "alice" in listing
        assert "coder" in listing
        assert "bob" in listing
        assert "reviewer" in listing
        print("  PASS test_team_list_with_members")
    finally:
        cleanup(tmp)


def test_team_member_names():
    """member_names 返回所有队友名称。"""
    team, bus, tmp = make_tmp_team()
    try:
        team._members = [
            TeammateRecord(name="alice", role="coder"),
            TeammateRecord(name="bob", role="reviewer"),
        ]
        names = team.member_names()
        assert names == ["alice", "bob"]
        print("  PASS test_team_member_names")
    finally:
        cleanup(tmp)


def test_team_get_member():
    """get_member 返回指定队友信息。"""
    team, bus, tmp = make_tmp_team()
    try:
        team._members = [
            TeammateRecord(name="alice", role="coder", status=STATUS_WORKING),
        ]
        info = team.get_member("alice")
        assert info is not None
        assert info["name"] == "alice"
        assert info["role"] == "coder"
        assert info["status"] == STATUS_WORKING

        assert team.get_member("nobody") is None
        print("  PASS test_team_get_member")
    finally:
        cleanup(tmp)


def test_team_shutdown_nonexistent():
    """关闭不存在的队友应返回错误。"""
    team, bus, tmp = make_tmp_team()
    try:
        result = json.loads(team.shutdown("nobody"))
        assert "不存在" in result.get("error", "")
        print("  PASS test_team_shutdown_nonexistent")
    finally:
        cleanup(tmp)


def test_team_shutdown_sends_message():
    """关闭请求会发送 shutdown_request 到 inbox。"""
    team, bus, tmp = make_tmp_team()
    try:
        team._members = [
            TeammateRecord(name="alice", role="coder", status=STATUS_IDLE),
        ]
        result = json.loads(team.shutdown("alice"))
        assert "已向" in result.get("message", "") and "关闭请求" in result.get("message", "")

        # 检查 alice 的 inbox
        msgs = bus.read_inbox("alice")
        assert len(msgs) == 1
        assert msgs[0]["type"] == "shutdown_request"
        assert msgs[0]["from"] == "lead"
        print("  PASS test_team_shutdown_sends_message")
    finally:
        cleanup(tmp)


def test_team_excluded_tools():
    """Teammate 不能使用被排除的工具。"""
    # 确保关键工具被排除
    assert "sub_agent" in TEAMMATE_EXCLUDED_TOOLS
    assert "spawn_teammate" in TEAMMATE_EXCLUDED_TOOLS
    assert "broadcast" in TEAMMATE_EXCLUDED_TOOLS
    assert "task_create" in TEAMMATE_EXCLUDED_TOOLS
    assert "cron_create" in TEAMMATE_EXCLUDED_TOOLS
    print("  PASS test_team_excluded_tools")


def test_team_multiple_members_config():
    """多个成员的配置保存和加载。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_multi_team"
    try:
        inbox_dir = tmp_dir / "inbox"
        bus = MessageBus(inbox_dir)

        team1 = TeammateManager(tmp_dir, bus, workdir=tmp_dir)
        team1._members = [
            TeammateRecord(name="alice", role="coder", status=STATUS_IDLE),
            TeammateRecord(name="bob", role="reviewer", status=STATUS_WORKING),
            TeammateRecord(name="charlie", role="tester", status=STATUS_SHUTDOWN),
        ]
        team1._save_config()

        team2 = TeammateManager(tmp_dir, bus, workdir=tmp_dir)
        assert len(team2._members) == 3
        names = [m.name for m in team2._members]
        assert "alice" in names
        assert "bob" in names
        assert "charlie" in names

        charlie = team2.get_member("charlie")
        assert charlie["status"] == STATUS_SHUTDOWN
        print("  PASS test_team_multiple_members_config")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


# ─── 集成测试 ─────────────────────────────────────────────────────────────────

def test_bus_team_integration():
    """MessageBus 和 TeammateManager 配合工作。"""
    team, bus, tmp = make_tmp_team()
    try:
        # 模拟：lead 发消息给 teammate，teammate 回复
        bus.send("lead", "alice", "请完成任务X", "task_assignment")
        bus.send("lead", "bob", "请审查代码Y", "task_assignment")

        # alice 读取并回复
        alice_msgs = bus.read_inbox("alice")
        assert len(alice_msgs) == 1
        assert alice_msgs[0]["type"] == "task_assignment"
        bus.send("alice", "lead", "任务X已完成", "task_result")

        # bob 读取并回复
        bob_msgs = bus.read_inbox("bob")
        assert len(bob_msgs) == 1
        bus.send("bob", "lead", "代码Y审查通过", "task_result")

        # lead 读取回复
        lead_msgs = bus.read_inbox("lead")
        assert len(lead_msgs) == 2
        contents = {m["content"] for m in lead_msgs}
        assert "任务X已完成" in contents
        assert "代码Y审查通过" in contents
        print("  PASS test_bus_team_integration")
    finally:
        cleanup(tmp)


def test_bus_concurrent_send():
    """并发发送消息不丢数据。"""
    import threading

    bus, tmp = make_tmp_bus()
    try:
        errors = []

        def send_msg(sender, count):
            try:
                for i in range(count):
                    bus.send(sender, "bob", f"msg_{sender}_{i}")
            except Exception as e:
                errors.append(e)

        threads = [
            threading.Thread(target=send_msg, args=("a", 50)),
            threading.Thread(target=send_msg, args=("b", 50)),
            threading.Thread(target=send_msg, args=("c", 50)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
        msgs = bus.read_inbox("bob")
        assert len(msgs) == 150
        print("  PASS test_bus_concurrent_send")
    finally:
        cleanup(tmp)


# ─── runner ───────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Running agent teams tests...\n")

    # MessageBus 测试
    print("[MessageBus]")
    test_bus_send_and_read()
    test_bus_send_invalid_type()
    test_bus_read_empty_inbox()
    test_bus_peek_inbox()
    test_bus_broadcast()
    test_bus_has_messages()
    test_bus_clear_inbox()
    test_bus_multiple_agents()
    test_bus_extra_fields()

    # TeammateRecord 测试
    print("\n[TeammateRecord]")
    test_teammate_record_roundtrip()

    # TeammateManager 测试
    print("\n[TeammateManager]")
    test_team_config_persistence()
    test_team_list_empty()
    test_team_list_with_members()
    test_team_member_names()
    test_team_get_member()
    test_team_shutdown_nonexistent()
    test_team_shutdown_sends_message()
    test_team_excluded_tools()
    test_team_multiple_members_config()

    # 集成测试
    print("\n[集成测试]")
    test_bus_team_integration()
    test_bus_concurrent_send()

    print("\nAll tests passed.")
