"""
TeamProtocols -- 团队协议系统。

实现两种结构化握手协议，都使用相同的 request_id 关联模式：
  1. 关闭协议（Shutdown Protocol）
  2. 计划审批协议（Plan Approval Protocol）

协议请求是结构化的工作流对象，不是普通的自由聊天消息。
请求记录持久化到 .team/requests/{request_id}.json。

关闭协议 FSM：pending -> approved | rejected
  Lead                                Teammate
  +---------------------+            +---------------------+
  | shutdown_request     |            |                     |
  | {request_id: abc}    | ---------> | 收到请求             |
  +---------------------+            | 决定: 批准?          |
                                     +---------------------+
                                             |
  +---------------------+            +-------v-------------+
  | 更新状态             | <--------- | shutdown_response   |
  | approved/rejected    |            | {request_id: abc,   |
  +---------------------+            |  approve: true}     |
          |                           +---------------------+
          v
  status -> "shutdown", 线程停止

计划审批协议 FSM：pending -> approved | rejected
  Teammate                          Lead
  +---------------------+          +---------------------+
  | plan_approval        |          |                     |
  | {plan: "..."}        | -------> | 审查计划             |
  +---------------------+          | 批准/拒绝?           |
                                   +---------------------+
                                           |
  +---------------------+          +-------v-------------+
  | 等待响应             | <------- | plan_approval_response|
  | 收到结果后继续工作   |          | {approve: true}     |
  +---------------------+          +---------------------+
"""

import json
import threading
import time
import uuid
from pathlib import Path


# 请求状态
REQUEST_PENDING = "pending"
REQUEST_APPROVED = "approved"
REQUEST_REJECTED = "rejected"

# 请求类型
KIND_SHUTDOWN = "shutdown"
KIND_PLAN_APPROVAL = "plan_approval"


