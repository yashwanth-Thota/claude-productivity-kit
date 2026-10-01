#!/bin/bash
# Control the kit-monitor LaunchAgent (live write-monitor backend).
#
#   monitor.sh [start|stop|restart|status|logs [N]|open]
#
# Defaults to `restart` (starts it if not running). Wraps the modern launchctl
# domain verbs (bootstrap/bootout/kickstart/print) against the gui/<uid> domain.
set -euo pipefail

LABEL="com.claude.monitor"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"
TARGET="${DOMAIN}/${LABEL}"
LOG="/tmp/claude-monitor.log"
CONFIG="$HOME/.claude/monitor-config.json"

port() {
    # port from monitor-config.json if present, else default 8787
    python3 - "$CONFIG" <<'PY' 2>/dev/null || echo 8787
import json, sys
try:
    print(int(json.load(open(sys.argv[1])).get("port", 8787)))
except Exception:
    print(8787)
PY
}

is_loaded() {
    launchctl print "$TARGET" >/dev/null 2>&1
}

require_plist() {
    if [ ! -f "$PLIST" ]; then
        echo "✗ LaunchAgent not installed: $PLIST" >&2
        echo "  Install it first:" >&2
        echo "    cp ~/.claude/${LABEL}.plist ~/Library/LaunchAgents/ && bash ~/.claude/setup.sh" >&2
        exit 1
    fi
}

cmd_start() {
    require_plist
    if is_loaded; then
        echo "• ${LABEL} already loaded — kickstarting"
        launchctl kickstart "$TARGET"
    else
        launchctl bootstrap "$DOMAIN" "$PLIST"
        echo "✓ Started ${LABEL} → http://127.0.0.1:$(port)"
    fi
}

cmd_stop() {
    if is_loaded; then
        launchctl bootout "$TARGET"
        echo "✓ Stopped ${LABEL}"
    else
        echo "• ${LABEL} not loaded — nothing to stop"
    fi
}

cmd_restart() {
    require_plist
    if is_loaded; then
        launchctl kickstart -k "$TARGET"
        echo "✓ Restarted ${LABEL} → http://127.0.0.1:$(port)"
    else
        launchctl bootstrap "$DOMAIN" "$PLIST"
        echo "✓ Started ${LABEL} (was not running) → http://127.0.0.1:$(port)"
    fi
}

cmd_status() {
    if is_loaded; then
        echo "✓ ${LABEL} is loaded — http://127.0.0.1:$(port)"
        launchctl print "$TARGET" 2>/dev/null \
            | grep -E "state =|pid =|last exit code =" \
            | sed 's/^[[:space:]]*/  /' || true
    else
        echo "✗ ${LABEL} is not loaded"
    fi
}

cmd_logs() {
    if [ -f "$LOG" ]; then
        tail -n "${1:-40}" "$LOG"
    else
        echo "No log yet at ${LOG}"
    fi
}

cmd_open() {
    open "http://127.0.0.1:$(port)"
}

case "${1:-restart}" in
    start)   cmd_start ;;
    stop)    cmd_stop ;;
    restart) cmd_restart ;;
    status)  cmd_status ;;
    logs)    shift || true; cmd_logs "${1:-40}" ;;
    open)    cmd_open ;;
    -h|--help|help)
        echo "Usage: $(basename "$0") {start|stop|restart|status|logs [N]|open}"
        ;;
    *)
        echo "Usage: $(basename "$0") {start|stop|restart|status|logs [N]|open}" >&2
        exit 2
        ;;
esac
