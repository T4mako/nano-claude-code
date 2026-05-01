"""
Context 模块测试脚本

覆盖：
  - SystemPromptBuilder 各 section 与整体 build
  - normalize_messages
  - message helpers (build_user_message, build_assistant_message, etc.)
  - build_system_reminder / inject_system_reminder

运行方式：uv run tests/test_context.py
"""

import sys
import tempfile
import shutil
import datetime
import platform
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from context.system_prompt import SystemPromptBuilder, DYNAMIC_BOUNDARY, build_system_reminder
from context.messages import (
    normalize_messages,
    build_user_message,
    build_assistant_message,
    build_tool_result_message,
    build_tool_call_message,
    inject_system_reminder,
)


# ─── helpers ─────────────────────────────────────────────────────────────────

MOCK_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Run a shell command.",
            "parameters": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read file contents.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    },
]


def _make_tmp_dir() -> Path:
    return Path(tempfile.mkdtemp())


def _create_mock_skill(skills_dir: Path, name: str, desc: str):
    skill_dir = skills_dir / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {desc}\n---\n\nSkill body for {name}",
        encoding="utf-8",
    )


def _create_mock_claude_md(workdir: Path, content: str = "# Project Instructions\nBe helpful."):
    (workdir / "CLAUDE.md").write_text(content, encoding="utf-8")


class MockMemoryManager:
    """Fake MemoryManager for testing without disk I/O."""

    def __init__(self, prompt: str = ""):
        self._prompt = prompt

    def get_memory_context_prompt(self, max_chars: int = 4000) -> str:
        return self._prompt


# ─── SystemPromptBuilder tests ───────────────────────────────────────────────

