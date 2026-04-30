"""Context management -- system prompt construction and message helpers."""

from context.system_prompt import (
    DYNAMIC_BOUNDARY,
    SystemPromptBuilder,
    build_system_reminder,
)
from context.messages import (
    normalize_messages,
    build_user_message,
    build_assistant_message,
    build_tool_result_message,
    build_tool_call_message,
    inject_system_reminder,
)

__all__ = [
    "DYNAMIC_BOUNDARY",
    "SystemPromptBuilder",
    "build_system_reminder",
    "normalize_messages",
    "build_user_message",
    "build_assistant_message",
    "build_tool_result_message",
    "build_tool_call_message",
    "inject_system_reminder",
]
