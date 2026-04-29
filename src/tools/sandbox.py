from pathlib import Path

WORKDIR = Path.cwd()


def safe_path(p: str) -> Path:
    """Resolve and validate a path stays within the workspace."""
    path = (WORKDIR / p).resolve()
    if not path.is_relative_to(WORKDIR):
        raise ValueError(f"Path escapes workspace: {p}")
    return path
