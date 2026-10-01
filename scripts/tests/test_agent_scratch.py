#!/usr/bin/env python3
"""Tests for the agent-scratch store + the SubagentStart/SubagentStop hook scripts.

Store recency + the hook round-trip run under any interpreter (post() degrades to
recency-only if embeddings are unavailable). Semantic read() assertions run only
where sentence-transformers is installed.

Run: python3 scripts/tests/test_agent_scratch.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp())
os.environ["CLAUDE_SCRATCH_DB"] = str(TMP / "scratch.db")
SCRIPTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
import agent_scratch_store as st  # noqa: E402

try:
    import sentence_transformers  # noqa: F401
    HAVE_EMBED = True
except Exception:
    HAVE_EMBED = False

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


def run_hook(script, payload, extra_env=None):
    env = {**os.environ, **(extra_env or {})}
    return subprocess.run([sys.executable, str(SCRIPTS / script)],
                          input=json.dumps(payload), capture_output=True, text=True, env=env)


# --- store: recency + session scoping ---
st.post("worker-1", "auth", "login uses JWT refreshed every 15 minutes", session_id="run-A")
st.post("worker-2", "db", "orders are sharded by customer_id", session_id="run-A")
st.post("worker-3", "auth", "OAuth callback validates the state param", session_id="run-B")

check("recent() returns newest-first", st.recent(limit=5)[0]["note"].startswith("OAuth"))
check("recent() scoped to session_id", len(st.recent(session_id="run-A")) == 2)
check("recent() session scope excludes other runs",
      all("OAuth" not in n["note"] for n in st.recent(session_id="run-A")))

if HAVE_EMBED:
    hits = st.read("how does authentication work", limit=3)
    check("semantic read() surfaces auth notes",
          any("JWT" in h["note"] or "OAuth" in h["note"] for h in hits))

# --- SubagentStop write hook ---
w = run_hook("agent_scratch_write.py", {
    "last_assistant_message": "FINDING: the cache TTL is 300s and evicts LRU",
    "agent_type": "explorer", "session_id": "run-H", "cwd": str(TMP)})
check("write hook exits 0", w.returncode == 0)
check("write hook stored the finding",
      any("cache TTL" in n["note"] for n in st.recent(session_id="run-H")))
check("write hook tags note with agent_type",
      any(n["agent"] == "explorer" for n in st.recent(session_id="run-H")))

before = len(st.recent(session_id="run-H"))
run_hook("agent_scratch_write.py", {"last_assistant_message": "ok", "agent_type": "x", "session_id": "run-H"})
check("write hook skips trivial (<40 char) output", len(st.recent(session_id="run-H")) == before)

check("write hook skips kit-internal child",
      (run_hook("agent_scratch_write.py",
                {"last_assistant_message": "x" * 50, "agent_type": "y", "session_id": "run-K"},
                {"CLAUDE_KIT_CHILD": "1"}), len(st.recent(session_id="run-K")) == 0)[1])

# --- SubagentStart read hook ---
rd = run_hook("agent_scratch_read.py", {"session_id": "run-H", "cwd": str(TMP)})
check("read hook exits 0", rd.returncode == 0)
parsed = json.loads(rd.stdout) if rd.stdout.strip() else {}
hso = parsed.get("hookSpecificOutput", {})
check("read hook emits SubagentStart additionalContext",
      hso.get("hookEventName") == "SubagentStart" and "additionalContext" in hso)
check("read hook injects the stored finding", "cache TTL" in hso.get("additionalContext", ""))
check("read hook silent when no notes for the run",
      run_hook("agent_scratch_read.py", {"session_id": "no-such-run", "cwd": "/no/such"}).stdout.strip() == "")
check("read hook skips kit-internal child",
      run_hook("agent_scratch_read.py", {"session_id": "run-H"}, {"CLAUDE_KIT_CHILD": "1"}).stdout.strip() == "")

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
