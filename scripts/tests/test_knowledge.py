#!/usr/bin/env python3
"""Hermetic tests for knowledge.py semantic dedup — store()'s near-dup guard and
the dedupe_insights() prune. Embeddings are stubbed with deterministic vectors;
DB is a temp file. Run with the kit python (needs numpy for dedupe):
    /opt/homebrew/bin/python3 scripts/tests/test_knowledge.py
"""
import importlib
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db as kitdb
kn = importlib.import_module("knowledge")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


# Deterministic fake embeddings: same "meaning bucket" → (near-)same vector.
VECS = {"commit": [1.0, 0.0, 0.0],
        "commit-reworded": [0.995, 0.0998, 0.0],   # dist ~0.005 → near-dup of "commit"
        "graph": [0.0, 1.0, 0.0],
        "testing": [0.0, 0.0, 1.0]}
def fake_embed(text):
    t = text.lower()
    if "commit" in t:
        return VECS["commit-reworded"] if "reword" in t else VECS["commit"]
    if "graph" in t:
        return VECS["graph"]
    if "testing" in t:
        return VECS["testing"]     # same bucket for both batch items
    return [0.577, 0.577, 0.577]
kn.embed = fake_embed

with tempfile.TemporaryDirectory() as d:
    tmp_db = Path(d) / "knowledge.db"
    kitdb.KNOWLEDGE_DB = tmp_db     # knowledge_db() connects here
    kn.KNOWLEDGE_DB = tmp_db        # vector_search inside knowledge.py reads here

    # ── store(): semantic near-dup guard ─────────────────────────────────────
    n = kn.store(["Write commit messages to a temp file under bash wrappers"],
                 source_type="insight", session_id="s1")
    check("first fact stores", n == 1)

    # same meaning, different words, different first-5-words (FTS key misses it)
    n = kn.store(["Under bash wrappers, reworded: put the commit message in a temp file"],
                 source_type="insight", session_id="s2")
    check("semantic near-dup (reworded) is skipped across calls", n == 0)

    n = kn.store(["Graphs need explicit typed edges to be traversable"],
                 source_type="insight", session_id="s3")
    check("semantically distinct fact stores", n == 1)

    # same-batch near-dup: second item duplicates the first within one call
    n = kn.store(["Testing every new function keeps regressions visible",
                  "Testing (reworded) each new function keeps regressions visible... wait"],
                 source_type="insight", session_id="s4")
    check("same-batch near-dup collapsed to one", n == 1)

    # ── dedupe_insights(): prune pre-existing near-dups ──────────────────────
    conn = kn.knowledge_db()
    # plant a legacy near-duplicate directly (bypassing store's guard)
    conn.execute("INSERT INTO knowledge (source_type, fact, embedding, session_id) "
                 "VALUES ('insight', 'legacy commit dup', ?, 's9')",
                 (kn.vec_to_json(VECS["commit-reworded"]),))
    conn.commit()
    before = conn.execute("SELECT COUNT(*) FROM knowledge WHERE source_type='insight'").fetchone()[0]

    kept_dry, rm_dry = kn.dedupe_insights(dry_run=True)
    after_dry = conn.execute("SELECT COUNT(*) FROM knowledge WHERE source_type='insight'").fetchone()[0]
    check("dry-run reports a removal but deletes nothing",
          rm_dry >= 1 and after_dry == before)

    kept, removed = kn.dedupe_insights()
    after = conn.execute("SELECT COUNT(*) FROM knowledge WHERE source_type='insight'").fetchone()[0]
    check("dedupe removes the planted near-dup", removed >= 1 and after == before - removed)
    check("dedupe keeps the earliest of each cluster",
          conn.execute("SELECT COUNT(*) FROM knowledge WHERE fact LIKE 'Write commit%'").fetchone()[0] == 1
          and conn.execute("SELECT COUNT(*) FROM knowledge WHERE fact = 'legacy commit dup'").fetchone()[0] == 0)
    check("second dedupe run is a no-op (idempotent)", kn.dedupe_insights()[1] == 0)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
