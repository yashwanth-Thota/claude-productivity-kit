#!/usr/bin/env python3
"""kit-memory MCP server — lets Claude PULL-query its own memory on demand.

Exposes the kit's SQLite memory as MCP tools so an agent can search past
sessions, per-project mental models, and stored knowledge when it decides it
needs context — rather than relying only on the passive top-5 injected at
session start.

Retrieval uses the Turso engine's native `vector_distance_cos` (via
db.vector_search), with a pure-Python cosine fallback. Embeddings are computed
locally with all-MiniLM-L6-v2. Read-only: this server never writes.

Run: /opt/homebrew/bin/python3 memory_mcp.py   (registered in ~/.claude/mcp.json)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcp.server.fastmcp import FastMCP
from db import vector_search, find_project_root, PERSONAL_DB, KNOWLEDGE_DB
from embed import embed

mcp = FastMCP("kit-memory")


def _run(db_path: Path, table: str, cols, query: str, limit: int):
    if not Path(db_path).exists():
        return []
    return vector_search(db_path, table, embed(query), k=max(1, min(limit, 20)), cols=cols)


def _fmt(hits, line) -> str:
    if not hits:
        return "No relevant matches found."
    return "\n".join(f"- ({dist:.3f}) {line(row)}" for dist, row in hits)


@mcp.tool()
def recall_sessions(query: str, limit: int = 5) -> str:
    """Semantically search your PAST Claude Code sessions (across all projects).
    Use when you want prior context on a topic, decision, or task you worked on
    before. `query` is natural language; returns closest sessions by meaning."""
    hits = _run(PERSONAL_DB, "sessions", ("date", "title"), query, limit)
    return _fmt(hits, lambda r: f"[{r['date']}] {r['title']}")


@mcp.tool()
def recall_project(query: str, limit: int = 5, project_dir: str = "") -> str:
    """Search the mental model of a SPECIFIC project (past sessions + seeded docs
    for that repo). Defaults to the current working directory's project if
    `project_dir` is omitted. Use to recall how this codebase's work has gone."""
    root = find_project_root(Path(project_dir)) if project_dir else find_project_root(Path.cwd())
    if not root:
        return "No project root found (need a .git or .claude dir)."
    db_path = root / ".claude" / "mental-model.db"
    hits = _run(db_path, "mental_model", ("date", "title", "summary"), query, limit)
    return f"Project: {root.name}\n" + _fmt(
        hits, lambda r: f"[{r['date']}] {r['title']}: {(r.get('summary') or '')[:140]}")


def _knowledge_line(r) -> str:
    if r.get("source_type") == "insight":
        return f"💡 lesson: {r['fact']}"
    return f"{r['fact']}" + (f"  ({r['source_url']})" if r.get("source_url") else "")


@mcp.tool()
def recall_knowledge(query: str, limit: int = 5) -> str:
    """Search stored knowledge — both facts extracted from web pages you've
    fetched AND durable lessons learned in past sessions (tooling gotchas,
    reusable patterns, mistakes worth not repeating), across all projects.
    Use to recall a specific fact, doc, or a hard-won lesson before doing
    similar work. Lessons are marked '💡 lesson:'."""
    hits = _run(KNOWLEDGE_DB, "knowledge", ("fact", "source_url", "source_type"), query, limit)
    return _fmt(hits, _knowledge_line)


if __name__ == "__main__":
    mcp.run()
