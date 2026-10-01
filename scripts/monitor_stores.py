#!/usr/bin/env python3
"""Read layer for the kit-monitor service.

Exposes every persistent store the kit writes to (agent scratchpad, knowledge,
sessions, per-project mental models, session contracts/context, discernment log)
behind one uniform interface so the server can (a) render a snapshot and (b) tail
new writes via a monotonic cursor. Pure and dependency-free (stdlib sqlite3/json)
so it can be unit-tested without the HTTP layer.

Each store yields normalized events:
    {store, label, cursor, ts, title, detail, extra}
`cursor` is monotonic per store (row id, file mtime, or line count); passing the
last-seen cursor back to records_after() returns only writes newer than it.
"""
from claude_home import CLAUDE_HOME
import json
import os
import sqlite3
from pathlib import Path


def _event_matches(e, ql):
    hay = " ".join(str(x) for x in
                   [e.get("title"), e.get("detail"), *(e.get("extra") or {}).values()])
    return ql in hay.lower()


class SqliteStore:
    """A store backed by an auto-increment SQLite table (cursor = max row id)."""

    def __init__(self, key, label, db, table, cols, *, id_col="id",
                 title_key=None, detail_key=None, ts_key=None, extra_keys=()):
        self.key, self.label = key, label
        self.db, self.table, self.cols, self.id_col = str(db), table, list(cols), id_col
        self.title_key, self.detail_key, self.ts_key = title_key, detail_key, ts_key
        self.extra_keys = list(extra_keys)

    def _query(self, where, args, order, limit=None):
        if not Path(self.db).exists():
            return []
        try:
            con = sqlite3.connect(self.db)
            con.row_factory = sqlite3.Row
            try:
                sql = f"SELECT {self.id_col} AS _id, {', '.join(self.cols)} FROM {self.table}"
                if where:
                    sql += f" WHERE {where}"
                sql += f" ORDER BY {self.id_col} {order}"
                if limit:
                    sql += f" LIMIT {int(limit)}"
                return [self._event(dict(r)) for r in con.execute(sql, args).fetchall()]
            finally:
                con.close()
        except sqlite3.Error:
            return []

    def _event(self, d):
        return {
            "store": self.key, "label": self.label, "cursor": d["_id"],
            "ts": str(d.get(self.ts_key) or "") if self.ts_key else "",
            "title": str(d.get(self.title_key) or "") if self.title_key else "",
            "detail": str(d.get(self.detail_key) or "") if self.detail_key else "",
            "extra": {k: d.get(k) for k in self.extra_keys},
        }

    def initial_cursor(self):
        rows = self._query("", (), "DESC", 1)
        return rows[0]["cursor"] if rows else 0

    def records_after(self, cursor):
        cur = cursor or 0
        evs = self._query(f"{self.id_col} > ?", (cur,), "ASC")
        return evs, (evs[-1]["cursor"] if evs else cur)

    def snapshot(self, limit=15):
        return self._query("", (), "DESC", limit)   # newest first

    def count(self):
        if not Path(self.db).exists():
            return 0
        try:
            con = sqlite3.connect(self.db)
            try:
                return con.execute(f"SELECT COUNT(*) FROM {self.table}").fetchone()[0]
            finally:
                con.close()
        except sqlite3.Error:
            return 0

    def search(self, query, limit=50):
        like = f"%{query}%"
        where = " OR ".join(f"{c} LIKE ?" for c in self.cols)
        return self._query(where, tuple(like for _ in self.cols), "DESC", limit)

    def daily_counts(self, date_col):
        """{YYYY-MM-DD: rows} grouped by the day part of `date_col` — powers the
        session-activity heatmap."""
        if not Path(self.db).exists():
            return {}
        try:
            con = sqlite3.connect(self.db)
            try:
                rows = con.execute(
                    f"SELECT substr({date_col},1,10) d, COUNT(*) FROM {self.table} "
                    f"WHERE {date_col} IS NOT NULL GROUP BY d").fetchall()
                return {d: c for d, c in rows if d}
            finally:
                con.close()
        except sqlite3.Error:
            return {}


