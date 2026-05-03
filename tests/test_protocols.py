"""
Team Protocols 测试脚本

测试 RequestStore、关闭协议和计划审批协议的核心功能。
运行方式：uv run tests/test_protocols.py
"""

import sys
import json
import tempfile
import shutil
import time
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from agents.message_bus import MessageBus
from agents.protocols import (
    RequestStore,
    create_shutdown_request,
    handle_shutdown_response,
    create_plan_approval,
    handle_plan_review,
    check_request_status,
    list_requests,
    REQUEST_PENDING,
    REQUEST_APPROVED,
    REQUEST_REJECTED,
    KIND_SHUTDOWN,
    KIND_PLAN_APPROVAL,
)


# ─── helpers ──────────────────────────────────────────────────────────────────

def make_tmp_env() -> tuple[RequestStore, MessageBus, Path]:
    """创建临时的 RequestStore 和 MessageBus。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_proto"
    requests_dir = tmp_dir / "requests"
    inbox_dir = tmp_dir / "inbox"
    store = RequestStore(requests_dir)
    bus = MessageBus(inbox_dir)
    return store, bus, tmp_dir


def cleanup(tmp_dir: Path):
    shutil.rmtree(tmp_dir, ignore_errors=True)


# ─── RequestStore 测试 ───────────────────────────────────────────────────────

def test_store_create_and_get():
    """创建请求后能读取到。"""
    store, bus, tmp = make_tmp_env()
    try:
        record = store.create({
            "request_id": "abc123",
            "kind": "shutdown",
            "from": "lead",
            "to": "alice",
            "status": REQUEST_PENDING,
        })
        assert record["request_id"] == "abc123"

        got = store.get("abc123")
        assert got is not None
        assert got["kind"] == "shutdown"
        assert got["status"] == REQUEST_PENDING
        print("  PASS test_store_create_and_get")
    finally:
        cleanup(tmp)


def test_store_get_nonexistent():
    """获取不存在的请求返回 None。"""
    store, _, tmp = make_tmp_env()
    try:
        assert store.get("nonexist") is None
        print("  PASS test_store_get_nonexistent")
    finally:
        cleanup(tmp)


def test_store_update():
    """更新请求字段。"""
    store, _, tmp = make_tmp_env()
    try:
        store.create({
            "request_id": "req1",
            "kind": "shutdown",
            "status": REQUEST_PENDING,
        })

        updated = store.update("req1", status=REQUEST_APPROVED, resolved_by="alice")
        assert updated["status"] == REQUEST_APPROVED
        assert updated["resolved_by"] == "alice"
        assert "updated_at" in updated

        # 重新读取验证持久化
        got = store.get("req1")
        assert got["status"] == REQUEST_APPROVED
        print("  PASS test_store_update")
    finally:
        cleanup(tmp)


def test_store_update_nonexistent():
    """更新不存在的请求返回 None。"""
    store, _, tmp = make_tmp_env()
    try:
        result = store.update("nope", status=REQUEST_APPROVED)
        assert result is None
        print("  PASS test_store_update_nonexistent")
    finally:
        cleanup(tmp)


def test_store_list_all():
    """列出所有请求。"""
    store, _, tmp = make_tmp_env()
    try:
        store.create({"request_id": "r1", "kind": "shutdown", "status": REQUEST_PENDING})
        store.create({"request_id": "r2", "kind": "plan_approval", "status": REQUEST_APPROVED})
        store.create({"request_id": "r3", "kind": "shutdown", "status": REQUEST_REJECTED})

        all_reqs = store.list_all()
        assert len(all_reqs) == 3

        pending = store.list_all(status=REQUEST_PENDING)
        assert len(pending) == 1
        assert pending[0]["request_id"] == "r1"

        approved = store.list_all(status=REQUEST_APPROVED)
        assert len(approved) == 1
        print("  PASS test_store_list_all")
    finally:
        cleanup(tmp)


def test_store_persistence():
    """新实例能读取前一个实例的记录。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_persist_store"
    try:
        s1 = RequestStore(tmp_dir / "requests")
        s1.create({"request_id": "p1", "kind": "shutdown", "status": REQUEST_PENDING})

        s2 = RequestStore(tmp_dir / "requests")
        got = s2.get("p1")
        assert got is not None
        assert got["request_id"] == "p1"
        print("  PASS test_store_persistence")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_store_generate_id():
    """生成的 ID 长度为 8 且不重复。"""
    store, _, tmp = make_tmp_env()
    try:
        ids = {store.generate_id() for _ in range(100)}
        assert len(ids) == 100  # 全部唯一
        assert all(len(i) == 8 for i in ids)
        print("  PASS test_store_generate_id")
    finally:
        cleanup(tmp)


