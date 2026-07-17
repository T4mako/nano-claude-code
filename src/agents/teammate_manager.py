
"""
TeammateManager -- 持久化命名 Agent 管理器。

与一次性 subagent 不同，teammate 是持久命名的工作者：
  spawn -> work -> idle -> work -> ... -> shutdown

每个 teammate 运行在独立线程中，拥有自己的 agent loop。
通信通过 MessageBus 的 JSONL inbox 实现。

配置持久化到 .team/config.json：
  {
    "team_name": "default",
    "members": [
      {"name": "alice", "role": "coder", "status": "idle"},
      {"name": "bob", "role": "reviewer", "status": "working"}
    ]
  }

Teammate 的工作循环：
  1. 读取 inbox 中的消息
  2. 将消息注入对话上下文
  3. 调用 LLM（可使用 bash/read_file/write_file/send_message 等工具）
  4. 如果 LLM 返回工具调用，执行并继续循环
  5. 如果 LLM 返回文本（无工具调用），结束工作进入 idle
  6. 最大轮数限制防止无限循环
"""

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from openai import OpenAI

from tools.sandbox import safe_path
from tools.registry import scan_unclaimed_tasks, claim_task as _registry_claim_task
from agents.protocols import (
    RequestStore,
    handle_shutdown_response as _proto_shutdown_response,
    create_plan_approval as _proto_plan_approval,
)
from utils.model_config import get_model_config


def _resolve_shell() -> str:
    """根据平台选择 shell。"""
    if os.name == "nt":
        return os.environ.get("COMSPEC") or shutil.which("cmd.exe") or "cmd.exe"
    return shutil.which("bash") or shutil.which("sh") or "/bin/sh"


_SHELL = _resolve_shell()

# Teammate 可用的工具（比父 Agent 少，避免权限过大）
TEAMMATE_EXCLUDED_TOOLS = {
    "sub_agent", "spawn_teammate", "list_teammates", "broadcast",
    "task_create", "task_update", "task_list", "task_get",
    "background_run", "background_output", "background_stop", "background_list",
    "cron_create", "cron_delete", "cron_list",
    "save_memory", "search_memory", "list_memories", "delete_memory",
    "compact", "load_skill",
    # worktree 工具由 Lead 统一管理，teammate 不可自行操作
    "worktree_create", "worktree_list", "worktree_enter", "worktree_status",
    "worktree_run", "worktree_closeout", "worktree_keep", "worktree_remove",
    "worktree_events",
}

# Teammate 状态
STATUS_IDLE = "idle"
STATUS_WORKING = "working"
STATUS_SHUTDOWN = "shutdown"

# 最大工作轮数
MAX_WORK_TURNS = 50

# 空闲轮询参数
IDLE_POLL_INTERVAL = 5  # 每次轮询间隔（秒）
IDLE_TIMEOUT = 60       # 空闲超时时间（秒）


# ---- 身份重注入（上下文压缩后使用） ----

def make_identity_block(name: str, role: str, team_name: str) -> dict:
    """生成身份注入消息，在上下文压缩后确保 Agent 记住自己的身份。"""
    return {
        "role": "user",
        "content": (
            f"<identity>You are '{name}', role: {role}, team: {team_name}. "
            f"Continue your work.</identity>"
        ),
    }


def ensure_identity_context(messages: list, name: str, role: str, team_name: str):
    """确保消息列表首条是身份注入消息（如果不存在则插入）。"""
    if messages and "<identity>" in str(messages[0].get("content", "")):
        return
    messages.insert(0, make_identity_block(name, role, team_name))
    messages.insert(1, {"role": "assistant", "content": f"I am {name}. Continuing."})


class TeammateRecord:
    """一个 teammate 的结构化表示。"""

    def __init__(self, name: str, role: str, status: str = STATUS_IDLE,
                 system_prompt: str = ""):
        self.name = name
        self.role = role
        self.status = status
        self.system_prompt = system_prompt

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "role": self.role,
            "status": self.status,
        }

    @staticmethod
    def from_dict(d: dict) -> "TeammateRecord":
        return TeammateRecord(
            name=d["name"],
            role=d["role"],
            status=d.get("status", STATUS_IDLE),
        )