def test_build_core():
    """Core section contains workdir and key instructions."""
    tmp = _make_tmp_dir()
    try:
        builder = SystemPromptBuilder(workdir=tmp)
        prompt = builder.build()
        assert "coding agent" in prompt
        assert str(tmp) in prompt
        assert "task" in prompt.lower()
        print("  PASS test_build_core")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_tool_listing():
    """Tool listing section formats tools correctly."""
    tmp = _make_tmp_dir()
    try:
        builder = SystemPromptBuilder(workdir=tmp, tools=MOCK_TOOLS)
        prompt = builder.build()
        assert "# Available tools" in prompt
        assert "bash(command)" in prompt
        assert "read_file(path, limit)" in prompt
        assert "Run a shell command." in prompt
        print("  PASS test_build_tool_listing")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_tool_listing_empty():
    """No tools → no tool listing section."""
    tmp = _make_tmp_dir()
    try:
        builder = SystemPromptBuilder(workdir=tmp, tools=[])
        prompt = builder.build()
        assert "# Available tools" not in prompt
        print("  PASS test_build_tool_listing_empty")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_skill_listing():
    """Skill listing reads SKILL.md frontmatter."""
    tmp = _make_tmp_dir()
    try:
        skills_dir = tmp / "skills"
        _create_mock_skill(skills_dir, "example", "An example skill.")
        _create_mock_skill(skills_dir, "deploy", "Deploy to production.")

        builder = SystemPromptBuilder(workdir=tmp, skills_dir=skills_dir)
        prompt = builder.build()
        assert "# Available skills" in prompt
        assert "example: An example skill." in prompt
        assert "deploy: Deploy to production." in prompt
        print("  PASS test_build_skill_listing")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_skill_listing_no_skills_dir():
    """Missing skills_dir → no skill section."""
    tmp = _make_tmp_dir()
    try:
        builder = SystemPromptBuilder(workdir=tmp, skills_dir=tmp / "nonexistent")
        prompt = builder.build()
        assert "# Available skills" not in prompt
        print("  PASS test_build_skill_listing_no_skills_dir")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_memory_section():
    """Memory section comes from MemoryManager.get_memory_context_prompt()."""
    tmp = _make_tmp_dir()
    try:
        mem = MockMemoryManager("## user_role [user]\nbackend engineer")
        builder = SystemPromptBuilder(workdir=tmp, memory_manager=mem)
        prompt = builder.build()
        assert "backend engineer" in prompt
        print("  PASS test_build_memory_section")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_memory_section_none():
    """No memory_manager → no memory section."""
    tmp = _make_tmp_dir()
    try:
        builder = SystemPromptBuilder(workdir=tmp, memory_manager=None)
        prompt = builder.build()
        # Should not crash and should not have memory content
        assert "backend engineer" not in prompt
        print("  PASS test_build_memory_section_none")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_claude_md():
    """CLAUDE.md section loads project-root CLAUDE.md."""
    tmp = _make_tmp_dir()
    try:
        _create_mock_claude_md(tmp, "# Custom Instructions\nUse uv.")
        builder = SystemPromptBuilder(workdir=tmp)
        prompt = builder.build()
        assert "CLAUDE.md instructions" in prompt
        assert "Use uv." in prompt
        print("  PASS test_build_claude_md")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_build_dynamic_context():
    """Dynamic context includes today's date and platform."""
    tmp = _make_tmp_dir()
    try:
        builder = SystemPromptBuilder(workdir=tmp)
        prompt = builder.build()
        today = datetime.date.today().isoformat()
        assert today in prompt
        assert platform.system() in prompt
        assert str(tmp) in prompt
        print("  PASS test_build_dynamic_context")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_dynamic_boundary_present():
    """DYNAMIC_BOUNDARY marker separates static and dynamic sections."""
    tmp = _make_tmp_dir()
    try:
        builder = SystemPromptBuilder(workdir=tmp)
        prompt = builder.build()
        assert DYNAMIC_BOUNDARY in prompt
        # boundary should appear before the dynamic context section
        boundary_idx = prompt.index(DYNAMIC_BOUNDARY)
        dynamic_idx = prompt.index("# Dynamic context")
        assert boundary_idx < dynamic_idx
        print("  PASS test_dynamic_boundary_present")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_static_sections_headers():
    """static_sections() returns section header lines."""
    tmp = _make_tmp_dir()
    try:
        skills_dir = tmp / "skills"
        _create_mock_skill(skills_dir, "example", "An example skill.")
        _create_mock_claude_md(tmp)

        builder = SystemPromptBuilder(
            workdir=tmp, tools=MOCK_TOOLS, skills_dir=skills_dir,
        )
        headers = builder.static_sections()
        assert "# Available tools" in headers
        assert "# Available skills" in headers
        assert "CLAUDE.md instructions" in headers or "# CLAUDE.md instructions" in headers
        assert DYNAMIC_BOUNDARY in headers
        assert "# Dynamic context" in headers
        print("  PASS test_static_sections_headers")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def test_full_build_all_sections():
    """Full build with all inputs produces all expected sections."""
    tmp = _make_tmp_dir()
    try:
        skills_dir = tmp / "skills"
        _create_mock_skill(skills_dir, "example", "An example skill.")
        _create_mock_claude_md(tmp)
        mem = MockMemoryManager("## proj [project]\nbuild agent")

        builder = SystemPromptBuilder(
            workdir=tmp, tools=MOCK_TOOLS,
            skills_dir=skills_dir, memory_manager=mem,
        )
        prompt = builder.build()
        assert "coding agent" in prompt                  # core
        assert "# Available tools" in prompt              # tools
        assert "# Available skills" in prompt             # skills
        assert "build agent" in prompt                    # memory
        assert "CLAUDE.md instructions" in prompt         # CLAUDE.md
        assert DYNAMIC_BOUNDARY in prompt                 # boundary
        assert "# Dynamic context" in prompt              # dynamic
        print("  PASS test_full_build_all_sections")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ─── normalize_messages tests ────────────────────────────────────────────────

def test_normalize_merges_consecutive_system():
    """Consecutive system messages are merged into one."""
    msgs = [
        {"role": "system", "content": "Part A"},
        {"role": "system", "content": "Part B"},
        {"role": "user", "content": "Hello"},
    ]
    result = normalize_messages(msgs)
    assert len(result) == 2
    assert result[0]["role"] == "system"
    assert "Part A" in result[0]["content"]
    assert "Part B" in result[0]["content"]
    assert result[1]["role"] == "user"
    print("  PASS test_normalize_merges_consecutive_system")


def test_normalize_preserves_non_system():
    """Non-system messages pass through unchanged."""
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "bye"},
    ]
    result = normalize_messages(msgs)
    assert len(result) == 4
    assert result[1]["content"] == "hi"
    assert result[2]["content"] == "hello"
    assert result[3]["content"] == "bye"
    print("  PASS test_normalize_preserves_non_system")


def test_normalize_drops_orphaned_tool_calls():
    """Trailing assistant message with unanswered tool calls is dropped."""
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
        },
    ]
    result = normalize_messages(msgs)
    # The orphaned assistant message should be dropped
    assert len(result) == 2
    assert result[-1]["role"] == "user"
    print("  PASS test_normalize_drops_orphaned_tool_calls")


def test_normalize_keeps_answered_tool_calls():
    """Assistant tool calls that have matching tool results are kept."""
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "hi"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "output"},
    ]
    result = normalize_messages(msgs)
    assert len(result) == 4
    assert result[-1]["role"] == "tool"
    print("  PASS test_normalize_keeps_answered_tool_calls")