def test_store_concurrent_access():
    """并发读写不丢数据。"""
    store, _, tmp = make_tmp_env()
    try:
        errors = []

        def create_req(i):
            try:
                store.create({"request_id": f"r{i}", "kind": "shutdown", "status": REQUEST_PENDING})
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=create_req, args=(i,)) for i in range(50)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0
        all_reqs = store.list_all()
        assert len(all_reqs) == 50
        print("  PASS test_store_concurrent_access")
    finally:
        cleanup(tmp)


# ─── 关闭协议测试 ─────────────────────────────────────────────────────────────

def test_shutdown_request_creates_record():
    """创建关闭请求会生成 pending 记录并发送消息。"""
    store, bus, tmp = make_tmp_env()
    try:
        result = json.loads(create_shutdown_request(store, bus, "alice"))
        assert result["status"] == REQUEST_PENDING
        assert "request_id" in result
        req_id = result["request_id"]

        # 验证记录已创建
        record = store.get(req_id)
        assert record is not None
        assert record["kind"] == KIND_SHUTDOWN
        assert record["from"] == "lead"
        assert record["to"] == "alice"

        # 验证消息已发送
        msgs = bus.read_inbox("alice")
        assert len(msgs) == 1
        assert msgs[0]["type"] == "shutdown_request"
        assert msgs[0]["request_id"] == req_id
        print("  PASS test_shutdown_request_creates_record")
    finally:
        cleanup(tmp)


def test_shutdown_response_approve():
    """teammate 批准关闭。"""
    store, bus, tmp = make_tmp_env()
    try:
        # 先创建请求
        result = json.loads(create_shutdown_request(store, bus, "alice"))
        req_id = result["request_id"]

        # teammate 批准
        resp = json.loads(handle_shutdown_response(
            store, bus, "alice", req_id, True, "任务已完成"
        ))
        assert resp["status"] == REQUEST_APPROVED

        # 验证记录已更新
        record = store.get(req_id)
        assert record["status"] == REQUEST_APPROVED
        assert record["resolved_by"] == "alice"

        # 验证 lead 收到响应
        msgs = bus.read_inbox("lead")
        assert len(msgs) == 1
        assert msgs[0]["type"] == "shutdown_response"
        assert msgs[0]["approve"] is True
        print("  PASS test_shutdown_response_approve")
    finally:
        cleanup(tmp)


def test_shutdown_response_reject():
    """teammate 拒绝关闭。"""
    store, bus, tmp = make_tmp_env()
    try:
        result = json.loads(create_shutdown_request(store, bus, "bob"))
        req_id = result["request_id"]

        resp = json.loads(handle_shutdown_response(
            store, bus, "bob", req_id, False, "还有工作未完成"
        ))
        assert resp["status"] == REQUEST_REJECTED

        record = store.get(req_id)
        assert record["status"] == REQUEST_REJECTED

        msgs = bus.read_inbox("lead")
        assert len(msgs) == 1
        assert msgs[0]["approve"] is False
        print("  PASS test_shutdown_response_reject")
    finally:
        cleanup(tmp)


def test_shutdown_response_invalid_id():
    """对不存在的请求回复应返回错误。"""
    store, bus, tmp = make_tmp_env()
    try:
        resp = json.loads(handle_shutdown_response(
            store, bus, "alice", "nonexist", True
        ))
        assert "error" in resp
        print("  PASS test_shutdown_response_invalid_id")
    finally:
        cleanup(tmp)


# ─── 计划审批协议测试 ─────────────────────────────────────────────────────────

def test_plan_approval_creates_record():
    """提交计划会生成 pending 记录并发送消息给 lead。"""
    store, bus, tmp = make_tmp_env()
    try:
        plan_text = "1. 先写数据库模型\n2. 实现 API\n3. 写测试"
        result = json.loads(create_plan_approval(store, bus, "alice", plan_text))
        assert result["status"] == REQUEST_PENDING
        req_id = result["request_id"]

        # 验证记录
        record = store.get(req_id)
        assert record is not None
        assert record["kind"] == KIND_PLAN_APPROVAL
        assert record["from"] == "alice"
        assert record["plan"] == plan_text

        # 验证消息发送给 lead
        msgs = bus.read_inbox("lead")
        assert len(msgs) == 1
        assert msgs[0]["type"] == "plan_approval"
        assert msgs[0]["plan"] == plan_text
        print("  PASS test_plan_approval_creates_record")
    finally:
        cleanup(tmp)


