#!/usr/bin/env python3
"""
Shared DB helpers for personal sessions.db and per-project mental-model.db.
Uses stdlib sqlite3 (FTS5 built into macOS SQLite) + JSON blob embeddings.

Personal DB:  ~/.claude/sessions.db
  - sessions      — metadata + JSON embedding
  - sessions_fts  — FTS5 virtual table for keyword search

Project DB:   <project-root>/.claude/mental-model.db
  - mental_model      — metadata + JSON embedding
  - mental_model_fts  — FTS5 virtual table
"""
from claude_home import CLAUDE_HOME
import json
import math
import sqlite3
from pathlib import Path
from typing import Optional

PERSONAL_DB  = CLAUDE_HOME / "sessions.db"
KNOWLEDGE_DB = CLAUDE_HOME / "knowledge.db"

# The kit itself lives in ~/.claude (a git repo), so it must never be picked as a
# project root — doing so produced a nested ~/.claude/.claude/mental-model.db.
_NON_PROJECT_ROOTS = {Path.home(), CLAUDE_HOME}


def find_project_root(cwd: Path) -> Optional[Path]:
    """Nearest ancestor of cwd marked by .git or .claude, excluding $HOME and ~/.claude."""
    for parent in [cwd] + list(cwd.parents):
        if parent in _NON_PROJECT_ROOTS:
            continue
        if (parent / ".git").exists() or (parent / ".claude").exists():
            return parent
        if parent == parent.parent:
            break
    return None


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def _init_personal(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS sessions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT NOT NULL,
            file_name   TEXT NOT NULL UNIQUE,
            date        TEXT NOT NULL,
            title       TEXT,
            embedding   TEXT,
            indexed_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS sessions_fts USING fts5(
            session_id,
            file_name,
            date,
            title,
            content,
            content='',
            contentless_delete=1
        );
    """)
    conn.commit()


def _init_project(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS mental_model (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id  TEXT NOT NULL,
            file_name   TEXT NOT NULL,
            date        TEXT NOT NULL,
            title       TEXT,
            summary     TEXT,
            embedding   TEXT,
            indexed_at  TEXT DEFAULT (datetime('now'))
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS mental_model_fts USING fts5(
            session_id,
            file_name,
            date,
            title,
            content,
            content='',
            contentless_delete=1
        );
    """)
    conn.commit()


def _init_knowledge(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS knowledge (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            source_url  TEXT,
            source_type TEXT NOT NULL DEFAULT 'web',
            fact        TEXT NOT NULL,
            embedding   TEXT,
            session_id  TEXT,
            added_at    TEXT DEFAULT (datetime('now'))
        );

        CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
            source_url,
            source_type,
            fact,
            content='',
            contentless_delete=1
        );
    """)
    conn.commit()


def knowledge_db() -> sqlite3.Connection:
    KNOWLEDGE_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(str(KNOWLEDGE_DB))
    _init_knowledge(conn)
    return conn


def personal_db() -> sqlite3.Connection:
    PERSONAL_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(str(PERSONAL_DB))
    _init_personal(conn)
    return conn


def project_db(project_root: Path) -> sqlite3.Connection:
    db_path = project_root / ".claude" / "mental-model.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(str(db_path))
    _init_project(conn)
    return conn


def vec_to_json(embedding: list) -> str:
    return json.dumps(embedding)


def cosine_distance(a: list, b_json: str) -> float:
    """Cosine distance in [0, 2]. 0 = identical."""
    b = json.loads(b_json)
    dot = sum(x * y for x, y in zip(a, b))
    mag_a = math.sqrt(sum(x * x for x in a))
    mag_b = math.sqrt(sum(x * x for x in b))
    if mag_a == 0 or mag_b == 0:
        return 2.0
    return 1.0 - (dot / (mag_a * mag_b))


def vector_search(db_path, table: str, query_vec: list, k: int = 5,
                  cols=("date", "title", "summary")):
    """Top-k rows of `table` by cosine distance to `query_vec`, returned as
    [(distance, {col: value}), ...] sorted nearest-first.

    Uses the Turso engine's native ``vector_distance_cos`` over the existing
    TEXT ``embedding`` column — no schema change, top-k computed in-engine.
    Falls back to stdlib sqlite3 + the pure-Python cosine when pyturso isn't
    installed, so the kit stays portable.
    """
    col_sql = ", ".join(cols)
    qjson = json.dumps(query_vec)
    try:
        import turso
        cur = turso.connect(str(db_path)).cursor()
        rows = cur.execute(
            f"SELECT {col_sql}, vector_distance_cos(vector32(embedding), vector32(?)) AS _d "
            f"FROM {table} WHERE embedding IS NOT NULL ORDER BY _d LIMIT ?",
            (qjson, k),
        ).fetchall()
        return [(row[-1], dict(zip(cols, row[:-1]))) for row in rows]
    except Exception:
        conn = _connect(str(db_path))
        scored = [
            (cosine_distance(query_vec, row["embedding"]), {c: row[c] for c in cols})
            for row in conn.execute(
                f"SELECT {col_sql}, embedding FROM {table} WHERE embedding IS NOT NULL"
            ).fetchall()
        ]
        scored.sort(key=lambda x: x[0])
        return scored[:k]
