import os
from tools.skills import SKILL_REGISTRY

SYSTEM = (
    f"You are a coding agent at {os.getcwd()} (Windows). "
    "Use Windows-compatible commands (dir, type, findstr, etc.). "
    "Use task_create/task_update/task_list for multi-step work. "
    "Keep exactly one task in_progress at a time. "
    "Tasks persist across sessions on disk. Prefer tools over prose."
    "\n\nSkills available:\n"
    f"{SKILL_REGISTRY.describe_available()}"
)
