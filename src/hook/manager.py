"""
Hook 管理器 — 在工具执行前后注入外部命令。

退出码约定：
  0 → 继续（stdout 可能为 JSON，含 updatedInput / additionalContext / permissionDecision）
  1 → 阻止执行（stderr = 阻止原因）
  2 → 注入消息到对话（stderr = 消息文本）

配置文件：项目根目录下的 .hooks.json
"""

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from tools.sandbox import WORKDIR

# 支持的钩子事件
HOOK_EVENTS = ("SessionStart", "PreToolUse", "PostToolUse")

# 单个钩子命令的超时时间（秒）
HOOK_TIMEOUT = 30


@dataclass
class HookResult:
    """钩子执行的聚合结果，loop 中调用返回的统一结果格式。"""

    # 是否被钩子阻止（exit code 1）
    blocked: bool = False
    # 阻止原因（exit code 1 的 stderr）
    block_reason: str = ""
    # 注入到对话的消息列表（exit code 2 的 stderr）
    messages: list[str] = field(default_factory=list)
    # 结构化 JSON 输出中的 updatedInput（替换原始工具输入）
    updated_input: dict | None = None
    # 结构化 JSON 输出中的 additionalContext（附加上下文信息）
    additional_context: list[str] = field(default_factory=list)
    # 结构化 JSON 输出中的 permissionDecision（覆盖权限决策）
    permission_decision: str = ""


class HookManager:
    """
    加载并执行 .hooks.json 中定义的钩子。

    使用方法：
        hooks = HookManager()  # 自动从 .hooks.json 加载
        result = hooks.run("PreToolUse", tool_name="bash", tool_input={"command": "ls"})
        if result.blocked:
            print(f"被阻止: {result.block_reason}")
    """

    def __init__(self, config_path: Path | None = None):
        # 按事件名分组的钩子配置列表
        self.hooks: dict[str, list[dict]] = {e: [] for e in HOOK_EVENTS}
        self._load_config(config_path)

    def _load_config(self, config_path: Path | None) -> None:
        """从 .hooks.json 解析配置。文件不存在则静默返回。"""
        path = config_path or (WORKDIR / ".hooks.json")
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            print(f"  [Hook] 配置加载失败: {e}")
            return

        # 解析钩子配置
        for event, hook_list in data.get("hooks", {}).items(): # 配置文件格式：{"hooks": {"SessionStart": [...], "PreToolUse": [...], "PostToolUse": [...]}}
            if event not in HOOK_EVENTS:
                print(f"  [Hook] 未知事件 '{event}'，已忽略")
                continue
            if not isinstance(hook_list, list):
                print(f"  [Hook] '{event}' 配置格式错误，应为列表")
                continue
            self.hooks[event] = hook_list
            print(f"  [Hook] 已加载 {event} x {len(hook_list)}")

    @staticmethod
    def _resolve_shell() -> str:
        """平台相关的 shell 发现（与 registry.py 相同逻辑）。"""
        if os.name == "nt":
            return os.environ.get("COMSPEC") or shutil.which("cmd.exe") or "cmd.exe"
        return shutil.which("bash") or shutil.which("sh") or "/bin/sh"

    @staticmethod
    def _matches(hook_cfg: dict, tool_name: str) -> bool:
        """matcher 过滤：'*' 匹配所有工具，否则精确匹配工具名。
        示例：
        {"hooks": {"PreToolUse": [
            { "matcher": "*", "command": "log_all.sh" },
            { "matcher": "bash", "command": "check_bash_cmd.sh" }
        ]}}

        - 调用 bash 工具 → 两个 hook 都触发
        - 调用 read_file 工具 → 只有第一个触发
        """
        matcher = hook_cfg.get("matcher", "*") # 没写 matcher 字段，默认为 "*"
        return matcher == "*" or matcher == tool_name
    
    """ hook 执行流程（以 PreToolUse 为例）：
    post = HOOKS.run("PostToolUse", tool_name,tool_input=args, tool_output=str(output))
    """
    def run(
        self,
        event: str,
        tool_name: str = "",
        tool_input: dict | None = None,
        tool_output: str = "",
    ) -> HookResult:
        """
        执行指定事件的所有匹配钩子，聚合结果。

        参数：
            event:      钩子事件名（SessionStart / PreToolUse / PostToolUse）
            tool_name:  当前工具名（PreToolUse / PostToolUse 时提供）
            tool_input: 工具输入参数字典
            tool_output: 工具执行输出（仅 PostToolUse 时提供）

        返回：
            HookResult 聚合结果
        """
        result = HookResult()
        if event not in HOOK_EVENTS:
            return result

        shell = self._resolve_shell() # 解析平台相关的 shell 路径

        for hook_cfg in self.hooks.get(event, []):
            if not self._matches(hook_cfg, tool_name):
                continue

            command = hook_cfg.get("command", "")
            if not command:
                continue

            # 构建带钩子上下文的环境变量
            env = os.environ.copy()
            env["HOOK_EVENT"] = event
            env["HOOK_TOOL_NAME"] = tool_name
            env["HOOK_TOOL_INPUT"] = json.dumps(
                tool_input or {}, ensure_ascii=False
            )[:10000]
            env["HOOK_TOOL_OUTPUT"] = tool_output[:10000]

            try:
                proc = subprocess.run(
                    command,
                    shell=True,
                    executable=shell,
                    cwd=WORKDIR,
                    capture_output=True,
                    text=True,
                    timeout=HOOK_TIMEOUT,
                    env=env,
                )

                if proc.returncode == 0: # 执行成功
                    # 试从 proc.stdout（即 hook 命令打印到控制台的内容）中解析 JSON
                    self._parse_structured_output(proc.stdout, result)

                elif proc.returncode == 1:
                    # 阻止执行
                    result.blocked = True
                    reason = proc.stderr.strip() or "Blocked by hook"
                    result.block_reason = reason
                    print(f"  [Hook] BLOCKED ({event}): {reason[:200]}")

                elif proc.returncode == 2:
                    # 注入消息
                    msg = proc.stderr.strip()
                    if msg:
                        result.messages.append(msg)
                        print(f"  [Hook] INJECT ({event}): {msg[:200]}")

                else:
                    print(
                        f"  [Hook] 未知退出码 {proc.returncode}: "
                        f"{command[:80]}"
                    )

            except subprocess.TimeoutExpired:
                print(f"  [Hook] 超时 ({HOOK_TIMEOUT}s): {command[:80]}")
            except Exception as e:
                print(f"  [Hook] 执行失败: {e}")

        return result

    @staticmethod
    def _parse_structured_output(stdout: str, result: HookResult) -> None:
        """
        解析钩子 stdout 中的结构化 JSON 输出。

        支持的字段：
          - updatedInput: dict  → 替换工具输入参数
          - additionalContext: str | list[str]  → 附加上下文
          - permissionDecision: str  → 覆盖权限决策（"allow" / "deny" / "ask"）
        """
        try:
            data = json.loads(stdout)
        except (json.JSONDecodeError, TypeError):
            return  # 非 JSON stdout 正常忽略

        if "updatedInput" in data and isinstance(data["updatedInput"], dict):
            result.updated_input = data["updatedInput"]

        if "additionalContext" in data:
            ctx = data["additionalContext"]
            if isinstance(ctx, list):
                result.additional_context.extend(str(c) for c in ctx)
            else:
                result.additional_context.append(str(ctx))

        if "permissionDecision" in data:
            result.permission_decision = str(data["permissionDecision"])
