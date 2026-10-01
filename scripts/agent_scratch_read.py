#!/usr/bin/env python3
"""SubagentStart hook — inject recent shared coordination notes into a spawning
sub-agent's context, so parallel workers see each other's findings.

The SubagentStart payload has session_id + cwd but NOT the sub-agent's task text,
so we inject the most recent notes for this run (session_id), falling back to the
project (cwd) — recency, not semantic search. Emits nothing (silent) if there's
nothing to share. Skips kit-internal claude -p children.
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

from agent_scratch_store import recent

sid = payload.get("session_id", "")
cwd = payload.get("cwd", "")
notes = recent(session_id=sid, limit=6) or recent(cwd=cwd, limit=6)
if not notes:
    sys.exit(0)

lines = [f"- ({n['agent']}/{n['topic']}) {n['note'][:220]}" for n in notes]
context = ("Relevant notes from other agents (agent-scratch shared memory) — "
           "use if helpful, ignore if not:\n" + "\n".join(lines))
print(json.dumps({"hookSpecificOutput": {
    "hookEventName": "SubagentStart", "additionalContext": context}}))
