"""
Message helpers -- construction, normalization, and system-reminder injection.

All message dicts follow the OpenAI chat format:
  {"role": "user"|"assistant"|"system"|"tool", ...}
"""

import uuid


# ======================================================================
# Normalization
# ======================================================================

def normalize_messages(messages: list[dict]) -> list[dict]:
    """Prepare messages for the OpenAI API.

    - Merge consecutive system messages into one
      (API only allows a single leading system message).
    - Drop trailing assistant message with unanswered tool calls.
    """
    out: list[dict] = []
    sys_parts: list[str] = []

    for m in messages:
        if m["role"] == "system":
            sys_parts.append(m["content"])
        else:
            if sys_parts:
                out.append({"role": "system", "content": "\n\n".join(sys_parts)})
                sys_parts = []
            out.append(dict(m))

    # Trailing system messages (unusual but safe)
    if sys_parts:
        out.insert(0, {"role": "system", "content": "\n\n".join(sys_parts)})

    # Drop trailing assistant with unanswered tool calls
    if out and _has_orphaned_calls(out):
        out.pop()

    return out


def _has_orphaned_calls(messages: list[dict]) -> bool:
    """Check if the last message is an assistant with unmatched tool calls."""
    if not messages:
        return False
    last = messages[-1]
    if last["role"] != "assistant":
        return False
    calls = last.get("tool_calls")
    if not calls:
        return False
    requested = {c["id"] for c in calls}
    answered = {
        m.get("tool_call_id")
        for m in messages
        if m["role"] == "tool" and m.get("tool_call_id")
    }
    return not requested.issubset(answered)


# ======================================================================
# Message construction helpers
# ======================================================================

def build_user_message(content: str) -> dict:
    """Create a user-role message."""
    return {"role": "user", "content": content}


def build_assistant_message(
    content: str | None,
    tool_calls: list[dict] | None = None,
) -> dict:
    """Create an assistant-role message, optionally with tool calls.

    Parameters
    ----------
    content : str | None
        Text content of the response.
    tool_calls : list[dict] | None
        Each dict should have ``id``, ``type``, ``function`` keys
        matching the OpenAI tool-call format.
    """
    msg: dict = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return msg


def build_tool_result_message(tool_call_id: str, content: str) -> dict:
    """Create a tool-role result message."""
    return {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "content": content,
    }


def build_tool_call_message(
    tool_name: str,
    arguments: dict,
    call_id: str | None = None,
) -> dict:
    """Create an assistant message containing a single tool call.

    Useful for tests or for programmatically injecting tool calls.
    """
    import json
    cid = call_id or f"call_{uuid.uuid4().hex[:12]}"
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": cid,
                "type": "function",
                "function": {
                    "name": tool_name,
                    "arguments": json.dumps(arguments),
                },
            }
        ],
    }


# ======================================================================
# System-reminder injection
# ======================================================================

def inject_system_reminder(messages: list[dict], extra: str) -> None:
    """Append a ``<system-reminder>`` user message in-place.

    This is the lightweight way to inject per-turn dynamic context
    (git status, selected lines, skill descriptions, etc.) without
    rebuilding the full system prompt.
    """
    if not extra:
        return
    messages.append({
        "role": "user",
        "content": f"<system-reminder>\n{extra}\n</system-reminder>",
    })
