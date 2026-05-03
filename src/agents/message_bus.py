"""
MessageBus -- 基于 JSONL 文件的 Agent 间消息总线。

每个 Agent 拥有一个独立的 inbox 文件（{name}.jsonl）。
消息以追加模式写入，读取时一次性 drain（读取后清空文件）。

存储结构：
  .team/
    inbox/
      alice.jsonl
      bob.jsonl
      lead.jsonl

消息格式（每行一个 JSON）：
  {
    "type": "message",
    "from": "alice",
    "content": "任务已完成",
    "timestamp": 1714567890.123
  }
"""

import json
import threading
import time
from pathlib import Path

# 合法的消息类型
VALID_MSG_TYPES = {
    "message",              # 普通消息
    "broadcast",            # 广播消息
    "shutdown_request",     # 关机请求（携带 request_id）
    "shutdown_response",    # 关机响应（携带 request_id, approve）
    "plan_approval",        # 计划审批请求（携带 request_id, plan）
    "plan_approval_response",  # 计划审批响应（携带 request_id, approve, feedback）
    "task_assignment",      # 任务分配
    "task_result",          # 任务结果
    "status_update",        # 状态更新
}


class MessageBus:
    """
    消息总线。

    通过 JSONL 文件实现 Agent 之间的异步消息传递。
    线程安全：所有文件操作通过锁保护。
    """

    def __init__(self, inbox_dir: Path):
        self.dir = inbox_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def send(self, sender: str, to: str, content: str,
             msg_type: str = "message", extra: dict | None = None) -> str:
        """
        发送消息到指定 Agent 的 inbox。

        Args:
            sender: 发送者名称
            to: 接收者名称
            content: 消息内容
            msg_type: 消息类型（必须在 VALID_MSG_TYPES 中）
            extra: 附加字段（可选）

        Returns:
            发送结果的 JSON 字符串
        """
        if msg_type not in VALID_MSG_TYPES:
            return json.dumps({
                "error": f"无效消息类型 '{msg_type}'，合法类型: {sorted(VALID_MSG_TYPES)}",
            }, ensure_ascii=False)

        msg = {
            "type": msg_type,
            "from": sender,
            "to": to,
            "content": content,
            "timestamp": time.time(),
        }
        if extra:
            msg.update(extra)

        inbox_path = self.dir / f"{to}.jsonl"
        with self._lock:
            with open(inbox_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(msg, ensure_ascii=False) + "\n")

        return json.dumps({
            "sent": True,
            "to": to,
            "type": msg_type,
        }, ensure_ascii=False)

    def read_inbox(self, name: str) -> list[dict]:
        """
        读取并清空指定 Agent 的 inbox（drain 模式）。

        读取所有待处理消息后清空文件。

        Args:
            name: Agent 名称

        Returns:
            消息列表
        """
        inbox_path = self.dir / f"{name}.jsonl"
        with self._lock:
            if not inbox_path.exists():
                return []

            messages = []
            for line in inbox_path.read_text(encoding="utf-8").strip().splitlines():
                line = line.strip()
                if line:
                    try:
                        messages.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue

            # drain：清空文件
            inbox_path.write_text("", encoding="utf-8")

        return messages

    def peek_inbox(self, name: str) -> list[dict]:
        """
        查看指定 Agent 的 inbox 但不清空（peek 模式）。

        Args:
            name: Agent 名称

        Returns:
            消息列表
        """
        inbox_path = self.dir / f"{name}.jsonl"
        with self._lock:
            if not inbox_path.exists():
                return []

            messages = []
            for line in inbox_path.read_text(encoding="utf-8").strip().splitlines():
                line = line.strip()
                if line:
                    try:
                        messages.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue

        return messages

    def broadcast(self, sender: str, content: str, recipients: list[str]) -> str:
        """
        广播消息给多个 Agent（排除发送者自身）。

        Args:
            sender: 发送者名称
            content: 消息内容
            recipients: 接收者名称列表

        Returns:
            广播结果的 JSON 字符串
        """
        count = 0
        for name in recipients:
            if name != sender:
                self.send(sender, name, content, "broadcast")
                count += 1

        return json.dumps({
            "broadcast": True,
            "recipients_count": count,
        }, ensure_ascii=False)

    def has_messages(self, name: str) -> bool:
        """检查指定 Agent 是否有待处理消息。"""
        inbox_path = self.dir / f"{name}.jsonl"
        with self._lock:
            if not inbox_path.exists():
                return False
            return inbox_path.stat().st_size > 0

    def clear_inbox(self, name: str) -> None:
        """清空指定 Agent 的 inbox。"""
        inbox_path = self.dir / f"{name}.jsonl"
        with self._lock:
            if inbox_path.exists():
                inbox_path.write_text("", encoding="utf-8")
