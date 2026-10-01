#!/usr/bin/env python3
"""Hermetic tests for monitor_stores — cursor tailing + snapshots per store type.

Builds real temp SQLite DBs / JSON files, no server. Run:
    python3 scripts/tests/test_monitor_stores.py
"""
import json
import sqlite3
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import monitor_stores as ms  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


def make_notes_db(path, rows):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, "
                "topic TEXT, note TEXT, session_id TEXT, cwd TEXT, ts TEXT)")
    con.executemany("INSERT INTO notes (agent, topic, note, session_id, cwd, ts) "
                    "VALUES (?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def make_mm_db(path, rows=1):
    """Create a mental-model.db with `rows` rows (0 → schema only, empty)."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE mental_model (id INTEGER PRIMARY KEY, session_id TEXT, "
                "file_name TEXT, date TEXT, title TEXT, summary TEXT, indexed_at TEXT)")
    for i in range(rows):
        con.execute("INSERT INTO mental_model (title, summary) VALUES (?,?)", (f"t{i}", f"s{i}"))
    con.commit()
    con.close()


with tempfile.TemporaryDirectory() as d:
    tmp = Path(d)

    # ── SqliteStore: missing DB is safe ──────────────────────────────────────
    absent = ms.SqliteStore("scratch", "Agent Scratchpad", tmp / "nope.db", "notes",
                            ["agent", "topic", "note"], title_key="topic", detail_key="note")
    check("missing db → cursor 0", absent.initial_cursor() == 0)
    evs, cur = absent.records_after(0)
    check("missing db → no records", evs == [] and cur == 0)
    check("missing db → empty snapshot", absent.snapshot() == [])

    # ── SqliteStore: tailing new rows via cursor ─────────────────────────────
    dbp = str(tmp / "agent-scratch.db")
    make_notes_db(dbp, [("main", "auth", "found bug", "s1", "/p", "t1"),
                        ("sub", "db", "schema note", "s1", "/p", "t2")])
    store = ms.SqliteStore("scratch", "Agent Scratchpad", dbp, "notes",
                          ["agent", "topic", "note", "session_id", "cwd", "ts"],
                          title_key="topic", detail_key="note", ts_key="ts",
                          extra_keys=["agent", "session_id"])
    c0 = store.initial_cursor()
    check("initial cursor = last id", c0 == 2)
    evs, c1 = store.records_after(c0)
    check("no new rows after initial cursor", evs == [] and c1 == 2)

    con = sqlite3.connect(dbp)
    con.execute("INSERT INTO notes (agent, topic, note, session_id, cwd, ts) VALUES "
                "('main','perf','slow query','s1','/p','t3')")
    con.commit()
    con.close()
    evs, c2 = store.records_after(c1)
    check("one new row detected", len(evs) == 1 and c2 == 3)
    e = evs[0]
    check("event normalized fields", e["store"] == "scratch" and e["title"] == "perf"
          and e["detail"] == "slow query" and e["cursor"] == 3)
    check("event carries extra keys", e["extra"] == {"agent": "main", "session_id": "s1"})

    # ── snapshot is newest-first and bounded ─────────────────────────────────
    snap = store.snapshot(limit=2)
    check("snapshot limited + newest first", [x["cursor"] for x in snap] == [3, 2])
    check("count reflects all rows", store.count() == 3)
    check("missing db count = 0", absent.count() == 0)

    # ── ContractsStore: mtime cursor + goals detail ──────────────────────────
    cdir = tmp / "session-contracts"
    cdir.mkdir()
    (cdir / "a.json").write_text(json.dumps({"session_title": "Feature A", "product": "ship",
                                             "process": "TDD", "ts": "2026-01-01"}))
    contracts = ms.ContractsStore(cdir)
    base = contracts.initial_cursor()
    time.sleep(0.02)
    (cdir / "b.json").write_text(json.dumps({"session_title": "Feature B", "product": "fix"}))
    evs, _ = contracts.records_after(base)
    check("new contract file detected", len(evs) == 1 and evs[0]["title"] == "Feature B")
    check("contract goals in detail", "product: ship" in contracts.snapshot()[-1]["detail"])
    check("contract snapshot newest-first", contracts.snapshot()[0]["title"] == "Feature B")

    # ── JsonlStore: line-count cursor + normalize ────────────────────────────
    log = tmp / "discernment-log.jsonl"
    log.write_text(json.dumps({"composite": 6.5, "model": "m", "product": {"score": 7},
                               "process": {"score": 6}, "ts": "t"}) + "\n")
    disc = ms.JsonlStore("discernment", "Discernment", log, ms._discernment_norm)
    c = disc.initial_cursor()
    check("jsonl initial cursor = line count", c == 1)
    with open(log, "a") as f:
        f.write(json.dumps({"composite": 8, "model": "m", "performance": {"score": 9}}) + "\n")
    evs, c2 = disc.records_after(c)
    check("new jsonl line detected", len(evs) == 1 and c2 == 2)
    check("jsonl normalize title/detail", evs[0]["title"] == "composite 8"
          and "performance 9" in evs[0]["detail"])
    check("discernment scores exposed in extra (for trend chart)",
          evs[0]["extra"]["composite"] == 8 and evs[0]["extra"]["performance"] == 9)

    # malformed line does not crash and still advances the cursor
    with open(log, "a") as f:
        f.write("{not json}\n")
    evs, c3 = disc.records_after(c2)
    check("malformed jsonl skipped, cursor advances", evs == [] and c3 == 3)

    # ── build_stores wiring ──────────────────────────────────────────────────
    home = tmp / "home"
    home.mkdir()
    make_mm_db(tmp / "proj" / ".claude" / "mental-model.db", rows=1)          # non-empty → shown
    make_mm_db(tmp / "emptyproj" / ".claude" / "mental-model.db", rows=0)     # empty → hidden
    stores = ms.build_stores(config={"mental_model_dbs": [
        str(tmp / "proj" / ".claude" / "mental-model.db"),
        str(tmp / "emptyproj" / ".claude" / "mental-model.db")]}, home=home)
    keys = [s.key for s in stores]
    check("build_stores includes all base stores",
          {"scratch", "knowledge", "sessions", "contracts", "discernment"} <= set(keys))
    check("build_stores adds a non-empty per-project mental model", "mental-model:proj" in keys)
    check("empty per-project mental model is suppressed", "mental-model:emptyproj" not in keys)
    check("empty user-root mental model is suppressed (no confusing 0 tile)",
          "mental-model" not in keys)
    check("stores are ordered (scratch first)", keys[0] == "scratch")

    # ── user-root mental model: shown only when it actually has rows ──────────
    home_mm = home / "mental-model.db"
    make_mm_db(home_mm, rows=1)
    keys_with_home = [s.key for s in ms.build_stores(config={"project_roots": []}, home=home)]
    check("user-root mental model IS shown once it has rows",
          "mental-model" in keys_with_home)
    home_mm.unlink()  # restore empty state for any later assertions

    # ── search across stores ──────────────────────────────────────────────────
    check("SqliteStore.search matches title/detail",
          [e["title"] for e in store.search("slow")] == ["perf"])
    check("SqliteStore.search is case-insensitive", len(store.search("SCHEMA")) == 1)
    check("SqliteStore.search miss → empty", store.search("nomatch") == [])
    check("ContractsStore.search matches", len(contracts.search("Feature A")) == 1)
    check("JsonlStore.search matches score model", len(disc.search("composite 8")) == 1)
    merged = ms.search_stores([store, contracts, disc], "schema")
    check("search_stores merges + finds scratch note", any(e["store"] == "scratch" for e in merged))
    check("search_stores empty query → []", ms.search_stores(stores, "  ") == [])

    # ── daily_counts (heatmap source) ────────────────────────────────────────
    sdb = str(tmp / "sessions.db")
    scon = sqlite3.connect(sdb)
    scon.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY, date TEXT)")
    scon.executemany("INSERT INTO sessions (date) VALUES (?)",
                     [("2026-07-06 10:00",), ("2026-07-06 14:00",), ("2026-07-05 09:00",)])
    scon.commit(); scon.close()
    sess = ms.SqliteStore("sessions", "Sessions", sdb, "sessions", ["date"])
    dc = sess.daily_counts("date")
    check("daily_counts groups by day", dc == {"2026-07-06": 2, "2026-07-05": 1})
    check("daily_counts missing db → {}",
          ms.SqliteStore("x", "X", tmp / "no.db", "sessions", ["date"]).daily_counts("date") == {})

    # ── mental-model auto-discovery ──────────────────────────────────────────
    proj_root = tmp / "projroot"
    (proj_root / "repoA" / ".claude").mkdir(parents=True)
    (proj_root / "grp" / "repoB" / ".claude").mkdir(parents=True)
    for p in [proj_root / "repoA" / ".claude" / "mental-model.db",
              proj_root / "grp" / "repoB" / ".claude" / "mental-model.db"]:
        make_mm_db(p, rows=1)  # non-empty so they earn a tile under suppress-empty
    disc_dbs = ms.discover_mental_model_dbs([str(proj_root)], home)
    check("discovery finds repo directly under root", any(p.endswith("repoA/.claude/mental-model.db") for p in disc_dbs))
    check("discovery finds repo under a grouping dir", any(p.endswith("repoB/.claude/mental-model.db") for p in disc_dbs))
    # a mental-model.db living inside the kit's own tree must not be double-counted
    (home / "nested" / ".claude").mkdir(parents=True)
    (home / "nested" / ".claude" / "mental-model.db").write_text("")
    check("discovery skips the kit's own home tree",
          ms.discover_mental_model_dbs([str(home)], home) == [])
    auto = ms.build_stores(config={"project_roots": [str(proj_root)]}, home=home)
    autokeys = [s.key for s in auto]
    check("build_stores auto-registers discovered projects",
          "mental-model:repoA" in autokeys and "mental-model:repoB" in autokeys)

    # ── indexing_health (verify-indexing signal) ─────────────────────────────
    hh = tmp / "hh"
    (hh / "session-replays").mkdir(parents=True)
    hcon = sqlite3.connect(hh / "sessions.db")
    hcon.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY, session_id TEXT, "
                 "file_name TEXT, date TEXT, title TEXT, embedding TEXT, indexed_at TEXT)")
    hcon.executemany("INSERT INTO sessions (session_id, indexed_at) VALUES (?,?)",
                     [("aaaaaaaa", "2026-07-12 10:00:00"), ("bbbbbbbb", "2026-07-12 12:00:00")])
    hcon.commit(); hcon.close()
    for name in ("2026-07-12_10-00_aaaaaaaa.md", "2026-07-12_12-00_bbbbbbbb.md",
                 "2026-07-12_13-00_cccccccc.md"):  # last sid is NOT in sessions.db
        (hh / "session-replays" / name).write_text("# x")
    health = ms.indexing_health(hh)
    check("indexing_health counts replays whose sid is absent from sessions.db",
          health["unindexed_replays"] == 1)
    check("indexing_health ok=False when there is a gap", health["ok"] is False)
    check("indexing_health reports the latest indexed_at",
          health["last_indexed"] == "2026-07-12 12:00:00")
    check("indexing_health computes a numeric age in hours",
          isinstance(health["age_hours"], float))
    (hh / "session-replays" / "2026-07-12_13-00_cccccccc.md").unlink()
    # synthetic non-session docs must not be mistaken for unindexed replays
    (hh / "session-replays" / "2026-07-12_weekly.md").write_text("# weekly")
    (hh / "session-replays" / "2026-07-12_13-00_17ab8905_ondemand.md").write_text("# brief")
    h2 = ms.indexing_health(hh)
    check("indexing_health ignores *_weekly / *_ondemand synthetic docs",
          h2["ok"] is True and h2["unindexed_replays"] == 0)
    check("indexing_health tolerates a missing home",
          ms.indexing_health(tmp / "nope-home")["unindexed_replays"] == 0)

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
