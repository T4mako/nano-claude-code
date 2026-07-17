#!/usr/bin/env sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)

if command -v python3 >/dev/null 2>&1; then
  PYTHON=python3
elif command -v python >/dev/null 2>&1; then
  PYTHON=python
else
  echo "Python was not found. Install Python 3.10+ and try again." >&2
  exit 1
fi

echo "[ncc] Installing from $PROJECT_ROOT"
"$PYTHON" -m pip install --user -e "$PROJECT_ROOT"

USER_BASE=$("$PYTHON" -m site --user-base)
BIN_DIR="$USER_BASE/bin"

if [ ! -d "$BIN_DIR" ]; then
  echo "Python user bin directory was not found: $BIN_DIR" >&2
  exit 1
fi

case ":$PATH:" in
  *":$BIN_DIR:"*)
    echo "[ncc] PATH already contains: $BIN_DIR"
    ;;
  *)
    PROFILE=""
    if [ -n "${ZSH_VERSION:-}" ]; then
      PROFILE="$HOME/.zshrc"
    elif [ -n "${BASH_VERSION:-}" ]; then
      PROFILE="$HOME/.bashrc"
    elif [ -f "$HOME/.profile" ]; then
      PROFILE="$HOME/.profile"
    else
      PROFILE="$HOME/.profile"
    fi

    MARKER="# nano-claude-code user bin"
    if [ ! -f "$PROFILE" ] || ! grep -F "$MARKER" "$PROFILE" >/dev/null 2>&1; then
      {
        echo ""
        echo "$MARKER"
        echo "export PATH=\"\$PATH:$BIN_DIR\""
      } >> "$PROFILE"
      echo "[ncc] Added to PATH in $PROFILE: $BIN_DIR"
    else
      echo "[ncc] PATH marker already exists in $PROFILE"
    fi

    export PATH="$PATH:$BIN_DIR"
    ;;
esac

if command -v ncc >/dev/null 2>&1; then
  echo "[ncc] Installed successfully."
  echo "[ncc] Run: ncc"
else
  echo "ncc was installed, but this shell cannot find it yet." >&2
  echo "Open a new terminal, or run: export PATH=\"\$PATH:$BIN_DIR\"" >&2
fi
