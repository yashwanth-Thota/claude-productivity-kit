#!/usr/bin/env python3
"""SubagentStop hook — record a finished sub-agent's final output to the shared
agent-scratch store, so sibling/later agents can retrieve it.

Reads the SubagentStop payload (last_assistant_message + agent_type + session_id
+ cwd) and posts it as one note, scoped to the run. Skips trivial outputs and
kit-internal claude -p children. Writes only at completion (no hook fires inside
a sub-agent's loop).
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    payload = json.load(sys.stdin)
except Exception:
    sys.exit(0)

from claude_cli import is_kit_child
if is_kit_child():
    sys.exit(0)

msg = (payload.get("last_assistant_message") or "").strip()
if len(msg) < 40:            # nothing substantive to share
    sys.exit(0)

from agent_scratch_store import post
agent = payload.get("agent_type", "subagent")
post(agent=agent, topic=agent, note=msg[:1500],
     session_id=payload.get("session_id", ""), cwd=payload.get("cwd"))
sys.exit(0)
