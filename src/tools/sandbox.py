import subprocess
from pathlib import Path

WORKDIR = Path.cwd()

# 检测是否为安全路径
def safe_path(p: str) -> Path:
    """Resolve and validate a path stays within the workspace."""
    path = (WORKDIR / p).resolve()
    if not path.is_relative_to(WORKDIR):
        raise ValueError(f"Path escapes workspace: {p}")
    return path


_DANGEROUS = ["rm -rf /", "sudo", "shutdown", "reboot", "> /dev/"]

# 检查是否为危险命令
def check_command(command: str) -> None:
    """Raise ValueError if the command contains dangerous patterns."""
    if any(d in command for d in _DANGEROUS):
        raise ValueError("Dangerous command blocked")
