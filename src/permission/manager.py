#!/usr/bin/env python3
"""
权限管理器 — 决策管道。

管道顺序：bash_validator → deny_rules → mode_check → allow_rules → ask_user

三种模式：
  - default：先检查拒绝规则，再检查允许规则，最后询问用户
  - plan：    在 default 基础上阻止所有写操作，允许所有读操作
  - auto：    在 default 基础上 自动批准所有读写操作；仅危险命令或拒绝规则命中的命令才询问用户
"""

import json

from permission.validator import bash_validator
from permission.rules import match_rule, DEFAULT_RULES
from tools.registry import WRITE_TOOLS

MODES = ("default", "plan", "auto")

# MCP 工具前缀
_MCP_PREFIX = "mcp__"


def _extract_actual_tool_name(tool_name: str) -> str:
    """从 ``mcp__{server}__{tool}`` 格式中提取实际工具名。

    如果不是 MCP 工具则原样返回。
    """
    if tool_name.startswith(_MCP_PREFIX):
        parts = tool_name.split("__", 2)
        if len(parts) == 3:
            return parts[2]
    return tool_name


class PermissionManager:
    """
    管理工具调用的权限决策。
    每次工具调用在执行前都必须经过 check()。
    """

    def __init__(self, mode: str = "default", rules: list[dict] | None = None):
        if mode not in MODES:
            raise ValueError(f"Unknown mode: {mode}. Choose from {MODES}")
        self.mode = mode
        self.rules = rules if rules is not None else list(DEFAULT_RULES) # 会话级规则
        self.consecutive_denials = 0  # 连续拒绝计数
        self.max_consecutive_denials = 3 # 最大连续拒绝次数，超过后提示用户考虑切换模式

    # -- 权限管理器管道 --
    def check(self, tool_name: str, tool_input: dict) -> dict:
        """
        执行完整权限管道。
        返回：{"behavior": "allow"|"deny"|"ask", "reason": str}
        """
        # Step 0：Bash 安全校验
        if tool_name == "bash":
            decision = self._check_bash_security(tool_input)
            if decision:
                return decision

        # Step 1：拒绝规则（不可绕过，始终优先检查）
        for rule in self.rules:
            if rule["behavior"] != "deny": # 筛选所有拒绝的规则做验证
                continue
            if match_rule(rule, tool_name, tool_input):
                return {
                    "behavior": "deny",
                    "reason": f"Blocked by deny rule: {rule}",
                }

        # Step 2：基于模式的决策
        # MCP 工具在 plan 模式下被视为写操作（默认阻止）
        if self.mode == "plan":
            if tool_name in WRITE_TOOLS or tool_name.startswith(_MCP_PREFIX):
                return {
                    "behavior": "deny",
                    "reason": "Plan mode: write operations are blocked",
                }
            return {"behavior": "allow", "reason": "Plan mode: read-only allowed"}

        if self.mode == "auto":
            # 自动批准所有工具；危险命令已在 Step 0 拦截/询问，拒绝规则已在 Step 1 拦截
            return {
                "behavior": "allow",
                "reason": f"Auto mode: {tool_name} auto-approved",
            }

        # Step 3：允许规则（用户通过 always 动态添加的规则）
        for rule in self.rules:
            if rule["behavior"] != "allow": # 筛选所有允许的规则做验证
                continue
            if match_rule(rule, tool_name, tool_input):
                self.consecutive_denials = 0
                return {
                    "behavior": "allow",
                    "reason": f"Matched allow rule: {rule}",
                }

        # Step 4：询问用户（未匹配任何规则时的兜底行为）
        return {
            "behavior": "ask",
            "reason": f"No rule matched for {tool_name}, asking user",
        }

    # -- Bash 安全校验（Step 0）--
    def _check_bash_security(self, tool_input: dict) -> dict | None:
        """
        运行 bash 校验器。
        如果校验器触发则返回决策字典，命令安全时返回 None。
        """
        command = tool_input.get("command", "")
        failures = bash_validator.validate(command) # 检查是否有不直接执行的命令
        if not failures:
            return None

        desc = bash_validator.describe_failures(command) # 如果有不直接执行的命令，描述拒绝描述

        if bash_validator.has_severe(command): # 如果有严重风险的命令（sudo、rm_rf），直接拒绝
            return {"behavior": "deny", "reason": f"Bash validator: {desc}"}

        # 非严重模式上升为询问
        return {"behavior": "ask", "reason": f"Bash validator flagged: {desc}"}

    # -- 交互式审批 --
    def ask_user(self, tool_name: str, tool_input: dict) -> bool:
        """
        提示用户进行审批。批准返回 True。
        支持：y（单次批准）、n（拒绝）、always（添加永久允许规则）。
        """
        preview = json.dumps(tool_input, ensure_ascii=False)[:200]
        print(f"\n  [Permission] {tool_name}: {preview}")
        try:
            answer = input("  Allow? (y/n/always): ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False

        if answer == "always":
            # 为该工具添加永久允许规则
            self.rules.append({"tool": tool_name, "path": "*", "behavior": "allow"})
            self.consecutive_denials = 0
            print(f"  [Added permanent allow rule for {tool_name}]")
            return True

        if answer in ("y", "yes"):
            self.consecutive_denials = 0
            return True

        # 记录连续拒绝，触发熔断提示
        self.consecutive_denials += 1
        if self.consecutive_denials >= self.max_consecutive_denials:
            print(
                f"  [{self.consecutive_denials} consecutive denials — "
                "consider switching to /mode plan]"
            )
        return False