class ContractsStore:
    """Session contracts / context — one JSON file per session (cursor = mtime)."""

    key = "contracts"
    label = "Context / Contracts"

    def __init__(self, directory):
        self.dir = Path(directory)

    def _files(self):
        if not self.dir.exists():
            return []
        return sorted(self.dir.glob("*.json"), key=lambda p: p.stat().st_mtime)

    def _event(self, p):
        try:
            d = json.loads(p.read_text())
        except Exception:
            d = {}
        goals = " · ".join(f"{k}: {d[k]}" for k in ("product", "process", "performance") if d.get(k))
        return {
            "store": self.key, "label": self.label, "cursor": p.stat().st_mtime,
            "ts": str(d.get("ts") or ""),
            "title": str(d.get("session_title") or p.stem),
            "detail": goals,
            "extra": {"file": p.name, "effort": d.get("effort"),
                      "domain": d.get("domain_keywords")},
        }

    def initial_cursor(self):
        fs = self._files()
        return fs[-1].stat().st_mtime if fs else 0.0

    def records_after(self, cursor):
        cur = cursor or 0.0
        evs = [self._event(p) for p in self._files() if p.stat().st_mtime > cur]
        return evs, max([e["cursor"] for e in evs], default=cur)

    def snapshot(self, limit=15):
        return [self._event(p) for p in reversed(self._files()[-limit:])]   # newest first

    def count(self):
        return len(self._files())

    def search(self, query, limit=50):
        ql = query.lower()
        out = []
        for p in reversed(self._files()):
            e = self._event(p)
            if _event_matches(e, ql):
                out.append(e)
            if len(out) >= limit:
                break
        return out


class JsonlStore:
    """Append-only JSONL log (cursor = line count). `normalize(dict)` →
    (title, detail, ts, extra)."""

    def __init__(self, key, label, path, normalize):
        self.key, self.label, self.path, self.normalize = key, label, Path(path), normalize

    def _lines(self):
        if not self.path.exists():
            return []
        return self.path.read_text(errors="ignore").splitlines()

    def _event(self, idx, line):
        try:
            d = json.loads(line)
        except Exception:
            return None
        title, detail, ts, extra = self.normalize(d)
        return {"store": self.key, "label": self.label, "cursor": idx + 1,
                "ts": ts, "title": title, "detail": detail, "extra": extra}

    def initial_cursor(self):
        return len(self._lines())

    def records_after(self, cursor):
        cur = cursor or 0
        lines = self._lines()
        evs = [e for i in range(cur, len(lines)) if (e := self._event(i, lines[i]))]
        return evs, len(lines)

    def snapshot(self, limit=15):
        lines = self._lines()
        start = max(0, len(lines) - limit)
        evs = [e for i in range(start, len(lines)) if (e := self._event(i, lines[i]))]
        return list(reversed(evs))   # newest first

    def count(self):
        return len(self._lines())

    def search(self, query, limit=50):
        ql = query.lower()
        lines = self._lines()
        out = []
        for i in range(len(lines) - 1, -1, -1):
            e = self._event(i, lines[i])
            if e and _event_matches(e, ql):
                out.append(e)
            if len(out) >= limit:
                break
        return out


def _discernment_norm(d):
    comp = d.get("composite")
    title = f"composite {comp}" if comp is not None else "score"
    scores = {}
    for k in ("product", "process", "performance"):
        v = d.get(k)
        if isinstance(v, dict) and v.get("score") is not None:
            scores[k] = v["score"]
    detail = " · ".join(f"{k} {scores[k]}" for k in scores)
    extra = {"composite": comp, **scores, "model": d.get("model")}
    return title, detail, str(d.get("ts") or ""), extra


# Where to look for per-project mental-model.db files. Each root is scanned at
# depth 0-2 (root, root/*, root/*/*), so both flat repos and grouped repos
# (e.g. ~/Projects/<group>/<repo>) are found. Override with config["project_roots"].
DEFAULT_PROJECT_ROOTS = ["~", "~/Desktop", "~/Documents", "~/Projects", "~/dev",
                         "~/code", "~/src", "~/repos", "~/work", "~/git", "~/workspace"]


def discover_mental_model_dbs(roots, home):
    """Find per-project mental-model.db files under `roots`, skipping the kit's
    own tree (home) and git worktrees. Returns resolved paths, sorted."""
    home_res = str(Path(home).expanduser().resolve())
    found = {}
    for r in roots:
        rp = Path(r).expanduser()
        if not rp.exists():
            continue
        for pat in (".claude/mental-model.db", "*/.claude/mental-model.db",
                    "*/*/.claude/mental-model.db"):
            try:
                matches = list(rp.glob(pat))
            except OSError:
                continue
            for m in matches:
                try:
                    mp = str(m.resolve())
                except OSError:
                    continue
                if mp.startswith(home_res + "/") or "/worktrees/" in mp:
                    continue
                found[mp] = mp
    return sorted(found)