def test_plan_review_approve():
    """lead 批准计划。"""
    store, bus, tmp = make_tmp_env()
    try:
        result = json.loads(create_plan_approval(store, bus, "alice", "我的计划"))
        req_id = result["request_id"]

        resp = json.loads(handle_plan_review(store, bus, req_id, True, "方案很好"))
        assert resp["status"] == REQUEST_APPROVED
        assert resp["teammate"] == "alice"

        # 验证记录已更新
        record = store.get(req_id)
        assert record["status"] == REQUEST_APPROVED
        assert record["reviewed_by"] == "lead"
        assert record["feedback"] == "方案很好"

        # 验证 teammate 收到响应
        msgs = bus.read_inbox("alice")
        assert len(msgs) == 1
        assert msgs[0]["type"] == "plan_approval_response"
        assert msgs[0]["approve"] is True
        assert msgs[0]["feedback"] == "方案很好"
        print("  PASS test_plan_review_approve")
    finally:
        cleanup(tmp)


def test_plan_review_reject():
    """lead 拒绝计划并给出反馈。"""
    store, bus, tmp = make_tmp_env()
    try:
        result = json.loads(create_plan_approval(store, bus, "bob", "简化方案"))
        req_id = result["request_id"]

        resp = json.loads(handle_plan_review(store, bus, req_id, False, "需要更详细的步骤"))
        assert resp["status"] == REQUEST_REJECTED

        record = store.get(req_id)
        assert record["status"] == REQUEST_REJECTED

        msgs = bus.read_inbox("bob")
        assert len(msgs) == 1
        assert msgs[0]["approve"] is False
        assert "更详细" in msgs[0]["feedback"]
        print("  PASS test_plan_review_reject")
    finally:
        cleanup(tmp)


def test_plan_review_invalid_id():
    """审批不存在的计划应返回错误。"""
    store, bus, tmp = make_tmp_env()
    try:
        resp = json.loads(handle_plan_review(store, bus, "nonexist", True))
        assert "error" in resp
        print("  PASS test_plan_review_invalid_id")
    finally:
        cleanup(tmp)


# ─── 查询工具测试 ─────────────────────────────────────────────────────────────

def test_check_request_status():
    """check_request_status 返回正确的请求信息。"""
    store, _, tmp = make_tmp_env()
    try:
        store.create({
            "request_id": "chk1",
            "kind": "shutdown",
            "from": "lead",
            "to": "alice",
            "status": REQUEST_PENDING,
        })

        result = json.loads(check_request_status(store, "chk1"))
        assert result["request_id"] == "chk1"
        assert result["status"] == REQUEST_PENDING

        # 不存在的请求
        result2 = json.loads(check_request_status(store, "nonexist"))
        assert "error" in result2
        print("  PASS test_check_request_status")
    finally:
        cleanup(tmp)


def test_list_requests_readable():
    """list_requests 返回可读文本。"""
    store, _, tmp = make_tmp_env()
    try:
        store.create({
            "request_id": "lr1",
            "kind": KIND_SHUTDOWN,
            "from": "lead",
            "to": "alice",
            "status": REQUEST_PENDING,
        })
        store.create({
            "request_id": "lr2",
            "kind": KIND_PLAN_APPROVAL,
            "from": "bob",
            "to": "lead",
            "status": REQUEST_APPROVED,
            "plan": "实现用户认证模块",
        })

        output = list_requests(store)
        assert "lr1" in output
        assert "lr2" in output
        assert "关闭" in output
        assert "计划审批" in output
        assert "待处理" in output
        assert "已批准" in output
        assert "实现用户认证" in output
        print("  PASS test_list_requests_readable")
    finally:
        cleanup(tmp)


def test_list_requests_empty():
    """无请求时返回提示。"""
    store, _, tmp = make_tmp_env()
    try:
        assert "没有待处理的请求" in list_requests(store)
        print("  PASS test_list_requests_empty")
    finally:
        cleanup(tmp)


# ─── 端到端协议流程测试 ───────────────────────────────────────────────────────

def test_full_shutdown_protocol():
    """完整的关闭协议流程：创建 → 响应 → 状态更新。"""
    store, bus, tmp = make_tmp_env()
    try:
        # Lead 发送关闭请求
        req = json.loads(create_shutdown_request(store, bus, "alice"))
        req_id = req["request_id"]
        assert req["status"] == REQUEST_PENDING

        # Teammate 收到消息
        alice_msgs = bus.read_inbox("alice")
        assert len(alice_msgs) == 1
        assert alice_msgs[0]["type"] == "shutdown_request"
        assert alice_msgs[0]["request_id"] == req_id

        # Teammate 批准关闭
        resp = json.loads(handle_shutdown_response(
            store, bus, "alice", req_id, True, "已完成"
        ))
        assert resp["status"] == REQUEST_APPROVED

        # Lead 收到响应
        lead_msgs = bus.read_inbox("lead")
        assert len(lead_msgs) == 1
        assert lead_msgs[0]["approve"] is True

        # 最终状态
        final = store.get(req_id)
        assert final["status"] == REQUEST_APPROVED
        assert final["resolved_by"] == "alice"
        print("  PASS test_full_shutdown_protocol")
    finally:
        cleanup(tmp)


