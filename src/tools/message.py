def normalize_messages(messages: list[dict]) -> list[dict]:
    """Prepare messages for the OpenAI API.

    Drop trailing assistant message with unanswered tool calls.
    Each tool result stays as its own message (required by the API).
    """
    out = [dict(m) for m in messages]

    # Drop trailing assistant message with unanswered tool calls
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
