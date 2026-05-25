#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.evelyn.flight-watcher.plist"
PYTHON="$ROOT_DIR/.venv/bin/python"
RUNNER="$ROOT_DIR/run_flight_watcher.sh"

if [[ ! -x "$PYTHON" ]]; then
  echo "Missing virtualenv python at $PYTHON"
  echo "Run: python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt"
  exit 1
fi
if [[ ! -x "$RUNNER" ]]; then
  echo "Missing executable runner at $RUNNER"
  echo "Run: chmod +x run_flight_watcher.sh"
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents" "$ROOT_DIR/logs"

cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.evelyn.flight-watcher</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$RUNNER</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$ROOT_DIR</string>
  <key>RunAtLoad</key>
  <true/>
  <key>StartInterval</key>
  <integer>3600</integer>
  <key>StandardOutPath</key>
  <string>$ROOT_DIR/logs/flight-watcher.log</string>
  <key>StandardErrorPath</key>
  <string>$ROOT_DIR/logs/flight-watcher.err.log</string>
</dict>
</plist>
PLIST

echo "Installed $PLIST"
echo "Start with: launchctl load $PLIST"
