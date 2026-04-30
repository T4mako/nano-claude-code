"""
Memory 模块测试脚本

运行方式：uv run tests/test_memory.py
"""

import sys
import tempfile
import shutil
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from memory.manager import MemoryManager, MemoryEntry, MEMORY_TYPES


# ─── helpers ───────────────────────────────────────────────────────────────────

def make_tmp_manager() -> tuple[MemoryManager, Path]:
    """创建一个使用临时目录的 MemoryManager，方便测试后清理。"""
    tmp_dir = Path(tempfile.mkdtemp()) / "test_memory"
    mem = MemoryManager(memory_dir=tmp_dir)
    return mem, tmp_dir


def cleanup(tmp_dir: Path):
    shutil.rmtree(tmp_dir, ignore_errors=True)


# ─── tests ─────────────────────────────────────────────────────────────────────

def test_save_and_load_all():
    """save 后 load_all 能读到条目，frontmatter 正确解析。"""
    mem, tmp = make_tmp_manager()
    try:
        mem.save("user_role", "backend engineer, Python + Go", "user", "用户角色")
        mem.save("proj_goal", "build a coding agent", "project", "项目目标")

        entries = mem.load_all()
        assert len(entries) == 2, f"expected 2, got {len(entries)}"

        names = {e.name for e in entries}
        assert names == {"user_role", "proj_goal"}

        user = [e for e in entries if e.name == "user_role"][0]
        assert user.type == "user"
        assert user.description == "用户角色"
        assert "Python" in user.body
        print("  PASS test_save_and_load_all")
    finally:
        cleanup(tmp)


def test_overwrite():
    """同名 save 覆盖旧条目。"""
    mem, tmp = make_tmp_manager()
    try:
        mem.save("x", "v1", "user")
        mem.save("x", "v2", "feedback")

        entries = mem.load_all()
        assert len(entries) == 1
        assert entries[0].body == "v2"
        assert entries[0].type == "feedback"
        print("  PASS test_overwrite")
    finally:
        cleanup(tmp)


def test_search():
    """按关键词搜索匹配 name、description、body。"""
    mem, tmp = make_tmp_manager()
    try:
        mem.save("user_role", "后端工程师", "user", "负责 API 开发")
        mem.save("no_mock", "不要 mock 数据库", "feedback", "集成测试要求")
        mem.save("ref_grafana", "grafana dashboard", "reference", "监控链接")

        r1 = mem.search("后端")
        assert len(r1) == 1 and r1[0].name == "user_role"

        r2 = mem.search("mock")
        assert len(r2) == 1 and r2[0].name == "no_mock"

        r3 = mem.search("dashboard")
        assert len(r3) == 1 and r3[0].name == "ref_grafana"

        r4 = mem.search("不存在的关键词")
        assert r4 == []
        print("  PASS test_search")
    finally:
        cleanup(tmp)


def test_delete():
    """delete 删除条目后 load_all 读不到。"""
    mem, tmp = make_tmp_manager()
    try:
        mem.save("a", "aaa", "user")
        mem.save("b", "bbb", "project")

        assert mem.delete("a") is True
        entries = mem.load_all()
        assert len(entries) == 1
        assert entries[0].name == "b"

        # 删除不存在的返回 False
        assert mem.delete("a") is False
        print("  PASS test_delete")
    finally:
        cleanup(tmp)


def test_memory_md_index_rebuild():
    """每次 save/delete 后 MEMORY.md 索引同步更新。"""
    mem, tmp = make_tmp_manager()
    try:
        mem.save("x", "body", "user", "desc x")
        idx = (tmp / "MEMORY.md").read_text(encoding="utf-8")
        assert "x" in idx and "desc x" in idx

        mem.save("y", "body2", "project", "desc y")
        idx = (tmp / "MEMORY.md").read_text(encoding="utf-8")
        assert "x" in idx and "y" in idx

        mem.delete("x")
        idx = (tmp / "MEMORY.md").read_text(encoding="utf-8")
        assert "x" not in idx and "y" in idx
        print("  PASS test_memory_md_index_rebuild")
    finally:
        cleanup(tmp)


def test_frontmatter_roundtrip():
    """save 生成的文件再被 _scan_files 解析，内容一致。"""
    from memory.manager import _parse_frontmatter

    mem, tmp = make_tmp_manager()
    try:
        mem.save("rt", "round trip body", "reference", "round trip desc")
        raw = (tmp / "rt.md").read_text(encoding="utf-8")

        meta, body = _parse_frontmatter(raw)
        assert meta["name"] == "rt"
        assert meta["type"] == "reference"
        assert meta["description"] == "round trip desc"
        assert body == "round trip body"
        print("  PASS test_frontmatter_roundtrip")
    finally:
        cleanup(tmp)


def test_get_memory_context_prompt():
    """context prompt 正确拼接，超长时截断。"""
    mem, tmp = make_tmp_manager()
    try:
        assert mem.get_memory_context_prompt() == ""  # 空记忆

        mem.save("a", "aaa", "user")
        ctx = mem.get_memory_context_prompt()
        assert "## a [user]" in ctx
        assert "aaa" in ctx

        # max_chars 截断测试
        ctx_short = mem.get_memory_context_prompt(max_chars=5)
        assert ctx_short == ""  # 内容超过 5 字符，被截断到 0 条
        print("  PASS test_get_memory_context_prompt")
    finally:
        cleanup(tmp)


def test_all_memory_types():
    """四种 type 都能正常保存和读取。"""
    mem, tmp = make_tmp_manager()
    try:
        for t in MEMORY_TYPES:
            mem.save(f"item_{t}", f"body_{t}", t, f"desc_{t}")

        entries = mem.load_all()
        types = {e.type for e in entries}
        assert types == set(MEMORY_TYPES)
        print("  PASS test_all_memory_types")
    finally:
        cleanup(tmp)


def test_name_sanitization():
    """非法文件名字符被正确替换。"""
    mem, tmp = make_tmp_manager()
    try:
        mem.save("a/b:c d", "body", "user")
        # 文件名里 / : 空格 都变成了 _
        files = [f.name for f in tmp.glob("*.md") if f.name != "MEMORY.md"]
        assert len(files) == 1
        assert "/" not in files[0] and ":" not in files[0]
        print("  PASS test_name_sanitization")
    finally:
        cleanup(tmp)


# ─── runner ────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Running memory tests...\n")
    test_save_and_load_all()
    test_overwrite()
    test_search()
    test_delete()
    test_memory_md_index_rebuild()
    test_frontmatter_roundtrip()
    test_get_memory_context_prompt()
    test_all_memory_types()
    test_name_sanitization()
    print("\nAll tests passed.")
