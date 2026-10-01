#!/usr/bin/env python3
"""Hermetic tests for memory_graph_dump — kit stores → memory-server JSONL graph,
with hand-added (non-kit) nodes preserved across rebuilds.

Builds real temp SQLite DBs / files, no network. Run:
    python3 scripts/tests/test_memory_graph_dump.py
"""
import importlib
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
mg = importlib.import_module("memory_graph_dump")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


with tempfile.TemporaryDirectory() as d:
    tmp = Path(d)
    home = tmp / "home"; home.mkdir()
    (home / "session-contracts").mkdir()
    (home / "session-replays").mkdir()

    # sessions.db — two similar sessions (embedding sim 0.9 → related), one
    # pure-chat (skipped), one isolated with nothing linking to it (dropped)
    scon = sqlite3.connect(home / "sessions.db")
    scon.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY, session_id TEXT, "
                 "file_name TEXT, date TEXT, title TEXT, embedding TEXT, indexed_at TEXT)")
    scon.executemany("INSERT INTO sessions (session_id, date, title, embedding) VALUES (?,?,?,?)",
                     [("aaaaaaaa", "2026-07-12 10:00", "Fix worktree nesting", json.dumps([1.0, 0.0])),
                      ("bbbbbbbb", "2026-07-12 11:00", "Voice menubar bugs", json.dumps([0.9, 0.435889894354])),
                      ("cccccccc", "2026-07-12 12:00", "general conversation", json.dumps([1.0, 0.0])),
                      ("eeeeeeee", "2026-07-12 13:00", "Isolated orphan work", json.dumps([0.0, 1.0]))])
    scon.commit(); scon.close()

    # contract for aaaaaaaa with topics; a skipped one that must be ignored
    (home / "session-contracts" / "aaaaaaaa-1111-2222.json").write_text(json.dumps(
        {"session_title": "Fix worktree", "domain_keywords": ["worktree", "git"]}))
    (home / "session-contracts" / "bbbbbbbb-3333-4444.json").write_text(json.dumps(
        {"_skipped": True, "domain_keywords": ["ignored"]}))

    # knowledge.db — one insight produced in aaaaaaaa
    kcon = sqlite3.connect(home / "knowledge.db")
    kcon.execute("CREATE TABLE knowledge (id INTEGER PRIMARY KEY, source_url TEXT, "
                 "source_type TEXT, fact TEXT, embedding TEXT, session_id TEXT, added_at TEXT)")
    kcon.execute("INSERT INTO knowledge (source_type, fact, session_id) VALUES "
                 "('insight', 'Prefer file-based commit messages under a bash wrapper', 'aaaaaaaa')")
    kcon.execute("INSERT INTO knowledge (source_type, fact, session_id) VALUES "
                 "('web', 'AgentFS is copy-on-write', 'aaaaaaaa')")  # non-insight, must NOT node
    kcon.commit(); kcon.close()

    # project mental-model db containing bbbbbbbb
    proj_root = tmp / "projroot"
    (proj_root / "myproj" / ".claude").mkdir(parents=True)
    pcon = sqlite3.connect(proj_root / "myproj" / ".claude" / "mental-model.db")
    pcon.execute("CREATE TABLE mental_model (id INTEGER PRIMARY KEY, session_id TEXT, "
                 "file_name TEXT, date TEXT, title TEXT, summary TEXT, indexed_at TEXT)")
    pcon.execute("INSERT INTO mental_model (session_id, title) VALUES ('bbbbbbbb', 't')")
    pcon.commit(); pcon.close()

    entities, relations = mg.build_graph(
        sessions_db=home / "sessions.db",
        knowledge_db_path=home / "knowledge.db",
        contracts_dir=home / "session-contracts",
        project_roots=[str(proj_root)],
        home=home,
    )

    names = set(entities)
    etypes = {n: e["entityType"] for n, e in entities.items()}
    rels = {(r["from"], r["to"], r["relationType"]) for r in relations}
    sA = "Fix worktree nesting · aaaaaaaa"
    sB = "Voice menubar bugs · bbbbbbbb"

    check("real sessions become kit:session nodes",
          sA in names and etypes[sA] == "kit:session")
    check("general-conversation session is skipped",
          not any("cccccccc" in n for n in names))
    check("topic nodes created from domain_keywords",
          "worktree" in names and etypes["worktree"] == "kit:topic")
    check("skipped contract's keywords are ignored", "ignored" not in names)
    check("session→topic 'about' edge", (sA, "worktree", "kit:about") in rels)
    check("insight becomes a kit:insight node",
          "Prefer file-based commit messages under a bash wrapper" in names)
    check("non-insight knowledge is NOT a node", "AgentFS is copy-on-write" not in names)
    check("session→insight 'produced' edge",
          (sA, "Prefer file-based commit messages under a bash wrapper", "kit:produced") in rels)
    check("project node + session→project edge",
          "myproj" in names and (sB, "myproj", "kit:in_project") in rels)
    check("related_to derived from session embeddings (sim 0.9 → linked)",
          (sA, sB, "kit:related_to") in rels or (sB, sA, "kit:related_to") in rels)
    check("related_to is one canonical edge per pair, not both directions",
          ((sA, sB, "kit:related_to") in rels) != ((sB, sA, "kit:related_to") in rels))
    check("distant session gets no related_to edge",
          not any("eeeeeeee" in a or "eeeeeeee" in b for a, b, r in rels if r == "kit:related_to"))
    check("unlinked session node is dropped from the graph",
          not any("eeeeeeee" in n for n in names))
    check("linked sessions are kept", sA in names and sB in names)

    # ── merge: hand-added (non-kit) nodes/edges survive a rebuild ─────────────
    mf = home / "memory-graph.json"
    mf.write_text(
        json.dumps({"type": "entity", "name": "Alice", "entityType": "person",
                    "observations": ["hand-added"]}) + "\n"
        + json.dumps({"type": "relation", "from": "Alice", "to": "worktree",
                      "relationType": "interested_in"}) + "\n"
        + json.dumps({"type": "entity", "name": "STALE", "entityType": "kit:session",
                      "observations": []}) + "\n")
    mg.write_graph(entities, relations, mf)
    out = [json.loads(l) for l in mf.read_text().splitlines() if l.strip()]
    out_ents = {o["name"] for o in out if o["type"] == "entity"}
    out_rels = {(o["from"], o["to"], o["relationType"]) for o in out if o["type"] == "relation"}

    check("hand-added entity is preserved", "Alice" in out_ents)
    check("hand-added relation is preserved", ("Alice", "worktree", "interested_in") in out_rels)
    check("stale kit-owned node is rebuilt away", "STALE" not in out_ents)
    check("kit nodes are (re)written alongside manual ones", sA in out_ents)
    check("kit relations only connect existing nodes",
          all(a in out_ents and b in out_ents for a, b, _ in out_rels))

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
