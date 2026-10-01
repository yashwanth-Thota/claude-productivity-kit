#!/usr/bin/env python3
"""Hermetic tests for retry_insight — block→recover→lesson capture.

No network / no embeddings: ask_json, knowledge.store and subprocess.Popen are
stubbed. Run: python3 scripts/tests/test_retry_insight.py
"""
import importlib
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
ri = importlib.import_module("retry_insight")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


ri.PENDING_DIR = Path(tempfile.mkdtemp())

SCORES = {"product": {"score": 4, "reason": "missed the goal"},
          "process": {"score": 5, "reason": "weak reasoning"},
          "performance": {"score": 6, "reason": "too verbose"},
          "retry_guidance": "be specific and concise"}

# ── mark_blocked records the failure context ─────────────────────────────────
ri.mark_blocked("s1", 5.0, SCORES, "the bad response text")
p1 = ri.PENDING_DIR / "s1.json"
d = json.loads(p1.read_text())
check("mark_blocked records composite, reasons, bad snippet",
      d["composite"] == 5.0 and d["reasons"]["product"] == "missed the goal"
      and d["bad_snippet"] == "the bad response text")
check("mark_blocked records the retry guidance", d["guidance"] == "be specific and concise")
check("_load_fresh returns a fresh pending", ri._load_fresh("s1") is not None)

# ── stale pending is pruned ──────────────────────────────────────────────────
d["ts"] = time.time() - (ri.MAX_AGE_S + 10)
p1.write_text(json.dumps(d))
check("_load_fresh prunes and ignores a stale pending",
      ri._load_fresh("s1") is None and not p1.exists())

# ── spawn_capture: no-op without a pending; attaches + spawns with one ────────
spawned = []
ri.subprocess.Popen = lambda *a, **k: spawned.append(a)
ri.spawn_capture("nope", "good text")
check("spawn_capture no-ops (no spawn) when nothing is pending", spawned == [])

ri.mark_blocked("s2", 5.5, SCORES, "bad v2")
ri.spawn_capture("s2", "good v2 response")
d2 = json.loads((ri.PENDING_DIR / "s2.json").read_text())
check("spawn_capture attaches the passing response", d2.get("good_snippet") == "good v2 response")
check("spawn_capture spawns the detached distiller", len(spawned) == 1)

# ── distil_and_store: recovered retry → insight, pending cleared ─────────────
import knowledge
stored = {}
def fake_store(facts, source_url="", source_type="web", session_id=""):
    stored.update(facts=facts, type=source_type, sid=session_id)
    return len(facts)
knowledge.store = fake_store

ri.ask_json = lambda *a, **k: ["A durable, transferable lesson long enough to keep around."]
SID3 = "s3-full-uuid-4444-5555"   # hooks hand us the full session uuid
ri.mark_blocked(SID3, 5.0, SCORES, "bad v3")
ri.spawn_capture(SID3, "good v3 response")
n = ri.distil_and_store(SID3)
check("distil_and_store stores the lesson as an insight, keyed by sid8",
      n == 1 and stored["type"] == "insight" and stored["sid"] == SID3[:8])
check("distil_and_store clears the pending file after capture",
      not (ri.PENDING_DIR / "s3.json").exists())

# ── distil_and_store: no generalizable lesson → nothing stored ───────────────
stored.clear()
ri.ask_json = lambda *a, **k: []
ri.mark_blocked("s4", 5.0, SCORES, "bad v4"); ri.spawn_capture("s4", "good v4")
check("distil_and_store stores nothing when the model returns no lesson",
      ri.distil_and_store("s4") == 0 and stored == {})

# ── distil_and_store: block that never recovered (no good_snippet) → 0 ───────
ri.mark_blocked("s5", 5.0, SCORES, "bad v5")  # no spawn_capture → no good_snippet
check("distil_and_store no-ops when the block never recovered",
      ri.distil_and_store("s5") == 0)
check("distil_and_store no-ops with no pending at all",
      ri.distil_and_store("does-not-exist") == 0)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
