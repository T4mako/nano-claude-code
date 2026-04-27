def normalize_messages(messages: list[dict]) -> list[dict]:
    """Prepare messages for the OpenAI API.

    Two jobs:
    1. Remove orphaned tool_calls — if the assistant's last message has
       tool_calls but not all of them have matching tool messages, the
       message is incomplete and must be dropped.
    2. Merge consecutive tool messages into a single batch entry so the
       API sees one logical turn instead of many tiny ones.
    """
    out = list(messages)

    # 1. Drop trailing assistant message with unanswered tool calls
    if out and _has_orphaned_calls(out):
        out.pop()

    # 2. Merge consecutive tool messages
    merged = []
    for msg in out:
        if msg["role"] == "tool" and merged and merged[-1]["role"] == "tool":
            prev = merged[-1]
            if isinstance(prev["content"], list):
                prev["content"].extend(msg["content"])
            else:
                prev["content"] = [prev["content"], msg["content"]]
        else:
            merged.append(dict(msg))

    return merged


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