def test_full_plan_approval_protocol():
    """完整的计划审批流程：提交 → 审批 → 通知。"""
    store, bus, tmp = make_tmp_env()
    try:
        # Teammate 提交计划
        sub = json.loads(create_plan_approval(
            store, bus, "bob", "实现步骤：\n1. 设计接口\n2. 编码\n3. 测试"
        ))
        req_id = sub["request_id"]
        assert sub["status"] == REQUEST_PENDING

        # Lead 收到计划
        lead_msgs = bus.read_inbox("lead")
        assert len(lead_msgs) == 1
        assert lead_msgs[0]["type"] == "plan_approval"
        assert "设计接口" in lead_msgs[0]["plan"]

        # Lead 批准并给反馈
        review = json.loads(handle_plan_review(
            store, bus, req_id, True, "方案可行，请开始"
        ))
        assert review["status"] == REQUEST_APPROVED

        # Teammate 收到审批结果
        bob_msgs = bus.read_inbox("bob")
        assert len(bob_msgs) == 1
        assert bob_msgs[0]["type"] == "plan_approval_response"
        assert bob_msgs[0]["approve"] is True
        assert "可行" in bob_msgs[0]["feedback"]

        # 最终状态
        final = store.get(req_id)
        assert final["status"] == REQUEST_APPROVED
        assert final["reviewed_by"] == "lead"
        print("  PASS test_full_plan_approval_protocol")
    finally:
        cleanup(tmp)


def test_multiple_concurrent_protocols():
    """多个协议请求并行处理。"""
    store, bus, tmp = make_tmp_env()
    try:
        # 同时发起多个请求
        r1 = json.loads(create_shutdown_request(store, bus, "alice"))
        r2 = json.loads(create_plan_approval(store, bus, "bob", "计划A"))
        r3 = json.loads(create_plan_approval(store, bus, "charlie", "计划B"))

        req_ids = {r1["request_id"], r2["request_id"], r3["request_id"]}
        assert len(req_ids) == 3  # ID 唯一

        # 处理所有请求
        handle_shutdown_response(store, bus, "alice", r1["request_id"], True)
        handle_plan_review(store, bus, r2["request_id"], True, "批准A")
        handle_plan_review(store, bus, r3["request_id"], False, "拒绝B")

        # 验证最终状态
        assert store.get(r1["request_id"])["status"] == REQUEST_APPROVED
        assert store.get(r2["request_id"])["status"] == REQUEST_APPROVED
        assert store.get(r3["request_id"])["status"] == REQUEST_REJECTED

        # 验证所有通知都已发送
        # lead 收到：2 个 plan_approval（创建时发送）+ 1 个 shutdown_response
        lead_msgs = bus.read_inbox("lead")
        assert len(lead_msgs) == 3
        # alice 收到 1 个 shutdown_request（创建时发送，未被 drain）
        alice_msgs = bus.read_inbox("alice")
        assert len(alice_msgs) == 1
        assert alice_msgs[0]["type"] == "shutdown_request"
        # bob 和 charlie 各收到 1 个 plan_approval_response
        bob_msgs = bus.read_inbox("bob")
        assert len(bob_msgs) == 1
        assert bob_msgs[0]["type"] == "plan_approval_response"
        charlie_msgs = bus.read_inbox("charlie")
        assert len(charlie_msgs) == 1
        assert charlie_msgs[0]["type"] == "plan_approval_response"
        print("  PASS test_multiple_concurrent_protocols")
    finally:
        cleanup(tmp)


# ─── runner ───────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Running protocol tests...\n")

    # RequestStore 测试
    print("[RequestStore]")
    test_store_create_and_get()
    test_store_get_nonexistent()
    test_store_update()
    test_store_update_nonexistent()
    test_store_list_all()
    test_store_persistence()
    test_store_generate_id()
    test_store_concurrent_access()

    # 关闭协议测试
    print("\n[关闭协议]")
    test_shutdown_request_creates_record()
    test_shutdown_response_approve()
    test_shutdown_response_reject()
    test_shutdown_response_invalid_id()

    # 计划审批协议测试
    print("\n[计划审批协议]")
    test_plan_approval_creates_record()
    test_plan_review_approve()
    test_plan_review_reject()
    test_plan_review_invalid_id()

    # 查询工具测试
    print("\n[查询工具]")
    test_check_request_status()
    test_list_requests_readable()
    test_list_requests_empty()

    # 端到端流程测试
    print("\n[端到端流程]")
    test_full_shutdown_protocol()
    test_full_plan_approval_protocol()
    test_multiple_concurrent_protocols()

    print("\nAll tests passed.")
