#!/usr/bin/env python3
"""code-search MCP server — hybrid semantic+keyword code search for agents.

Lets Claude search an indexed repo by meaning or identifier ("where's the
availability-flip logic") instead of grep. Backed by code_index.search
(FTS5/BM25 keyword fused with native-Turso vector search via RRF). Read-only
search plus an on-demand (re)index tool.

Run: /opt/homebrew/bin/python3 code_search_mcp.py   (registered in ~/.claude.json)
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcp.server.fastmcp import FastMCP
from code_index import search, index
from db import find_project_root

mcp = FastMCP("code-search")


def _root(project_dir: str) -> Path:
    if project_dir:
        return Path(project_dir).resolve()
    return find_project_root(Path.cwd()) or Path.cwd()


@mcp.tool()
def search_code(query: str, limit: int = 8, project_dir: str = "") -> str:
    """Hybrid semantic + keyword search over a repo's indexed source. `query` is
    natural language or identifiers. Defaults to the current project if
    `project_dir` is omitted. Returns file:line ranges with code snippets.
    If the repo isn't indexed yet, call index_repo first."""
    root = _root(project_dir)
    if not (root / ".claude" / "code-index.db").exists():
        return f"No code index for {root.name}. Run index_repo(project_dir='{root}') first."
    hits = search(root, query, max(1, min(limit, 20)))
    if not hits:
        return "No matching code found."
    out = []
    for h in hits:
        snippet = "\n".join("    " + ln for ln in h["code"].strip().splitlines()[:6])
        out.append(f"{h['file']}:{h['start_line']}-{h['end_line']}\n{snippet}")
    return "\n\n".join(out)


@mcp.tool()
def index_repo(project_dir: str = "", reindex: bool = False) -> str:
    """(Re)index a repo's source so search_code can query it. Incremental by
    default (only changed files re-embed). For very large repos prefer the CLI
    (`code_index.py index <root>`) to avoid long tool calls."""
    stats = index(_root(project_dir), reindex=reindex)
    return json.dumps(stats)


if __name__ == "__main__":
    mcp.run()
