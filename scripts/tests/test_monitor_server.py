#!/usr/bin/env python3
"""Hermetic tests for monitor_server's concurrency core — broker fan-out and the
poller turning a real DB insert into a pushed event. No HTTP sockets.

Run: python3 scripts/tests/test_monitor_server.py
"""
import json
import queue
import sqlite3
import sys
import threading
import tempfile
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import monitor_server as srv  # noqa: E402
import monitor_stores as ms   # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


# ── Broker fan-out ───────────────────────────────────────────────────────────
b = srv.Broker()
q1, q2 = b.subscribe(), b.subscribe()
b.publish({"n": 1})
check("broker fans out to all subscribers", q1.get(timeout=1) == {"n": 1} and q2.get(timeout=1) == {"n": 1})

b.unsubscribe(q2)
b.publish({"n": 2})
check("subscriber 1 still receives", q1.get(timeout=1) == {"n": 2})
got = None
try:
    got = q2.get(timeout=0.3)
except queue.Empty:
    pass
check("unsubscribed client receives nothing", got is None)

# ── Poller turns a live insert into a pushed event ───────────────────────────
with tempfile.TemporaryDirectory() as d:
    dbp = Path(d) / "k.db"
    con = sqlite3.connect(dbp)
    con.execute("CREATE TABLE k (id INTEGER PRIMARY KEY AUTOINCREMENT, t TEXT, ts TEXT)")
    con.commit()
    con.close()

    store = ms.SqliteStore("k", "K", dbp, "k", ["t", "ts"], title_key="t", ts_key="ts")
    broker = srv.Broker()
    sub = broker.subscribe()
    cursors = {"k": store.initial_cursor()}
    check("poller starts at current end (cursor 0 on empty db)", cursors["k"] == 0)

    stop = threading.Event()
    t = threading.Thread(target=srv.poller, args=([store], cursors, broker, stop), daemon=True)
    t.start()
    try:
        con = sqlite3.connect(dbp)
        con.execute("INSERT INTO k (t, ts) VALUES ('hello', 'now')")
        con.commit()
        con.close()
        ev = sub.get(timeout=5)
        check("poller pushes the new write", ev["store"] == "k" and ev["title"] == "hello" and ev["cursor"] == 1)
        check("poller advanced the cursor", cursors["k"] == 1)
    finally:
        stop.set()
        t.join(timeout=3)

