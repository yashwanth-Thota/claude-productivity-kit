#!/usr/bin/env python3
"""Shared agent-scratch store (no MCP dependency) — used by both the
agent-scratch MCP server and the SubagentStart/SubagentStop hooks.

Notes are scoped by session_id so sibling sub-agents in one multi-agent run see
each other's findings, and by cwd for project-level recall. Retrieval is either
recency (recent(), no embedding — cheap, for hook injection where the sub-agent's
task text isn't available) or semantic (read(), via db.vector_search).
"""
from claude_home import CLAUDE_HOME
import json
import os
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from db import _connect, vector_search
from embed import embed

SCRATCH_DB = Path(os.environ.get("CLAUDE_SCRATCH_DB",
                                 str(CLAUDE_HOME / "agent-scratch.db")))


def _conn():
    SCRATCH_DB.parent.mkdir(parents=True, exist_ok=True)
    con = _connect(str(SCRATCH_DB))
    con.execute(
        "CREATE TABLE IF NOT EXISTS notes ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, agent TEXT, topic TEXT, "
        "note TEXT, cwd TEXT, embedding TEXT, ts TEXT DEFAULT (datetime('now')))"
    )
    # Defensive migration for DBs created before session_id existed.
    try:
        con.execute("ALTER TABLE notes ADD COLUMN session_id TEXT")
    except Exception:
        pass
    con.commit()
    return con


def post(agent: str, topic: str, note: str, session_id: str = "", cwd: str = None) -> int:
    con = _conn()
    try:
        emb = json.dumps(embed(f"{topic}\n{note}"))
    except Exception:
        emb = None   # store recency-only if embedding is unavailable
    cur = con.execute(
        "INSERT INTO notes (session_id, agent, topic, note, cwd, embedding) VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, agent or "main", topic, note, cwd or os.getcwd(), emb),
    )
    con.commit()
    return cur.lastrowid


def read(query: str, topic: str = "", limit: int = 8, session_id: str = "") -> list:
    """Semantic search over notes (embedded ones), with optional topic/session filter."""
    if not SCRATCH_DB.exists():
        return []
    hits = vector_search(SCRATCH_DB, "notes", embed(query), k=limit * 3,
                         cols=("ts", "agent", "topic", "note", "session_id"))
    rows = [r for _d, r in hits
            if (not topic or r.get("topic") == topic)
            and (not session_id or r.get("session_id") == session_id)]
    return rows[:limit]


def recent(session_id: str = "", cwd: str = "", limit: int = 6) -> list:
    """Most-recent notes (no embedding), optionally scoped to a run/project.
    Used by the SubagentStart hook, which has no task text to search on."""
    if not SCRATCH_DB.exists():
        return []
    con = _conn()
    where, args = [], []
    if session_id:
        where.append("session_id = ?"); args.append(session_id)
    if cwd:
        where.append("cwd = ?"); args.append(cwd)
    sql = "SELECT ts, agent, topic, note FROM notes"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY id DESC LIMIT ?"; args.append(limit)
    return [dict(r) for r in con.execute(sql, args).fetchall()]
