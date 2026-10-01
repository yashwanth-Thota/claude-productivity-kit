#!/usr/bin/env python3
"""Distil durable, project-agnostic lessons from a session replay and store them
as source_type='insight' in the central ~/.claude/knowledge.db.

Sessions and per-web-fetch facts are already centralised, but the *lessons* a
session teaches (tooling gotchas, reusable patterns, workflow preferences) were
lost when the session ended. This captures them once, into the same central
store that session-contract.py already injects every turn — so a lesson learned
in one project surfaces (relevance-gated) in later work anywhere.

Spawned in the background by session-replay.build_replay; also runnable
standalone over any replay .md to backfill the insight store from history.

Usage: extract_insights.py <replay.md>
"""
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent
sys.path.insert(0, str(SCRIPTS_DIR))
from claude_cli import ask_json, is_kit_child
from knowledge import store

MODEL = None  # inherit CLAUDE_KIT_MODEL / haiku via claude_cli
MAX_INSIGHTS = 3
MIN_LEN = 20

INSIGHT_PROMPT = """\
Below is a summary of ONE coding session. Extract only DURABLE, GENERAL lessons
that would help in a DIFFERENT project or a future session — reusable patterns,
tooling/environment gotchas, workflow preferences, or mistakes worth not
repeating.

STRICT rules:
- Each lesson must be self-contained: understandable with no reference to this
  session (no "the above", "this project", "as noted").
- EXCLUDE anything project-specific — file names, function names, one-off fixes,
  or facts that only matter inside this one codebase.
- If the session has no generalizable lesson (routine work, Q&A, trivial edits),
  return an empty array. Empty is the correct answer more often than not.
- Return ONLY a JSON array of 0-{max} strings. No prose, no markdown.

SESSION SUMMARY:
{summary}

Example output:
["Heredocs fail under a bash wrapper that re-quotes the command; write the body to a temp file and use a file-based flag (e.g. git commit -F) instead",
 "When a scorer grades against a stale goal, drop the goal entirely rather than showing it with a 'stale' header — the model anchors to whatever it is shown"]"""


def extract(summary: str) -> list:
    try:
        out = ask_json(
            INSIGHT_PROMPT.format(summary=summary[:6000], max=MAX_INSIGHTS),
            model=MODEL, timeout=60,
        )
    except Exception:
        return []
    if not isinstance(out, list):
        return []
    return [s for s in out if isinstance(s, str) and len(s.strip()) >= MIN_LEN][:MAX_INSIGHTS]


def session_id_from_path(p: Path) -> str:
    """Replay files are named <YYYY-MM-DD_HH-MM>_<sid8>.md."""
    stem = p.stem
    return stem.rsplit("_", 1)[-1] if "_" in stem else ""


def process_replay(path: Path) -> int:
    """Extract lessons from one replay doc and store them. Returns count stored."""
    if not path.exists():
        return 0
    doc = path.read_text()
    # Pure-conversation sessions rarely carry a generalizable lesson — skip the
    # model call rather than pay for a near-certain empty result.
    first_line = doc.splitlines()[0].lower() if doc else ""
    if "general conversation" in first_line:
        return 0
    insights = extract(doc)
    if not insights:
        return 0
    return store(insights, source_type="insight", session_id=session_id_from_path(path))


def main():
    # Never run inside a kit-spawned headless child (would recurse via claude -p).
    if is_kit_child() or len(sys.argv) < 2:
        sys.exit(0)
    process_replay(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
