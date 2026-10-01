#!/usr/bin/env python3
"""
Notification hook — fires when Claude needs permission or is waiting for input.

Writes permission-signal.json with the EXACT notification message, the session
title, and the controlling tty so the voice-menubar overlay can show a precise,
immediate, actionable alert (Allow/Deny keystrokes routed to that tty).

This replaces the old ">12s stale tool" inference, which could neither show the
real message nor fire promptly.
"""
from claude_home import CLAUDE_HOME
import json, os, sys, time, subprocess
from pathlib import Path

HOME         = CLAUDE_HOME
CONTRACTS    = HOME / "session-contracts"
TOOL_RUNNING = HOME / "tool-running.json"
PERM_SIGNAL  = HOME / "permission-signal.json"


def resolve_session_title(session_id: str) -> str:
    if not session_id:
        return "unknown session"
    p = CONTRACTS / f"{session_id}.json"
    if p.exists():
        try:
            t = json.loads(p.read_text()).get("session_title", "")
            if t:
                return t
        except Exception:
            pass
    return session_id[:8] + "…"


def current_tty() -> str:
    """Controlling terminal of this hook == the Claude session's iTerm2 tab."""
    try:
        raw = subprocess.check_output(
            ["ps", "-o", "tty=", "-p", str(os.getpid())],
            text=True, stderr=subprocess.DEVNULL,
        ).strip()
        if raw and raw != "??":
            return raw if raw.startswith("/") else f"/dev/{raw}"
    except Exception:
        pass
    return ""


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    message    = (data.get("message") or "").strip()
    session_id = data.get("session_id", "")
    if not message:
        sys.exit(0)

    # Borrow tool/preview/tty from the PreToolUse signal — but ONLY if it belongs
    # to the same session that fired this notification. tool-running.json is shared
    # across all concurrent sessions, so cross-session data would mislabel the alert
    # and (via tty) misroute Allow/Deny to the wrong terminal.
    tool, preview, tty = "", "", ""
    try:
        if TOOL_RUNNING.exists():
            sig = json.loads(TOOL_RUNNING.read_text())
            same_session = sig.get("session_id") == session_id
            if same_session and time.time() - sig.get("ts", 0) < 120:
                tool    = sig.get("tool", "")
                preview = sig.get("preview", "")
                tty     = sig.get("tty", "")
    except Exception:
        pass

    # The hook's own controlling terminal is always the originating session's tab,
    # so this is the authoritative tty for routing the response.
    tty = current_tty() or tty

    PERM_SIGNAL.write_text(json.dumps({
        "session_id":    session_id,
        "session_title": resolve_session_title(session_id),
        "message":       message,
        "tool":          tool,
        "preview":       preview,
        "tty":           tty,
        # Only "needs permission" messages get Allow/Deny; idle-input ones are info only
        "is_permission": "permission" in message.lower(),
        "ts":            time.time(),
    }))


if __name__ == "__main__":
    main()