# ── HTTP endpoints: snapshot + search over a live server on an ephemeral port ─
with tempfile.TemporaryDirectory() as d:
    home = Path(d)
    con = sqlite3.connect(home / "agent-scratch.db")
    con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, topic TEXT, "
                "note TEXT, session_id TEXT, cwd TEXT, ts TEXT)")
    con.execute("INSERT INTO notes (agent, topic, note, ts) VALUES "
                "('main','routing','the findme needle lives here','t1')")
    con.commit(); con.close()

    scon = sqlite3.connect(home / "sessions.db")
    scon.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, "
                 "file_name TEXT, date TEXT, title TEXT, indexed_at TEXT)")
    scon.executemany("INSERT INTO sessions (date, title) VALUES (?,?)",
                     [("2026-07-06 10:00", "a"), ("2026-07-06 14:00", "b"), ("2026-07-04 09:00", "c")])
    scon.commit(); scon.close()

    replays = home / "session-replays"
    replays.mkdir()
    (replays / "2026-07-06_19-46_abc123.md").write_text("# Replay Title\n\nsome **notes**\n")

    stores = ms.build_stores(config={"project_roots": []}, home=home)  # no discovery → hermetic
    srv.Handler.stores = stores
    srv.Handler.broker = srv.Broker()
    srv.Handler.replay_dir = replays
    srv.answer_fn = lambda q, ctx, hist: f"STUB answer (ctx={len(ctx)}, hist={len(hist)})"  # no real Claude
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.Handler)
    port = httpd.server_address[1]
    ht = threading.Thread(target=httpd.serve_forever, daemon=True)
    ht.start()
    try:
        base = f"http://127.0.0.1:{port}"
        snap = json.loads(urllib.request.urlopen(base + "/api/snapshot", timeout=5).read())
        scratch = next(s for s in snap["stores"] if s["key"] == "scratch")
        check("snapshot reports scratch count", scratch["count"] == 1)
        check("snapshot includes discernment event bucket", "discernment" in snap["events"])

        hit = json.loads(urllib.request.urlopen(base + "/api/search?q=findme", timeout=5).read())
        check("search endpoint echoes query", hit["query"] == "findme")
        check("search endpoint finds the note", any(e["store"] == "scratch"
              and "findme" in e["detail"] for e in hit["results"]))

        miss = json.loads(urllib.request.urlopen(base + "/api/search?q=zzznope", timeout=5).read())
        check("search endpoint returns [] on miss", miss["results"] == [])

        # ── /api/replay ──────────────────────────────────────────────────────
        rep = json.loads(urllib.request.urlopen(
            base + "/api/replay?file=2026-07-06_19-46_abc123.md", timeout=5).read())
        check("replay returns markdown for a real file",
              rep["found"] and "Replay Title" in rep["markdown"])
        trav = json.loads(urllib.request.urlopen(
            base + "/api/replay?file=../../../../etc/passwd", timeout=5).read())
        check("replay blocks path traversal", trav["found"] is False)

        # ── /api/activity (heatmap) ──────────────────────────────────────────
        act = json.loads(urllib.request.urlopen(base + "/api/activity", timeout=5).read())
        check("activity groups sessions by day",
              act["sessions_by_day"] == {"2026-07-06": 2, "2026-07-04": 1})
        check("activity reports today", bool(act["today"]))

        # ── /api/discernment (range selector source) ─────────────────────────
        for i in range(5):
            with open(home / "discernment-log.jsonl", "a") as fh:
                fh.write(json.dumps({"composite": i, "product": {"score": i}}) + "\n")
        d2 = json.loads(urllib.request.urlopen(base + "/api/discernment?limit=2", timeout=5).read())
        check("discernment endpoint honors limit", len(d2["events"]) == 2 and d2["total"] == 5)
        check("discernment newest-first with scores in extra",
              d2["events"][0]["extra"]["composite"] == 4)
        dall = json.loads(urllib.request.urlopen(base + "/api/discernment?limit=100000", timeout=5).read())
        check("discernment endpoint caps + returns all available", len(dall["events"]) == 5)

        # ── /api/ask (POST) with stubbed answer ──────────────────────────────
        def post_ask(payload):
            req = urllib.request.Request(base + "/api/ask", data=json.dumps(payload).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
            return json.loads(urllib.request.urlopen(req, timeout=5).read())
        ans = post_ask({"question": "what about routing?", "history": [{"role": "user", "content": "hi"}]})
        check("ask returns the (stubbed) answer", ans["answer"].startswith("STUB answer"))
        check("ask grounds in the matching store", "Agent Scratchpad" in ans["used"])
        check("ask passes history through", "hist=1" in ans["answer"])
        empt = post_ask({"question": "   "})
        check("ask rejects empty question", empt.get("error") == "empty question")
    finally:
        httpd.shutdown()
        ht.join(timeout=3)

# ── pure helpers: context gathering + prompt building ────────────────────────
class _S:
    key = "k"; label = "Knowledge"
    def search(self, q, limit=50):
        return [{"store": "k", "label": "Knowledge", "title": "auth flow",
                 "detail": "uses JWT rotation", "ts": "t1", "extra": {}}] if "auth" in q.lower() else []

ctx = srv.gather_context([_S()], "how does auth work")
check("gather_context finds keyword match", len(ctx) == 1 and ctx[0]["title"] == "auth flow")
check("gather_context empty question → []", srv.gather_context([_S()], "") == [])
prompt = srv.build_ask_prompt("how does auth work?", ctx, [{"role": "user", "content": "prev"}])
check("build_ask_prompt embeds context record", "auth flow" in prompt and "JWT rotation" in prompt)
check("build_ask_prompt embeds question + history", "how does auth work?" in prompt and "prev" in prompt)

# ── graph_payload: memory-server JSONL → {nodes, links} for the graph view ───
with tempfile.TemporaryDirectory() as _gd:
    gf = Path(_gd) / "memory-graph.json"
    gf.write_text("\n".join([
        json.dumps({"type": "entity", "name": "Fix worktree · aaaa", "entityType": "kit:session", "observations": ["date: 2026-07-12"]}),
        json.dumps({"type": "entity", "name": "worktree", "entityType": "kit:topic", "observations": []}),
        json.dumps({"type": "entity", "name": "Alice", "entityType": "person", "observations": ["hand-added"]}),
        json.dumps({"type": "relation", "from": "Fix worktree · aaaa", "to": "worktree", "relationType": "kit:about"}),
        json.dumps({"type": "relation", "from": "Fix worktree · aaaa", "to": "ghost", "relationType": "kit:produced"}),  # dangling
        "{not json}",
    ]) + "\n")
    g = srv.graph_payload(gf)
    names = {n["id"]: n for n in g["nodes"]}
    check("graph_payload parses entities (incl. hand-added non-kit)",
          {"Fix worktree · aaaa", "worktree", "Alice"} <= set(names))
    check("graph_payload strips the kit: type prefix",
          names["Fix worktree · aaaa"]["type"] == "session" and names["worktree"]["type"] == "topic")
    check("graph_payload keeps observations", names["Fix worktree · aaaa"]["obs"] == ["date: 2026-07-12"])
    check("graph_payload keeps a valid link and strips its rel prefix",
          any(l["source"] == "Fix worktree · aaaa" and l["target"] == "worktree" and l["rel"] == "about" for l in g["links"]))
    check("graph_payload drops links with a missing endpoint",
          not any(l["target"] == "ghost" for l in g["links"]))
    check("graph_payload on a missing file → empty graph",
          srv.graph_payload(Path(_gd) / "nope.json") == {"nodes": [], "links": []})

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
