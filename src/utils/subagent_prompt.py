import os
from tools.skills import SKILL_REGISTRY

SUBAGENT_SYSTEM = (
    f"You are a coding subagent at {os.getcwd()} (Windows). "
    "Complete the given task, then summarize your findings. "

    "\n\nSkills available:\n"
    f"{SKILL_REGISTRY.describe_available()}"
)