class RequestStore:
    """
    持久化请求记录存储。

    每个协议请求保存为 .team/requests/{request_id}.json，
    支持跨线程的安全读写。
    """

    def __init__(self, requests_dir: Path):
        self.dir = requests_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _path(self, request_id: str) -> Path:
        return self.dir / f"{request_id}.json"

    def create(self, record: dict) -> dict:
        """
        创建请求记录。

        Args:
            record: 请求记录字典，必须包含 request_id

        Returns:
            创建的记录
        """
        request_id = record["request_id"]
        with self._lock:
            self._path(request_id).write_text(
                json.dumps(record, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        return record

    def get(self, request_id: str) -> dict | None:
        """
        获取请求记录。

        Args:
            request_id: 请求 ID

        Returns:
            请求记录字典，不存在则返回 None
        """
        path = self._path(request_id)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None

    def update(self, request_id: str, **changes) -> dict | None:
        """
        更新请求记录。

        Args:
            request_id: 请求 ID
            **changes: 要更新的字段

        Returns:
            更新后的记录，不存在则返回 None
        """
        with self._lock:
            record = self.get(request_id)
            if not record:
                return None
            record.update(changes)
            record["updated_at"] = time.time()
            self._path(request_id).write_text(
                json.dumps(record, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        return record

    def list_all(self, status: str | None = None) -> list[dict]:
        """
        列出所有请求记录。

        Args:
            status: 可选的状态过滤

        Returns:
            请求记录列表
        """
        records = []
        with self._lock:
            for f in sorted(self.dir.glob("*.json")):
                try:
                    data = json.loads(f.read_text(encoding="utf-8"))
                    if status is None or data.get("status") == status:
                        records.append(data)
                except (json.JSONDecodeError, OSError):
                    continue
        return records

    def generate_id(self) -> str:
        """生成新的请求 ID。"""
        return str(uuid.uuid4())[:8]


# ─── 协议处理函数 ────────────────────────────────────────────────────────────

def create_shutdown_request(request_store: RequestStore, bus,
                            teammate: str) -> str:
    """
    创建关闭请求（Lead 端）。

    流程：
    1. 生成 request_id
    2. 在 RequestStore 中创建 pending 记录
    3. 通过 inbox 发送 shutdown_request 给 teammate

    Args:
        request_store: 请求存储实例
        bus: MessageBus 实例
        teammate: 目标 teammate 名称

    Returns:
        操作结果的 JSON 字符串
    """
    request_id = request_store.generate_id()

    request_store.create({
        "request_id": request_id,
        "kind": KIND_SHUTDOWN,
        "from": "lead",
        "to": teammate,
        "status": REQUEST_PENDING,
        "created_at": time.time(),
        "updated_at": time.time(),
    })

    bus.send(
        "lead", teammate,
        "请优雅地结束当前工作并关闭",
        "shutdown_request",
        extra={"request_id": request_id},
    )

    return json.dumps({
        "request_id": request_id,
        "teammate": teammate,
        "status": REQUEST_PENDING,
        "message": f"关闭请求已发送给 '{teammate}'",
    }, ensure_ascii=False)


def handle_shutdown_response(request_store: RequestStore, bus,
                             sender: str, request_id: str,
                             approve: bool, reason: str = "") -> str:
    """
    处理关闭响应（Teammate 端）。

    Teammate 收到 shutdown_request 后，调用此函数回复。

    Args:
        request_store: 请求存储实例
        bus: MessageBus 实例
        sender: 响应者名称
        request_id: 请求 ID
        approve: 是否批准关闭
        reason: 原因说明

    Returns:
        操作结果的 JSON 字符串
    """
    updated = request_store.update(
        request_id,
        status=REQUEST_APPROVED if approve else REQUEST_REJECTED,
        resolved_by=sender,
        resolved_at=time.time(),
        response={"approve": approve, "reason": reason},
    )

    if not updated:
        return json.dumps({
            "error": f"未知的关闭请求: {request_id}",
        }, ensure_ascii=False)

    # 通知 lead
    bus.send(
        sender, "lead", reason,
        "shutdown_response",
        extra={"request_id": request_id, "approve": approve},
    )

    return json.dumps({
        "request_id": request_id,
        "status": REQUEST_APPROVED if approve else REQUEST_REJECTED,
        "message": f"关闭已{'批准' if approve else '拒绝'}",
    }, ensure_ascii=False)


def create_plan_approval(request_store: RequestStore, bus,
                         sender: str, plan: str) -> str:
    """
    提交计划审批请求（Teammate 端）。

    流程：
    1. 生成 request_id
    2. 在 RequestStore 中创建 pending 记录
    3. 通过 inbox 发送 plan_approval 给 lead

    Args:
        request_store: 请求存储实例
        bus: MessageBus 实例
        sender: 提交者名称
        plan: 计划内容

    Returns:
        操作结果的 JSON 字符串（含 request_id，teammate 需等待审批）
    """
    request_id = request_store.generate_id()

    request_store.create({
        "request_id": request_id,
        "kind": KIND_PLAN_APPROVAL,
        "from": sender,
        "to": "lead",
        "status": REQUEST_PENDING,
        "plan": plan,
        "created_at": time.time(),
        "updated_at": time.time(),
    })

    bus.send(
        sender, "lead", plan,
        "plan_approval",
        extra={"request_id": request_id, "plan": plan},
    )

    return json.dumps({
        "request_id": request_id,
        "status": REQUEST_PENDING,
        "message": f"计划已提交，等待 Lead 审批 (request_id={request_id})",
    }, ensure_ascii=False)


def handle_plan_review(request_store: RequestStore, bus,
                       request_id: str, approve: bool,
                       feedback: str = "") -> str:
    """
    审批计划（Lead 端）。

    Args:
        request_store: 请求存储实例
        bus: MessageBus 实例
        request_id: 请求 ID
        approve: 是否批准
        feedback: 反馈说明

    Returns:
        操作结果的 JSON 字符串
    """
    req = request_store.get(request_id)
    if not req:
        return json.dumps({
            "error": f"未知的计划请求: {request_id}",
        }, ensure_ascii=False)

    request_store.update(
        request_id,
        status=REQUEST_APPROVED if approve else REQUEST_REJECTED,
        reviewed_by="lead",
        resolved_at=time.time(),
        feedback=feedback,
    )

    # 通知 teammate
    bus.send(
        "lead", req["from"], feedback,
        "plan_approval_response",
        extra={"request_id": request_id, "approve": approve, "feedback": feedback},
    )

    return json.dumps({
        "request_id": request_id,
        "teammate": req["from"],
        "status": REQUEST_APPROVED if approve else REQUEST_REJECTED,
        "message": f"计划已{'批准' if approve else '拒绝'}",
    }, ensure_ascii=False)


def check_request_status(request_store: RequestStore, request_id: str) -> str:
    """
    查询请求状态。

    Args:
        request_store: 请求存储实例
        request_id: 请求 ID

    Returns:
        请求记录的 JSON 字符串
    """
    record = request_store.get(request_id)
    if not record:
        return json.dumps({"error": f"请求 {request_id} 不存在"}, ensure_ascii=False)
    return json.dumps(record, ensure_ascii=False, indent=2)


def list_requests(request_store: RequestStore, status: str | None = None) -> str:
    """
    列出所有请求。

    Args:
        request_store: 请求存储实例
        status: 可选的状态过滤

    Returns:
        请求列表的可读文本
    """
    records = request_store.list_all(status)
    if not records:
        return "没有待处理的请求。"

    lines = []
    for r in records:
        status_icon = {
            REQUEST_PENDING: "[待处理]",
            REQUEST_APPROVED: "[已批准]",
            REQUEST_REJECTED: "[已拒绝]",
        }.get(r.get("status", ""), "[未知]")

        kind_name = {
            KIND_SHUTDOWN: "关闭",
            KIND_PLAN_APPROVAL: "计划审批",
        }.get(r.get("kind", ""), r.get("kind", ""))

        line = f"  {status_icon} {r['request_id']} ({kind_name})"
        if r.get("from"):
            line += f" from={r['from']}"
        if r.get("to"):
            line += f" to={r['to']}"
        if r.get("plan"):
            plan_preview = r["plan"][:50]
            line += f": {plan_preview}"
        lines.append(line)

    return "\n".join(lines)
