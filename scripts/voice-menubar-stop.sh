#!/usr/bin/env bash
# Stop the voice menubar and keep it stopped — survives Quit and login.
# KeepAlive won't respawn it because the launchd agent is booted out and
# disabled. Bring it back with voice-menubar-start.sh.
set -uo pipefail
LABEL="com.claude.voice-menubar"
UID_NUM="$(id -u)"

launchctl bootout "gui/${UID_NUM}/${LABEL}" 2>/dev/null || \
  launchctl unload "$HOME/Library/LaunchAgents/${LABEL}.plist" 2>/dev/null || true
launchctl disable "gui/${UID_NUM}/${LABEL}" 2>/dev/null || true

echo "voice-menubar stopped and disabled. Restart with voice-menubar-start.sh"
