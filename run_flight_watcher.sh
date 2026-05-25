#!/usr/bin/env bash
set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="$ROOT_DIR/logs"
mkdir -p "$LOG_DIR"

{
  echo "==== $(date '+%Y-%m-%d %H:%M:%S') starting flight watcher ===="
  cd "$ROOT_DIR" || exit 78
  export DEVELOPER_DIR="/Applications/Xcode.app/Contents/Developer"
  export PYTHONUNBUFFERED=1
  export FLIGHT_WATCHER_LOG_TO_STDOUT=0
  exec "$ROOT_DIR/.venv/bin/python" "$ROOT_DIR/flight_watcher.py" --once
} >> "$LOG_DIR/flight-watcher.log" 2>> "$LOG_DIR/flight-watcher.err.log"
