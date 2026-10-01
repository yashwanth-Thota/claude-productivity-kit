#!/usr/bin/env python3
"""Capture a durable lesson when a low-scoring turn is retried and recovers.

The discernment scorer blocks a low-scoring response and asks Claude to retry.
When the retry then PASSES, the mistake→correction encodes a high-signal,
generalizable lesson ("did X, it scored low because Y, the fix was Z") — often
better than a lesson distilled from a routine session summary. This records the
failure on a block, and on the next passing turn distils that delta into a
source_type='insight' row in the central knowledge.db, gated by the same strict
"only if genuinely generalizable" filter so task-specific fixes don't add noise.

Split so the Stop hook stays cheap: mark_blocked / spawn_capture only touch a
small JSON state file (no model, no embeddings). The Haiku distillation +
embedding + store runs in a DETACHED child (the CLI entrypoint below), so it
never blocks the hook. knowledge/embed are imported lazily for the same reason —
the scorer imports this module but must not pay the embed-model import cost.

Usage (CLI, spawned detached by spawn_capture): retry_insight.py <session_id>
"""
from claude_home import CLAUDE_HOME
import json
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
from claude_cli import ask_json  # light import (no model)

PENDING_DIR = CLAUDE_HOME / "retry-pending"
MAX_AGE_S = 900   # a pending block older than 15 min is not a live retry — ignore
MIN_LEN = 20
SNIPPET = 800

LESSON_PROMPT = """\
A first attempt at a task scored LOW on quality; a revised attempt then PASSED.
From the difference between them, extract AT MOST ONE durable, GENERAL lesson
that would help avoid the same mistake in a DIFFERENT project or session.

STRICT rules:
- The lesson must be self-contained and transferable — no reference to this task.
- EXCLUDE anything task-specific (file names, this exact content). If the fix was
  purely local (e.g. "add more detail to this particular answer") with no
  transferable lesson, return an empty array. Empty is usually the right answer.
- Return ONLY a JSON array of 0-1 strings. No prose, no markdown.

WHY THE FIRST ATTEMPT SCORED LOW (evaluator feedback):
{reasons}
{guidance}

FAILED ATTEMPT (excerpt):
{bad}

PASSING ATTEMPT (excerpt):
{good}"""


def _pending_path(session_id: str) -> Path:
    return PENDING_DIR / f"{session_id}.json"


def _load_fresh(session_id: str):
    """Return the pending block dict if present and not stale; prune it otherwise."""
    p = _pending_path(session_id)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text())
    except Exception:
        p.unlink(missing_ok=True)
        return None
    if time.time() - float(d.get("ts", 0)) > MAX_AGE_S:
        p.unlink(missing_ok=True)
        return None
    return d


def mark_blocked(session_id: str, composite: float, scores: dict, response_text: str):
    """Record a blocked (low-scoring) turn as a pending potential-retry. Cheap:
    just writes a small JSON file — safe to call from the Stop hook."""
    if not session_id:
        return
    reasons = {d: scores[d]["reason"] for d in ("product", "process", "performance")
               if isinstance(scores.get(d), dict) and "reason" in scores[d]}
    PENDING_DIR.mkdir(parents=True, exist_ok=True)
    _pending_path(session_id).write_text(json.dumps({
        "composite": composite,
        "guidance": scores.get("retry_guidance", ""),
        "reasons": reasons,
        "bad_snippet": (response_text or "")[:SNIPPET],
        "ts": time.time(),
    }))


def spawn_capture(session_id: str, good_response: str):
    """On a PASSING turn: if a fresh block is pending, attach the passing response
    and spawn the detached distiller. No-op (and no cost) if nothing is pending."""
    if not session_id:
        return
    d = _load_fresh(session_id)
    if not d:
        return
    d["good_snippet"] = (good_response or "")[:SNIPPET]
    _pending_path(session_id).write_text(json.dumps(d))
    try:
        subprocess.Popen([sys.executable, str(SCRIPTS_DIR / "retry_insight.py"), session_id],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:
        pass


def distil_and_store(session_id: str) -> int:
    """Detached worker: turn a recovered retry into a generalizable insight."""
    d = _load_fresh(session_id)
    _pending_path(session_id).unlink(missing_ok=True)  # one-shot regardless of outcome
    if not d or "good_snippet" not in d:
        return 0
    reasons = "; ".join(f"{k}: {v}" for k, v in d.get("reasons", {}).items())
    guidance = d.get("guidance", "")
    guidance = f"Improvement asked for: {guidance}" if guidance else ""
    try:
        out = ask_json(LESSON_PROMPT.format(
            reasons=reasons or "(none recorded)", guidance=guidance,
            bad=d.get("bad_snippet", ""), good=d["good_snippet"]), timeout=60)
    except Exception:
        return 0
    lessons = ([s for s in out if isinstance(s, str) and len(s.strip()) >= MIN_LEN][:1]
               if isinstance(out, list) else [])
    if not lessons:
        return 0
    from knowledge import store  # lazy: only the detached child pays the embed import
    # sid8 to match the rest of the kit (replay filenames, sessions.db, the
    # memory graph all key sessions by the first 8 chars of the session id).
    return store(lessons, source_type="insight", session_id=session_id[:8])


def main():
    if len(sys.argv) < 2:
        sys.exit(0)
    distil_and_store(sys.argv[1])


if __name__ == "__main__":
    main()
