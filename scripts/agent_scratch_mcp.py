#!/usr/bin/env python3
"""agent-scratch MCP server — shared coordination memory for multi-agent work.

Realizes the "shared knowledge base / hub-and-spoke" pattern from Turso's
agent-databases guide, locally: parallel agents / subagents / worktrees post
findings to one shared DB and semantically query each other's notes — so a
coordinator can see what workers discovered without threading it through prompts.

Backed by db.vector_search (native Turso vector_distance_cos, Python fallback).
DB: ~/.claude/agent-scratch.db (shared, local; override via $CLAUDE_SCRATCH_DB).

Cloud sync (embedded replicas across machines/agents) is a documented add-on
that needs a Turso Cloud account + the libsql client — the local pyturso engine
doesn't expose sync params, so this ships the local coordination layer.

Run: /opt/homebrew/bin/python3 agent_scratch_mcp.py   (registered in ~/.claude.json)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mcp.server.fastmcp import FastMCP
from agent_scratch_store import post, read  # shared store (also used by the hooks)

mcp = FastMCP("agent-scratch")


@mcp.tool()
def post_note(topic: str, note: str, agent: str = "main") -> str:
    """Post a finding/decision to the shared agent scratchpad so other agents in
    this (or a later) run can retrieve it. `topic` groups related notes."""
    nid = post(agent, topic, note)
    return f"posted note #{nid} under topic '{topic}'"


@mcp.tool()
def read_notes(query: str, topic: str = "", limit: int = 8) -> str:
    """Semantically search the shared agent scratchpad for relevant notes left by
    any agent. Optionally restrict to a `topic`."""
    rows = read(query, topic, limit)
    if not rows:
        return "No relevant notes."
    return "\n".join(f"- [{r['ts']}] ({r['agent']}/{r['topic']}) {r['note']}" for r in rows)


if __name__ == "__main__":
    mcp.run()
