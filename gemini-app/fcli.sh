#!/usr/bin/env sh
# Fast zero-overhead POSIX launcher for Flight Monitor CLI (macOS / Linux / Git Bash)
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
CLI="$SCRIPT_DIR/.agents/skills/flight-monitor/scripts/flight_cli.py"

if [ -x "$SCRIPT_DIR/.venv/bin/python" ]; then
  exec "$SCRIPT_DIR/.venv/bin/python" -B -X utf8 "$CLI" "$@"
elif [ -x "$SCRIPT_DIR/.venv/Scripts/python.exe" ]; then
  exec "$SCRIPT_DIR/.venv/Scripts/python.exe" -B -X utf8 "$CLI" "$@"
else
  exec uv run --project "$SCRIPT_DIR" python -B -X utf8 "$CLI" "$@"
fi