class TeammateManager:
    """
    持久化命名 Agent 管理器。

    管理多个并行运行的 teammate，每个 teammate 在独立线程中
    运行自己的 agent loop，通过 MessageBus 与其他 Agent 通信。
    """

    def __init__(self, team_dir: Path, message_bus, workdir: Path | None = None,
                 request_store: RequestStore | None = None):
        """
        Args:
            team_dir: .team 目录路径
            message_bus: MessageBus 实例
            workdir: 工作目录（默认为 cwd）
            request_store: 请求存储实例（用于协议处理）
        """
        self.dir = team_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.dir / "config.json"
        self.bus = message_bus
        self.workdir = workdir or Path.cwd()
        self.request_store = request_store or RequestStore(team_dir / "requests")

        self._members: list[TeammateRecord] = []
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()

        self._load_config()
        model_config = get_model_config(self.workdir)

        # 初始化 LLM 客户端
        self._client = OpenAI(
            base_url=model_config.base_url,
            api_key=model_config.api_key,
        )
        self._model = model_config.model

    def _load_config(self):
        """从 config.json 加载队伍配置。"""
        if self.config_path.exists():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                self._members = [TeammateRecord.from_dict(m) for m in data.get("members", [])]
            except (json.JSONDecodeError, KeyError):
                self._members = []
        else:
            self._members = []

    def _save_config(self):
        """将队伍配置持久化到 config.json。"""
        data = {
            "members": [m.to_dict() for m in self._members],
        }
        self.config_path.write_text(
            json.dumps(data, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    def _find_member(self, name: str) -> TeammateRecord | None:
        """按名称查找 teammate。"""
        for m in self._members:
            if m.name == name:
                return m
        return None

    # ---- 公共 API ----

    def spawn(self, name: str, role: str, prompt: str) -> str:
        """
        启动一个 teammate。

        如果同名 teammate 已存在且状态为 idle/shutdown，重新激活。
        如果同名 teammate 正在工作，返回错误。

        Args:
            name: teammate 名称（唯一标识）
            role: 角色描述（如 "coder", "reviewer"）
            prompt: 初始任务指令

        Returns:
            启动结果的 JSON 字符串
        """
        with self._lock:
            member = self._find_member(name)
            if member:
                if member.status not in (STATUS_IDLE, STATUS_SHUTDOWN):
                    return json.dumps({
                        "error": f"'{name}' 当前状态为 {member.status}，无法重新启动",
                    }, ensure_ascii=False)
                member.status = STATUS_WORKING
                member.role = role
            else:
                member = TeammateRecord(name=name, role=role, status=STATUS_WORKING)
                self._members.append(member)
            self._save_config()

        # 构建系统提示词
        system_prompt = (
            f"你是 '{name}'，角色: {role}，工作目录: {self.workdir}\n"
            f"使用 send_message 与其他 Agent 通信，使用 read_inbox 查看收到的消息。\n"
            f"在执行重大操作前，使用 plan_approval 提交计划等待 Lead 审批。\n"
            f"收到 shutdown_request 时，使用 shutdown_response 回复（approve=true 表示同意关闭）。\n"
            f"完成任务后，输出最终总结即可结束。"
        )

        # 为每个 teammate 启动一个独立的后台线程来运行它的主循环
        thread = threading.Thread(
            target=self._teammate_loop,
            args=(name, role, prompt, system_prompt),
            daemon=True,
        )
        self._threads[name] = thread
        thread.start()

        return json.dumps({
            "spawned": name,
            "role": role,
            "status": STATUS_WORKING,
        }, ensure_ascii=False)

    def list_all(self) -> str:
        """列出所有 teammate 及其状态。"""
        if not self._members:
            return "没有队友。"

        lines = []
        for m in self._members:
            status_icon = {
                STATUS_IDLE: "[空闲]",
                STATUS_WORKING: "[工作中]",
                STATUS_SHUTDOWN: "[已关闭]",
            }.get(m.status, "[未知]")
            lines.append(f"  {status_icon} {m.name} ({m.role})")
        return "\n".join(lines)

    def member_names(self) -> list[str]:
        """返回所有 teammate 的名称列表。"""
        return [m.name for m in self._members]

    def get_member(self, name: str) -> dict | None:
        """获取指定 teammate 的信息。"""
        member = self._find_member(name)
        if member:
            return member.to_dict()
        return None

    def shutdown(self, name: str) -> str:
        """
        请求 teammate 关闭（通过 inbox 发送 shutdown_request）。

        Args:
            name: teammate 名称

        Returns:
            操作结果的 JSON 字符串
        """
        member = self._find_member(name)
        if not member:
            return json.dumps({"error": f"队友 '{name}' 不存在"}, ensure_ascii=False)

        self.bus.send("lead", name, "请结束当前工作并关闭", "shutdown_request")
        return json.dumps({"message": f"已向 '{name}' 发送关闭请求"}, ensure_ascii=False)

    # ---- Teammate 工作循环 ----

    def _teammate_loop(self, name: str, role: str, prompt: str, system_prompt: str):
        """
        Teammate 的自主工作循环（两阶段：WORK → IDLE）。

        WORK 阶段：标准 agent loop，最多 MAX_WORK_TURNS 轮。
        IDLE 阶段：每 POLL_INTERVAL 秒轮询 inbox 和任务板，
                   有新消息或可认领任务则恢复工作；超时则关闭。

        自主行为：
        - Teammate 在 IDLE 阶段自动扫描任务板，认领可执行的任务
        - 上下文压缩后重注入身份信息，防止 Agent 忘记自己的角色
        """
        tools = self._get_teammate_tools()
        team_name = "default"

        messages: list[dict] = [
            {"role": "user", "content": prompt},
        ]

        while True:
            # ========== WORK 阶段 ==========
            should_exit = False
            idle_requested = False

            for _ in range(MAX_WORK_TURNS):
                # 读取 inbox 消息并注入上下文
                inbox_msgs = self.bus.read_inbox(name)
                for msg in inbox_msgs:
                    msg_type = msg.get("type", "")

                    if msg_type == "shutdown_request":
                        request_id = msg.get("request_id", "")
                        messages.append({
                            "role": "user",
                            "content": (
                                f"[系统] 收到关闭请求 (request_id={request_id})\n"
                                f"请使用 shutdown_response 工具回复，approve=true 表示同意关闭，"
                                f"approve=false 表示拒绝并继续工作。"
                            ),
                        })
                    elif msg_type == "plan_approval_response":
                        approve = msg.get("approve", False)
                        feedback = msg.get("feedback", "")
                        request_id = msg.get("request_id", "")
                        status_text = "已批准" if approve else "已拒绝"
                        messages.append({
                            "role": "user",
                            "content": (
                                f"[系统] 计划审批结果 (request_id={request_id}): {status_text}\n"
                                f"反馈: {feedback}"
                            ),
                        })
                    else:
                        messages.append({
                            "role": "user",
                            "content": f"[来自 {msg.get('from', '?')} 的消息] {msg.get('content', '')}",
                        })

                if should_exit:
                    break

                # 调用 LLM
                try:
                    response = self._client.chat.completions.create(
                        model=self._model,
                        messages=[{"role": "system", "content": system_prompt}] + messages,
                        tools=tools,
                        temperature=0.7,
                    )
                except Exception as e:
                    print(f"  [{name}] LLM 调用失败: {e}")
                    should_exit = True
                    break

                choice = response.choices[0].message

                # 无工具调用 → 工作完成
                if not choice.tool_calls:
                    final_text = choice.content or "(无响应)"
                    self.bus.send(name, "lead", final_text, "task_result")
                    print(f"  [{name}] 工作完成: {final_text[:100]}")
                    break

                # 记录 assistant 消息（含工具调用）
                msg: dict = {"role": "assistant", "content": choice.content}
                msg["tool_calls"] = [
                    {"id": c.id, "type": "function", "function": c.function}
                    for c in choice.tool_calls
                ]
                messages.append(msg)

                # 执行工具调用
                for tc in choice.tool_calls:
                    raw = tc.function.arguments
                    args = raw if isinstance(raw, dict) else (json.loads(raw) if raw else {})
                    output = self._exec_tool(name, tc.function.name, args)
                    print(f"  [{name}] {tc.function.name}: {str(output)[:120]}")
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": str(output),
                    })

                    # shutdown_response approve=true → 标记退出
                    if tc.function.name == "shutdown_response" and args.get("approve"):
                        should_exit = True
                    # idle 工具 → 进入 IDLE 阶段
                    if tc.function.name == "idle":
                        idle_requested = True

                if idle_requested:
                    break

            # 如果是 shutdown 退出，直接结束
            if should_exit:
                self._set_status(name, STATUS_SHUTDOWN)
                return

            # ========== IDLE 阶段 ==========
            self._set_status(name, STATUS_IDLE)
            print(f"  [{name}] 进入空闲轮询（{IDLE_TIMEOUT}s 超时）")
            resume = False
            polls = IDLE_TIMEOUT // max(IDLE_POLL_INTERVAL, 1)

            for _ in range(polls):
                time.sleep(IDLE_POLL_INTERVAL)

                # 检查 inbox 是否有新消息
                inbox_msgs = self.bus.read_inbox(name)
                if inbox_msgs:
                    # 重注入身份信息（上下文可能已压缩）
                    ensure_identity_context(messages, name, role, team_name)
                    for msg in inbox_msgs:
                        msg_type = msg.get("type", "")
                        if msg_type == "shutdown_request":
                            self._set_status(name, STATUS_SHUTDOWN)
                            return
                        elif msg_type == "plan_approval_response":
                            approve = msg.get("approve", False)
                            feedback = msg.get("feedback", "")
                            request_id = msg.get("request_id", "")
                            status_text = "已批准" if approve else "已拒绝"
                            messages.append({
                                "role": "user",
                                "content": (
                                    f"[系统] 计划审批结果 (request_id={request_id}): {status_text}\n"
                                    f"反馈: {feedback}"
                                ),
                            })
                        else:
                            messages.append({
                                "role": "user",
                                "content": f"[来自 {msg.get('from', '?')} 的消息] {msg.get('content', '')}",
                            })
                    print(f"  [{name}] 收到新消息，恢复工作")
                    resume = True
                    break

                # 扫描任务板，自动认领可执行任务
                unclaimed = scan_unclaimed_tasks(role=role)
                if unclaimed:
                    task = unclaimed[0]
                    claim_result = _registry_claim_task(
                        task["id"], name, role=role, source="auto",
                    )
                    if claim_result.startswith("Error:"):
                        continue
                    # 将认领的任务注入上下文
                    ensure_identity_context(messages, name, role, team_name)
                    task_prompt = (
                        f"<auto-claimed>Task #{task['id']}: {task['subject']}\n"
                        f"{task.get('description', '')}</auto-claimed>"
                    )
                    messages.append({"role": "user", "content": task_prompt})
                    messages.append({
                        "role": "assistant",
                        "content": f"{claim_result}. Working on it.",
                    })
                    print(f"  [{name}] 自动认领任务 #{task['id']}: {task['subject']}")
                    resume = True
                    break

            if not resume:
                # 超时无新工作，关闭
                print(f"  [{name}] 空闲超时，关闭")
                self._set_status(name, STATUS_SHUTDOWN)
                return

            # 恢复工作状态，进入下一轮 WORK 阶段
            self._set_status(name, STATUS_WORKING)

    def _set_status(self, name: str, status: str):
        """更新 teammate 状态并持久化。"""
        with self._lock:
            member = self._find_member(name)
            if member:
                member.status = status
                self._save_config()

    def _get_teammate_tools(self) -> list[dict]:
        """获取 teammate 可用的工具定义。"""
        from tools.registry import _tools

        teammate_tools = []
        for t in _tools:
            tool_name = t["function"]["name"]
            if tool_name not in TEAMMATE_EXCLUDED_TOOLS:
                teammate_tools.append(t)

        return teammate_tools

    def _exec_tool(self, sender: str, tool_name: str, args: dict) -> str:
        """执行 teammate 的工具调用。"""
        from tools.registry import handlers

        # 通信工具由 TeammateManager 直接处理
        if tool_name == "send_message":
            return self.bus.send(
                sender, args["to"], args["content"],
                args.get("msg_type", "message"),
            )
        if tool_name == "read_inbox":
            msgs = self.bus.read_inbox(sender)
            return json.dumps(msgs, ensure_ascii=False, indent=2)

        # 协议工具
        if tool_name == "shutdown_response":
            return _proto_shutdown_response(
                self.request_store, self.bus,
                sender, args["request_id"],
                args["approve"], args.get("reason", ""),
            )
        if tool_name == "plan_approval":
            return _proto_plan_approval(
                self.request_store, self.bus,
                sender, args["plan"],
            )

        # 自主工具
        if tool_name == "idle":
            return "Entering idle phase. Will poll for new tasks."
        if tool_name == "claim_task":
            member = self._find_member(sender)
            member_role = member.role if member else None
            return _registry_claim_task(
                args["task_id"], sender, role=member_role, source="manual",
            )

        # 其他工具走 handlers
        fn = handlers.get(tool_name)
        if fn:
            try:
                return fn(**args)
            except Exception as e:
                return f"Error: {e}"

        return f"未知工具: {tool_name}"


# 不在这里创建全局单例，由 loop.py 统一初始化
