import json
import os
from datetime import datetime


class _Encoder(json.JSONEncoder):
    """Serialize SDK objects (pydantic, enums) that may appear in tool messages."""

    def default(self, o):
        if hasattr(o, "model_dump"):
            return o.model_dump()
        if hasattr(o, "value") and type(o).__name__ == "str":
            return str(o)
        if hasattr(o, "__dict__"):
            return o.__dict__
        return super().default(o)


def save_log(messages: list, model: str, turn_count: int, log_path: str = "", tools: list | None = None) -> str:
    log_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs")
    os.makedirs(log_dir, exist_ok=True)

    if not log_path:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_path = os.path.join(log_dir, f"{timestamp}.json")

    payload = {"model": model, "turn_count": turn_count, "messages": messages}
    if tools is not None:
        payload["tools"] = tools

    with open(log_path, "w", encoding="utf-8") as f:
        json.dump(
            payload,
            f,
            ensure_ascii=False,
            indent=2,
            cls=_Encoder,
        )

    return log_path
