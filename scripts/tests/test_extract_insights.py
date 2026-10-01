#!/usr/bin/env python3
"""Hermetic tests for extract_insights (global lessons → central knowledge.db)
and the insight labelling in session-contract's knowledge injection.

No network: ask_json / store / knowledge.query are stubbed.
Run: python3 scripts/tests/test_extract_insights.py
"""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
ei = importlib.import_module("extract_insights")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


# ── extract(): filtering, capping, empty/garbage handling ────────────────────
ei.ask_json = lambda *a, **k: [
    "A genuinely durable, generalizable lesson worth keeping around.",
    "short",                                   # < MIN_LEN → dropped
    12345,                                     # non-string → dropped
    "Another reusable cross-project workflow lesson that is long enough.",
    "A third lesson long enough to survive the minimum-length filter easily.",
    "A fourth lesson that must be dropped by the MAX_INSIGHTS cap of three.",
]
got = ei.extract("some summary text")
check("extract drops sub-min-length and non-string items",
      "short" not in got and 12345 not in got)
check("extract caps at MAX_INSIGHTS (3)", len(got) == ei.MAX_INSIGHTS)
check("extract keeps the long, valid lessons",
      got[0].startswith("A genuinely durable"))

ei.ask_json = lambda *a, **k: {"not": "a list"}
check("extract returns [] when model output is not a list", ei.extract("x") == [])

def _raise(*a, **k):
    raise RuntimeError("model down")
ei.ask_json = _raise
check("extract returns [] when the model call raises", ei.extract("x") == [])

# ── session_id_from_path ─────────────────────────────────────────────────────
check("session_id parsed from replay filename",
      ei.session_id_from_path(Path("2026-07-12_19-30_b86eb79b.md")) == "b86eb79b")

# ── process_replay: stores with source_type='insight', skips chat, honours empty
stored = {"facts": None, "type": None, "sid": None}
def fake_store(facts, source_url="", source_type="web", session_id=""):
    stored["facts"], stored["type"], stored["sid"] = facts, source_type, session_id
    return len(facts)
ei.store = fake_store

import tempfile
with tempfile.TemporaryDirectory() as d:
    dp = Path(d)

    # real-work replay → stores insights as type 'insight' with the right sid
    ei.ask_json = lambda *a, **k: ["A durable, reusable lesson that is long enough to keep."]
    work = dp / "2026-07-12_19-30_deadbeef.md"
    work.write_text("# Fix worktree nesting\n\n## What Was Done\n- symlinked dbs")
    n = ei.process_replay(work)
    check("process_replay stores extracted lessons", n == 1)
    check("stored under source_type='insight'", stored["type"] == "insight")
    check("stored with the session id from the filename", stored["sid"] == "deadbeef")

    # general-conversation replay → skipped, no store call, no model call
    stored["type"] = None
    ei.ask_json = lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not call the model"))
    chat = dp / "2026-07-12_20-00_cafebabe.md"
    chat.write_text("# general conversation\n\n## Goal\nchit chat")
    check("process_replay skips general-conversation sessions",
          ei.process_replay(chat) == 0 and stored["type"] is None)

    # model returns nothing generalizable → no store call
    ei.ask_json = lambda *a, **k: []
    empty = dp / "2026-07-12_21-00_0badf00d.md"
    empty.write_text("# Routine edit\n\n## What Was Done\n- bumped a version")
    stored["type"] = None
    check("process_replay stores nothing when no lesson is generalizable",
          ei.process_replay(empty) == 0 and stored["type"] is None)

    # missing file → 0, no crash
    check("process_replay tolerates a missing file",
          ei.process_replay(dp / "nope.md") == 0)

# ── injection labelling: insights read as lessons, web facts keep their source
import knowledge
knowledge.query = lambda prompt, top_n=4: [
    {"fact": "drop stale goals, don't header them", "source": "", "type": "insight", "match": "semantic"},
    {"fact": "AgentFS uses copy-on-write overlay", "source": "https://turso", "type": "web", "match": "keyword"},
]
sc = importlib.import_module("session-contract")
inj = sc.get_knowledge_context("anything relevant")
check("insight rendered as a lesson with the 💡 marker",
      "💡 Lesson from past work: drop stale goals, don't header them" in inj)
check("web fact keeps its source annotation",
      "AgentFS uses copy-on-write overlay (https://turso)" in inj)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
