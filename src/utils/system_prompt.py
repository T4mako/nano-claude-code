import os
from tools.skills import SKILL_REGISTRY

SYSTEM = (
    f"You are a coding agent at {os.getcwd()} (Windows). "
    "Use Windows-compatible commands (dir, type, findstr, etc.). "
    "Use the todo tool for multi-step work. "
    "Keep exactly one step in_progress when a task has multiple steps. "
    "Refresh the plan as work advances. Prefer tools over prose."
    "\n\nSkills available:\n"
    f"{SKILL_REGISTRY.describe_available()}"
)
