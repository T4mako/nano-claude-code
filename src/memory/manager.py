"""
Memory 管理器 — 持久化记忆存储，跨会话复用。

存储结构：
  .claude/projects/{project_dir_hash}/memory/
    MEMORY.md          ← 索引文件（每条一行描述）
    user_role.md       ← 单条记忆文件（含 frontmatter）
    feedback_xxx.md
    project_xxx.md
    reference_xxx.md

每条记忆是独立的 .md 文件，MEMORY.md 只是索引。
"""

import os
import re
import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

MEMORY_TYPES = ("user", "feedback", "project", "reference")
MemoryType = Literal["user", "feedback", "project", "reference"]


@dataclass
class MemoryEntry:
    """一条记忆的解析结果。"""
    name: str
    description: str
    type: MemoryType
    body: str
    file_path: Path

    def to_index_line(self) -> str:
        return f"- [{self.name}]({self.file_path.name}) — {self.description}"


# frontmatter 解析正则
"""
memory 文件举例：
    ---
    name: user_role
    description: 用户的角色信息
    type: user
    ---
    body
"""
_FRONTMATTER_RE = re.compile(
    r"^---\s*\n(.*?)\n---\s*\n(.*)", re.DOTALL
)
_KV_RE = re.compile(r"^(\w+):\s*(.+)$")


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """解析 YAML-like frontmatter，返回 (metadata_dict, body)。"""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return {}, text
    raw_meta, body = m.group(1), m.group(2)
    meta: dict[str, str] = {}
    for line in raw_meta.splitlines():
        km = _KV_RE.match(line.strip())
        if km:
            meta[km.group(1).strip()] = km.group(2).strip()
    return meta, body.strip()


class MemoryManager:
    """
    记忆管理器。

    使用方法：
        mem = MemoryManager()
        mem.save("user_role", "用户是后端工程师", "user", "用户角色信息")
        for entry in mem.load_all():
            print(entry.name, entry.body)

    自动从 WORKDIR 推导记忆目录（兼容 Claude Code 的存储路径）。
    """

    def __init__(self, memory_dir: Path | None = None, project_dir: Path | None = None):
        if memory_dir:
            self.memory_dir = memory_dir
        else:
            from tools.sandbox import WORKDIR
            self.memory_dir = self._resolve_memory_dir(project_dir or WORKDIR)

        self.memory_dir.mkdir(parents=True, exist_ok=True)

    """
    MEMORY.md 索引格式（每行一条）：
    - [user_role.md](user_role.md) — 用户角色信息
    - [feedback_no_mock](feedback_no_mock.md) — 来自用户的重要反馈
    作用：agent 启动时不用打开每条记忆文件，扫一眼索引就知道有哪些记忆、各自是什么，用于快速判断是否需要读取。
    """

    @staticmethod
    def _resolve_memory_dir(project_dir: Path) -> Path:
        """根据项目目录计算记忆存储路径（与 Claude Code 兼容）。"""
        project_str = str(project_dir.resolve()).replace("\\", "/")
        # 用目录名 + 哈希前 8 位作为项目标识，避免路径冲突
        dir_hash = hashlib.sha256(project_str.encode()).hexdigest()[:8]
        project_name = project_dir.name or "default"
        return Path.home() / ".claude" / "projects" / f"{project_name}-{dir_hash}" / "memory"

    def _memory_file(self, name: str) -> Path:
        """根据记忆名称生成文件路径（name 作为文件名，确保合法）。"""
        safe_name = re.sub(r'[<>:"/\\|?*\s]+', "_", name).strip("_")[:64]
        if not safe_name:
            safe_name = "unnamed"
        return self.memory_dir / f"{safe_name}.md"

    def _read_index(self) -> list[str]:
        """读取 MEMORY.md 索引行。"""
        idx_path = self.memory_dir / "MEMORY.md"
        if not idx_path.exists():
            return []
        lines = idx_path.read_text(encoding="utf-8").splitlines()
        return [l for l in lines if l.strip()]

    def _write_index(self, lines: list[str]) -> None:
        """重写 MEMORY.md 索引。"""
        idx_path = self.memory_dir / "MEMORY.md"
        idx_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def _rebuild_index(self) -> None:
        """扫描所有记忆文件，重建索引。"""
        entries = self._scan_files()
        self._write_index([e.to_index_line() for e in entries])

    def _scan_files(self) -> list[MemoryEntry]:
        """扫描 memory_dir 下所有 .md 文件（排除 MEMORY.md），返回解析后的列表。"""
        results: list[MemoryEntry] = []
        for p in sorted(self.memory_dir.glob("*.md")):
            if p.name.upper() == "MEMORY.MD":
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except OSError:
                continue
            meta, body = _parse_frontmatter(text)
            entry = MemoryEntry(
                name=meta.get("name", p.stem),
                description=meta.get("description", ""),
                type=meta.get("type", "project") if meta.get("type") in MEMORY_TYPES else "project",
                body=body,
                file_path=p,
            )
            results.append(entry)
        return results

    # ---- public API ----

    def load_all(self) -> list[MemoryEntry]:
        """返回所有记忆条目。"""
        return self._scan_files()

    def search(self, keyword: str) -> list[MemoryEntry]:
        """按关键词搜索记忆（名称 + 描述 + 正文）。"""
        keyword_lower = keyword.lower()
        return [
            e for e in self._scan_files()
            if keyword_lower in e.name.lower()
            or keyword_lower in e.description.lower()
            or keyword_lower in e.body.lower()
        ]

    def save(self, name: str, body: str, type: MemoryType = "project", description: str = "") -> MemoryEntry:
        """保存一条记忆。如果同名文件已存在则覆盖。"""
        if type not in MEMORY_TYPES:
            type = "project"

        file_path = self._memory_file(name)
        frontmatter = f"---\nname: {name}\ndescription: {description}\ntype: {type}\n---\n\n{body}"
        file_path.write_text(frontmatter, encoding="utf-8")

        entry = MemoryEntry(
            name=name, description=description, type=type,
            body=body, file_path=file_path,
        )
        self._rebuild_index()
        return entry

    def delete(self, name: str) -> bool:
        """删除指定名称的记忆文件。返回是否成功。"""
        file_path = self._memory_file(name)
        if not file_path.exists():
            # 尝试按 stem 匹配
            candidates = list(self.memory_dir.glob(f"{name}*.md"))
            candidates = [c for c in candidates if c.name.upper() != "MEMORY.MD"]
            if not candidates:
                return False
            file_path = candidates[0]
        file_path.unlink(missing_ok=True)
        self._rebuild_index()
        return True

    def get_memory_context_prompt(self, max_chars: int = 4000) -> str:
        """生成一段适合注入系统提示词的记忆上下文文本。"""
        entries = self.load_all()
        if not entries:
            return ""

        sections: list[str] = []
        total = 0
        for e in entries:
            snippet = f"## {e.name} [{e.type}]\n{e.body}\n"
            if total + len(snippet) > max_chars:
                break
            sections.append(snippet)
            total += len(snippet)

        if not sections:
            return ""
        return "## Memory (persisted across sessions)\n\n" + "\n".join(sections)