def test_normalize_trailing_system():
    """Trailing system messages are moved to the front."""
    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "system", "content": "late system"},
    ]
    result = normalize_messages(msgs)
    assert result[0]["role"] == "system"
    assert result[0]["content"] == "late system"
    assert result[1]["role"] == "user"
    print("  PASS test_normalize_trailing_system")


def test_normalize_empty():
    """Empty input returns empty output."""
    assert normalize_messages([]) == []
    print("  PASS test_normalize_empty")


# ─── message helper tests ────────────────────────────────────────────────────

def test_build_user_message():
    msg = build_user_message("Hello")
    assert msg == {"role": "user", "content": "Hello"}
    print("  PASS test_build_user_message")


def test_build_assistant_message_text_only():
    msg = build_assistant_message("I can help.")
    assert msg["role"] == "assistant"
    assert msg["content"] == "I can help."
    assert "tool_calls" not in msg
    print("  PASS test_build_assistant_message_text_only")


def test_build_assistant_message_with_tool_calls():
    calls = [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]
    msg = build_assistant_message(None, tool_calls=calls)
    assert msg["role"] == "assistant"
    assert msg["content"] is None
    assert msg["tool_calls"] == calls
    print("  PASS test_build_assistant_message_with_tool_calls")


def test_build_tool_result_message():
    msg = build_tool_result_message("call_123", "some output")
    assert msg == {"role": "tool", "tool_call_id": "call_123", "content": "some output"}
    print("  PASS test_build_tool_result_message")


def test_build_tool_call_message_auto_id():
    msg = build_tool_call_message("bash", {"command": "ls"})
    assert msg["role"] == "assistant"
    assert msg["content"] is None
    tc = msg["tool_calls"][0]
    assert tc["type"] == "function"
    assert tc["function"]["name"] == "bash"
    assert '"command"' in tc["function"]["arguments"]
    assert tc["id"].startswith("call_")
    print("  PASS test_build_tool_call_message_auto_id")


def test_build_tool_call_message_custom_id():
    msg = build_tool_call_message("read_file", {"path": "a.py"}, call_id="my_id")
    assert msg["tool_calls"][0]["id"] == "my_id"
    print("  PASS test_build_tool_call_message_custom_id")


# ─── system-reminder tests ───────────────────────────────────────────────────

def test_build_system_reminder():
    result = build_system_reminder("git status: clean")
    assert result is not None
    assert result["role"] == "user"
    assert "<system-reminder>" in result["content"]
    assert "git status: clean" in result["content"]
    assert "</system-reminder>" in result["content"]
    print("  PASS test_build_system_reminder")


def test_build_system_reminder_empty():
    assert build_system_reminder("") is None
    print("  PASS test_build_system_reminder_empty")


def test_inject_system_reminder():
    msgs = [{"role": "user", "content": "hi"}]
    inject_system_reminder(msgs, "extra context")
    assert len(msgs) == 2
    assert "<system-reminder>" in msgs[1]["content"]
    assert "extra context" in msgs[1]["content"]
    print("  PASS test_inject_system_reminder")


def test_inject_system_reminder_empty():
    msgs = [{"role": "user", "content": "hi"}]
    inject_system_reminder(msgs, "")
    assert len(msgs) == 1  # nothing appended
    print("  PASS test_inject_system_reminder_empty")


# ─── runner ──────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    print("Running context tests...\n")

    # SystemPromptBuilder
    test_build_core()
    test_build_tool_listing()
    test_build_tool_listing_empty()
    test_build_skill_listing()
    test_build_skill_listing_no_skills_dir()
    test_build_memory_section()
    test_build_memory_section_none()
    test_build_claude_md()
    test_build_dynamic_context()
    test_dynamic_boundary_present()
    test_static_sections_headers()
    test_full_build_all_sections()

    # normalize_messages
    test_normalize_merges_consecutive_system()
    test_normalize_preserves_non_system()
    test_normalize_drops_orphaned_tool_calls()
    test_normalize_keeps_answered_tool_calls()
    test_normalize_trailing_system()
    test_normalize_empty()

    # message helpers
    test_build_user_message()
    test_build_assistant_message_text_only()
    test_build_assistant_message_with_tool_calls()
    test_build_tool_result_message()
    test_build_tool_call_message_auto_id()
    test_build_tool_call_message_custom_id()

    # system-reminder
    test_build_system_reminder()
    test_build_system_reminder_empty()
    test_inject_system_reminder()
    test_inject_system_reminder_empty()

    print("\nAll tests passed.")
