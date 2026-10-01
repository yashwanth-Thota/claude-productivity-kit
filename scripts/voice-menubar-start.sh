#!/usr/bin/env bash
# Start the voice menubar and re-enable auto-start at login.
set -uo pipefail
LABEL="com.claude.voice-menubar"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
UID_NUM="$(id -u)"

launchctl enable "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true
launchctl bootstrap "gui/${UID_NUM}" "$PLIST" 2>/dev/null || \
  launchctl load "$PLIST" 2>/dev/null || true

echo "voice-menubar started and enabled."