def search_stores(stores, query, limit=60):
    """Substring search across every store's content. Returns merged events
    (balanced per store so one busy store can't crowd out the rest)."""
    query = (query or "").strip()
    if not query:
        return []
    per = max(5, limit // max(1, len(stores)))
    out = []
    for s in stores:
        try:
            out.extend(s.search(query, per))
        except Exception:
            pass
    return out[:limit]


def build_stores(config=None, home=None):
    """Construct the ordered list of stores from optional config + $HOME/.claude.

    config keys (all optional): scratch_db, contracts_dir, discernment_log,
    project_roots (dirs scanned for per-project mental-model.db; defaults to
    DEFAULT_PROJECT_ROOTS — set [] to disable auto-discovery),
    mental_model_dbs (extra explicit per-project mental-model.db paths).
    """
    home = Path(home) if home else (CLAUDE_HOME)
    cfg = config or {}

    stores = [
        SqliteStore("scratch", "Agent Scratchpad",
                    cfg.get("scratch_db") or os.environ.get("CLAUDE_SCRATCH_DB") or home / "agent-scratch.db",
                    "notes", ["agent", "topic", "note", "session_id", "cwd", "ts"],
                    title_key="topic", detail_key="note", ts_key="ts",
                    extra_keys=["agent", "session_id"]),
        SqliteStore("knowledge", "Knowledge", home / "knowledge.db", "knowledge",
                    ["source_type", "source_url", "fact", "session_id", "added_at"],
                    title_key="source_type", detail_key="fact", ts_key="added_at",
                    extra_keys=["source_url"]),
        SqliteStore("sessions", "Sessions", home / "sessions.db", "sessions",
                    ["session_id", "file_name", "date", "title", "indexed_at"],
                    title_key="title", detail_key="file_name", ts_key="indexed_at",
                    extra_keys=["date"]),
    ]

    def _norm(p):
        return str(Path(p).expanduser().resolve())

    roots = cfg.get("project_roots", DEFAULT_PROJECT_ROOTS)
    discovered = discover_mental_model_dbs(roots, home)
    configured = [Path(p) for p in cfg.get("mental_model_dbs", [])]

    home_mm = _norm(home / "mental-model.db")
    seen = set()
    for raw in [home / "mental-model.db"] + [Path(p) for p in discovered] + configured:
        rp = _norm(raw)
        if rp in seen:
            continue
        seen.add(rp)
        if rp == home_mm:
            key, label = "mental-model", "Mental Model"
        else:
            proj = Path(rp).parent.parent.name  # <proj>/.claude/mental-model.db
            key, label = f"mental-model:{proj}", f"Mental Model · {proj}"
        mm = SqliteStore(key, label, rp, "mental_model",
                         ["session_id", "file_name", "title", "summary", "indexed_at"],
                         title_key="title", detail_key="summary", ts_key="indexed_at",
                         extra_keys=["file_name"])
        # Skip empty mental-model stores entirely — the user-root global db
        # (empty by design) and stray per-project dbs with no rows both just read
        # as a broken "Mental Model: 0" tile. A store earns a tile once it has
        # content to show.
        if mm.count() == 0:
            continue
        stores.append(mm)

    stores.append(ContractsStore(cfg.get("contracts_dir") or home / "session-contracts"))
    stores.append(JsonlStore("discernment", "Discernment",
                  cfg.get("discernment_log") or home / "discernment-log.jsonl", _discernment_norm))
    return stores


def indexing_health(home=None):
    """At-a-glance 'is session indexing still working?' signal.

    `unindexed_replays` counts replay docs whose 8-char session id is absent from
    sessions.db — a genuine indexing gap. This is distinct from the expected
    replay-count > row-count delta: a session re-saved across turns keeps one
    replay file per session id, and INSERT OR REPLACE dedupes by session id, so a
    healthy store has replay-count ≈ row-count and unindexed_replays == 0.
    """
    from datetime import datetime
    home = Path(home) if home else (CLAUDE_HOME)
    sessions_db = home / "sessions.db"
    replays_dir = home / "session-replays"

    last_indexed, indexed_sids = None, set()
    if sessions_db.exists():
        try:
            con = sqlite3.connect(sessions_db)
            try:
                last_indexed = con.execute("SELECT MAX(indexed_at) FROM sessions").fetchone()[0]
                indexed_sids = {r[0] for r in con.execute("SELECT DISTINCT session_id FROM sessions")}
            finally:
                con.close()
        except sqlite3.Error:
            pass

    unindexed = 0
    if replays_dir.exists():
        for f in replays_dir.glob("*.md"):
            # Canonical session replays are named date_time_sid8 (3 parts). Skip
            # synthetic docs like *_weekly.md / *_ondemand.md, which aren't
            # sessions and are never indexed into sessions.db.
            parts = f.stem.split("_")
            if len(parts) != 3 or len(parts[2]) != 8:
                continue
            if parts[2] not in indexed_sids:
                unindexed += 1

    age_hours = None
    if last_indexed:
        try:
            dt = datetime.strptime(str(last_indexed)[:19], "%Y-%m-%d %H:%M:%S")
            age_hours = round((datetime.now() - dt).total_seconds() / 3600, 1)
        except Exception:
            pass

    return {"last_indexed": last_indexed, "age_hours": age_hours,
            "unindexed_replays": unindexed, "ok": unindexed == 0}
