#!/bin/bash
# Control the voice-menubar LaunchAgent.
#
#   voice-menubar.sh [start|stop|restart|status|logs [N]]
#
# Defaults to `restart` (which starts it if it isn't running). Wraps the modern
# launchctl domain verbs (bootstrap/bootout/kickstart/print) against the
# gui/<uid> domain so it works whether or not the agent is currently loaded.
set -euo pipefail

LABEL="com.claude.voice-menubar"
PLIST="$HOME/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"
TARGET="${DOMAIN}/${LABEL}"
LOG="/tmp/voice-menubar.log"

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
        echo "✓ Started ${LABEL}"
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
        echo "✓ Restarted ${LABEL}"
    else
        launchctl bootstrap "$DOMAIN" "$PLIST"
        echo "✓ Started ${LABEL} (was not running)"
    fi
}

cmd_status() {
    if is_loaded; then
        echo "✓ ${LABEL} is loaded"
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

case "${1:-restart}" in
    start)   cmd_start ;;
    stop)    cmd_stop ;;
    restart) cmd_restart ;;
    status)  cmd_status ;;
    logs)    shift || true; cmd_logs "${1:-40}" ;;
    -h|--help|help)
        echo "Usage: $(basename "$0") {start|stop|restart|status|logs [N]}"
        ;;
    *)
        echo "Usage: $(basename "$0") {start|stop|restart|status|logs [N]}" >&2
        exit 2
        ;;
esac
