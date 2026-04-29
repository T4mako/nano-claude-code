#!/usr/bin/env python3
"""
Bash 命令安全校验器 — 基于正则的危险命令模式匹配。

在权限管道中的角色：作为 Step 0，在所有规则评估之前运行。
  - 严重模式（sudo、rm_rf）→ 直接拒绝
  - 其他模式（metachar、cmd_substitution、ifs）→ 上升为询问用户
"""

import re


class BashSecurityValidator:
    """
    对 bash 命令进行危险模式校验。
    返回结构化结果，由权限管道决定是拒绝还是询问用户。
    """

    # (名称, 正则) — 顺序无关，全部都会检查
    VALIDATORS = [
        ("shell_metachar",   r"[;&|`$]"),         # shell 元字符
        ("sudo",             r"\bsudo\b"),          # 提权
        ("rm_rf",            r"\brm\s+(-[a-zA-Z]*)?r"),  # 递归删除
        ("cmd_substitution", r"\$\("),              # 命令替换
        ("ifs_injection",    r"\bIFS\s*="),         # IFS 操纵
    ]

    # 严重级别：命中即拒绝（不仅仅是询问）
    SEVERE = {"sudo", "rm_rf"}

    def validate(self, command: str) -> list[tuple[str, str]]:
        """
        对命令执行全部校验器。
        返回命中的 (校验器名称, 正则) 列表。
        空列表表示命令通过了所有检查。
        """
        failures = []
        for name, pattern in self.VALIDATORS:
            if re.search(pattern, command):
                failures.append((name, pattern))
        return failures

    def is_safe(self, command: str) -> bool:
        """仅当没有任何校验器触发时返回 True。"""
        return len(self.validate(command)) == 0

    def has_severe(self, command: str) -> bool:
        """是否命中 SEVERE 级别模式。"""
        return any(name in self.SEVERE for name, _ in self.validate(command))

    def describe_failures(self, command: str) -> str:
        """生成人类可读的校验失败摘要。"""
        failures = self.validate(command)
        if not failures:
            return "No issues detected"
        parts = [f"{name} (/{pattern}/)" for name, pattern in failures]
        return "Security flags: " + ", ".join(parts)


# 模块级单例
bash_validator = BashSecurityValidator()
