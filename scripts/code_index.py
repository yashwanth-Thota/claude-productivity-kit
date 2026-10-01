#!/usr/bin/env python3
"""Code indexing for agentic code search.

Chunks a repo's source, embeds each chunk, and stores it in
<root>/.claude/code-index.db for HYBRID retrieval: FTS5/BM25 keyword search
(stdlib sqlite3) fused with semantic vector search (db.vector_search — native
Turso vector_distance_cos, Python-cosine fallback) via Reciprocal Rank Fusion.

Incremental: files are hashed; unchanged files are skipped on re-index.

CLI:
    code_index.py index  <root> [--reindex]
    code_index.py search <root> <query...> [--limit N]
"""
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from db import _connect, vector_search
from embed import embed

CODE_EXTS = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".kt", ".go", ".rs",
             ".rb", ".php", ".c", ".h", ".cpp", ".hpp", ".cs", ".scala",
             ".swift", ".sql", ".sh", ".vue"}
SKIP_DIRS = {".git", ".claude", "node_modules", "dist", "build", "target",
             "__pycache__", ".venv", "venv", ".next", "vendor", ".gradle",
             ".idea", "coverage", "out"}
CHUNK_LINES = 60
OVERLAP = 10
MAX_FILE_BYTES = 400_000
RRF_K = 60


def _db(root: Path):
    p = root / ".claude" / "code-index.db"
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = _connect(str(p))
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY, hash TEXT, indexed_at TEXT DEFAULT (datetime('now')));
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT, file TEXT, start_line INT,
            end_line INT, code TEXT, embedding TEXT);
        CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
            code, content='', contentless_delete=1);
        """
    )
    conn.commit()
    return conn, p


def _iter_chunks(lines):
    """Yield (start_line, end_line, text) line-window chunks with overlap."""
    i, n = 0, len(lines)
    while i < n:
        j = min(i + CHUNK_LINES, n)
        yield i + 1, j, "".join(lines[i:j])
        if j >= n:
            break
        i += CHUNK_LINES - OVERLAP


def _source_files(root: Path):
    for f in root.rglob("*"):
        if f.suffix not in CODE_EXTS or not f.is_file():
            continue
        if any(part in SKIP_DIRS for part in f.relative_to(root).parts):
            continue
        yield f


def index(root, reindex: bool = False) -> dict:
    root = Path(root).resolve()
    conn, _ = _db(root)
    seen = changed = nchunks = 0
    for f in _source_files(root):
        try:
            if f.stat().st_size > MAX_FILE_BYTES:
                continue
            data = f.read_text(errors="ignore")
        except Exception:
            continue
        seen += 1
        rel = str(f.relative_to(root))
        h = hashlib.sha256(data.encode("utf-8", "ignore")).hexdigest()[:16]
        row = conn.execute("SELECT hash FROM files WHERE path = ?", (rel,)).fetchone()
        if row and row["hash"] == h and not reindex:
            continue
        changed += 1
        for r in conn.execute("SELECT id FROM chunks WHERE file = ?", (rel,)).fetchall():
            conn.execute("DELETE FROM chunks_fts WHERE rowid = ?", (r["id"],))
        conn.execute("DELETE FROM chunks WHERE file = ?", (rel,))
        for a, b, code in _iter_chunks(data.splitlines(keepends=True)):
            if not code.strip():
                continue
            vec = json.dumps(embed(f"{rel}\n{code[:1500]}"))
            cur = conn.execute(
                "INSERT INTO chunks (file, start_line, end_line, code, embedding) VALUES (?, ?, ?, ?, ?)",
                (rel, a, b, code, vec),
            )
            conn.execute("INSERT INTO chunks_fts (rowid, code) VALUES (?, ?)", (cur.lastrowid, code))
            nchunks += 1
        conn.execute(
            "INSERT INTO files (path, hash) VALUES (?, ?) "
            "ON CONFLICT(path) DO UPDATE SET hash = excluded.hash, indexed_at = datetime('now')",
            (rel, h),
        )
        conn.commit()
    return {"root": str(root), "files_seen": seen, "files_changed": changed, "chunks_written": nchunks}


def _fts_terms(query: str):
    words = [w for w in "".join(c if c.isalnum() else " " for c in query).split() if len(w) > 2]
    return " OR ".join(words[:8])


def search(root, query: str, limit: int = 8) -> list:
    """Hybrid keyword+semantic search, fused with Reciprocal Rank Fusion.
    Returns [{file, start_line, end_line, code}] best-first."""
    root = Path(root).resolve()
    dbp = root / ".claude" / "code-index.db"
    if not dbp.exists():
        return []

    scores, rows = {}, {}

    def add(rank, r):
        key = (r["file"], r["start_line"])
        scores[key] = scores.get(key, 0.0) + 1.0 / (RRF_K + rank)
        rows[key] = {k: r[k] for k in ("file", "start_line", "end_line", "code")}

    conn = _connect(str(dbp))
    terms = _fts_terms(query)
    if terms:
        try:
            kw = conn.execute(
                "SELECT c.file, c.start_line, c.end_line, c.code FROM chunks_fts "
                "JOIN chunks c ON chunks_fts.rowid = c.id WHERE chunks_fts MATCH ? "
                "ORDER BY bm25(chunks_fts) LIMIT ?",
                (terms, limit * 2),
            ).fetchall()
            for rank, r in enumerate(kw):
                add(rank, r)
        except Exception:
            pass

    for rank, (_dist, r) in enumerate(
        vector_search(dbp, "chunks", embed(query), k=limit * 2,
                      cols=("file", "start_line", "end_line", "code"))
    ):
        add(rank, r)

    best = sorted(scores.items(), key=lambda x: -x[1])[:limit]
    return [rows[k] for k, _ in best]


def main():
    args = sys.argv[1:]
    if len(args) < 2 or args[0] not in ("index", "search"):
        print(__doc__)
        sys.exit(1)
    if args[0] == "index":
        reindex = "--reindex" in args
        root = [a for a in args[1:] if not a.startswith("--")][0]
        print(json.dumps(index(root, reindex=reindex), indent=2))
    else:
        root = args[1]
        limit = 8
        if "--limit" in args:
            limit = int(args[args.index("--limit") + 1])
        query = " ".join(a for a in args[2:] if a != "--limit" and not a.isdigit())
        for r in search(root, query, limit):
            print(f"{r['file']}:{r['start_line']}-{r['end_line']}")
            snippet = r["code"].strip().splitlines()[:3]
            for line in snippet:
                print(f"    {line[:100]}")
            print()


if __name__ == "__main__":
    main()
