#!/usr/bin/env python3
"""
权限规则 — 模式匹配原语与默认规则集。由程序和用户共同维护。

规则由 PermissionManager 按顺序检查，首次命中即返回。
rule 格式：
    {"tool": "<工具名或*>", "path": "<glob或*>", "content": "<glob>", "behavior": "allow|deny|ask"}
"""

# shell 风格的通配符匹配标准库
from fnmatch import fnmatch


def match_rule(rule: dict, tool_name: str, tool_input: dict) -> bool:
    """
    检查一条规则是否匹配给定的工具调用。
    所有存在的条件必须同时满足（AND 逻辑）。
    缺失的条件视为通配符。
    """
    # 工具名称匹配
    tool_pattern = rule.get("tool")
    if tool_pattern and tool_pattern != "*":
        if not fnmatch(tool_name, tool_pattern):
            return False

    # 路径模式匹配（用于 read_file、write_file、edit_file）
    if "path" in rule and rule["path"] != "*":
        path = tool_input.get("path", "")
        if not fnmatch(path, rule["path"]):
            return False

    # 内容/命令模式匹配（用于 bash）
    if "content" in rule:
        command = tool_input.get("command", "")
        if not fnmatch(command, rule["content"]):
            return False

    return True


# -- 默认规则集 --
# 首次命中即返回，顺序很重要。
# 只读/写工具的分类在 tools/registry.py 中维护。
from tools.registry import READ_ONLY_TOOLS

DEFAULT_RULES: list[dict] = [
    # 始终拒绝最危险的 bash 模式
    {"tool": "bash", "content": "rm -rf /",    "behavior": "deny"},
    {"tool": "bash", "content": "sudo *",      "behavior": "deny"},
] + [{"tool": name, "behavior": "allow"} for name in READ_ONLY_TOOLS]
