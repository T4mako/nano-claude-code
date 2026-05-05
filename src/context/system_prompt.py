"""
系统提示词构建器 —— 基于管道的分段组装。

系统提示词由独立的 section 拼接而成，每个 section 有且仅有一个数据来源和职责。
DYNAMIC_BOUNDARY 标记将稳定内容（可缓存）与每轮动态上下文分隔开。

Section 列表：
  1. 核心指令
  2. 工具清单
  3. 技能元信息
  4. 记忆内容
  5. CLAUDE.md 链
  6. 动态上下文（日期、工作目录、平台）
"""

import datetime
import os
import platform
import re
from pathlib import Path


DYNAMIC_BOUNDARY = "=== DYNAMIC_BOUNDARY ==="


class SystemPromptBuilder:
    """从独立 section 组装系统提示词。

    Parameters
    ----------
    workdir : Path
        项目根目录。
    tools : list[dict]
        OpenAI function-calling 格式的工具定义列表。
    skills_dir : Path | None
        技能目录，内含各技能的 SKILL.md 文件。
        默认为 ``workdir / "skills"``。
    memory_manager : object | None
        MemoryManager 实例，其 ``get_memory_context_prompt()`` 返回值将注入记忆 section。
    """

    def __init__(
        self,
        workdir: Path,
        tools: list[dict] | None = None,
        skills_dir: Path | None = None,
        memory_manager=None,
    ):
        self.workdir = workdir
        self.tools = tools or []
        self.skills_dir = skills_dir or (workdir / "skills")
        self.memory_manager = memory_manager

    # ------------------------------------------------------------------
    # Section 1: 核心指令
    # ------------------------------------------------------------------
    def _build_core(self) -> str:
        return (
            f"You are a coding agent operating in {self.workdir}.\n"
            "Use the provided tools to explore, read, write, and edit files.\n"
            "Always verify before assuming. Prefer reading files over guessing.\n"
            "Use Windows-compatible commands (dir, type, findstr, etc.).\n"
            "Use task_create/task_update/task_list for multi-step work. "
            "Keep exactly one task in_progress at a time. "
            "Tasks persist across sessions on disk. Prefer tools over prose.\n"
            "MCP tools are prefixed with mcp__{server}__{tool} and are routed to "
            "external MCP servers. They share the same permission pipeline as native tools."
        )

    # ------------------------------------------------------------------
    # Section 2: 工具清单
    # ------------------------------------------------------------------
    def _build_tool_listing(self) -> str:
        if not self.tools:
            return ""
        lines = ["# Available tools"]
        for tool in self.tools:
            # 兼容 OpenAI function-calling 格式
            func = tool.get("function", tool)
            name = func.get("name", "unknown")
            desc = func.get("description", "")
            props = func.get("parameters", {}).get("properties", {})
            params = ", ".join(props.keys())
            lines.append(f"- {name}({params}): {desc}")
        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Section 3: 技能元信息
    # ------------------------------------------------------------------
    def _build_skill_listing(self) -> str:
        if not self.skills_dir.exists():
            return ""
        skills = []
        for skill_dir in sorted(self.skills_dir.iterdir()):
            skill_md = skill_dir / "SKILL.md"
            if not skill_md.exists():
                continue
            text = skill_md.read_text(encoding="utf-8")
            match = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
            if not match:
                continue
            meta = {}
            for line in match.group(1).splitlines():
                if ":" in line:
                    k, _, v = line.partition(":")
                    meta[k.strip()] = v.strip()
            name = meta.get("name", skill_dir.name)
            desc = meta.get("description", "")
            skills.append(f"- {name}: {desc}")
        if not skills:
            return ""
        return "# Available skills\n" + "\n".join(skills)

    # ------------------------------------------------------------------
    # Section 4: 记忆内容
    # ------------------------------------------------------------------
    def _build_memory_section(self) -> str:
        if self.memory_manager is None:
            return ""
        return self.memory_manager.get_memory_context_prompt()

    # ------------------------------------------------------------------
    # Section 5: CLAUDE.md 链
    # ------------------------------------------------------------------
    def _build_claude_md(self) -> str:
        """按优先级加载 CLAUDE.md 文件（全部包含）：
        1. ~/.claude/CLAUDE.md  （用户全局）
        2. <workdir>/CLAUDE.md  （项目根目录）
        3. <cwd>/CLAUDE.md      （子目录，仅在与 workdir 不同时加载）
        """
        sources: list[tuple[str, str]] = []

        user_claude = Path.home() / ".claude" / "CLAUDE.md"
        if user_claude.exists():
            sources.append(("user global (~/.claude/CLAUDE.md)", user_claude.read_text(encoding="utf-8")))

        project_claude = self.workdir / "CLAUDE.md"
        if project_claude.exists():
            sources.append(("project root (CLAUDE.md)", project_claude.read_text(encoding="utf-8")))

        cwd = Path.cwd()
        if cwd != self.workdir:
            subdir_claude = cwd / "CLAUDE.md"
            if subdir_claude.exists():
                sources.append((f"subdir ({cwd.name}/CLAUDE.md)", subdir_claude.read_text(encoding="utf-8")))

        if not sources:
            return ""
        parts = ["# CLAUDE.md instructions"]
        for label, content in sources:
            parts.append(f"## From {label}")
            parts.append(content.strip())
        return "\n\n".join(parts)

    # ------------------------------------------------------------------
    # Section 6: 动态上下文
    # ------------------------------------------------------------------
    def _build_dynamic_context(self) -> str:
        lines = [
            f"Current date: {datetime.date.today().isoformat()}",
            f"Working directory: {self.workdir}",
            f"Platform: {platform.system()}",
        ]
        return "# Dynamic context\n" + "\n".join(lines)

    # ------------------------------------------------------------------
    # 拼装
    # ------------------------------------------------------------------
    def build(self) -> str:
        """将所有 section 拼装为完整的系统提示词。

        静态 section（1-5）与动态 section（6）由 DYNAMIC_BOUNDARY 分隔。
        生产环境中静态前缀可跨轮缓存以节省 token。
        """
        sections: list[str] = []

        for section_fn in (
            self._build_core,
            self._build_tool_listing,
            self._build_skill_listing,
            self._build_memory_section,
            self._build_claude_md,
        ):
            text = section_fn()
            if text:
                sections.append(text)

        sections.append(DYNAMIC_BOUNDARY)

        dynamic = self._build_dynamic_context()
        if dynamic:
            sections.append(dynamic)

        return "\n\n".join(sections)

    # ------------------------------------------------------------------
    # 辅助方法
    # ------------------------------------------------------------------
    def static_sections(self) -> list[str]:
        """返回各 section 的标题行，用于内省和测试。"""
        prompt = self.build()
        headers = []
        for line in prompt.splitlines():
            if line.startswith("# ") or line == DYNAMIC_BOUNDARY:
                headers.append(line)
        return headers


def build_system_reminder(extra: str) -> dict | None:
    """构建每轮动态上下文的 system-reminder 消息。

    返回 ``{"role": "user", "content": "..."}`` 格式的消息，
    内容用 ``<system-reminder>`` 标签包裹；若 *extra* 为空则返回 None。
    """
    if not extra:
        return None
    content = f"<system-reminder>\n{extra}\n</system-reminder>"
    return {"role": "user", "content": content}
