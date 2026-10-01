#!/usr/bin/env python3
"""Project the kit's memory into the Claude `memory` MCP knowledge graph.

Reads the kit's own stores (sessions, per-session topics, insights, projects)
and writes a knowledge graph in the `@modelcontextprotocol/server-memory` JSONL
format at MEMORY_FILE_PATH — so it can be queried via the memory MCP tools AND
visualised (Obsidian-style) by the kit monitor from the same file.

Nodes/edges this script owns are tagged `kit:` (entityType / relationType) and
fully rebuilt each run. Anything else in the file — entities/relations hand-added
by Claude via the memory MCP — is preserved untouched (merge, not clobber).

Run daily (launchd) or manually: memory_graph_dump.py
"""
from claude_home import CLAUDE_HOME
import json
import os
import sqlite3
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
from db import PERSONAL_DB, KNOWLEDGE_DB
from monitor_stores import discover_mental_model_dbs, DEFAULT_PROJECT_ROOTS

HOME_CLAUDE   = CLAUDE_HOME
CONTRACTS_DIR = HOME_CLAUDE / "session-contracts"
MEMORY_FILE   = Path(os.environ.get("MEMORY_FILE_PATH", HOME_CLAUDE / "memory-graph.json"))

SKIP_TITLES = {"general conversation"}
RELATED_TOP_K    = 3     # cross-session edges per session (nearest neighbours)
RELATED_MAX_DIST = 0.35  # cosine-distance cap — same bar session-contract uses for recall


def _ent(name, etype, obs):
    return {"type": "entity", "name": name, "entityType": etype, "observations": obs}


def _rel(a, b, rt):
    return {"type": "relation", "from": a, "to": b, "relationType": rt}


def build_graph(sessions_db=None, knowledge_db_path=None, contracts_dir=None,
                project_roots=None, home=None):
    """Return (entities: {name: obj}, relations: [obj]) projected from the stores."""
    sessions_db      = Path(sessions_db or PERSONAL_DB)
    knowledge_db_path = Path(knowledge_db_path or KNOWLEDGE_DB)
    contracts_dir    = Path(contracts_dir or CONTRACTS_DIR)
    project_roots    = project_roots if project_roots is not None else DEFAULT_PROJECT_ROOTS
    home             = Path(home or HOME_CLAUDE)

    entities, relations, sid_to_name = {}, [], {}
    sid_emb = {}  # sid → latest stored embedding JSON (reused for related_to)

    # Sessions → nodes (skip pure-chat sessions; they aren't meaningful nodes)
    if sessions_db.exists():
        con = sqlite3.connect(sessions_db); con.row_factory = sqlite3.Row
        try:
            for r in con.execute("SELECT session_id, date, title, embedding FROM sessions ORDER BY date"):
                title = (r["title"] or "Session").strip()
                if title.lower() in SKIP_TITLES:
                    continue
                sid = r["session_id"]
                name = f"{title[:50]} · {sid}"
                sid_to_name[sid] = name
                if r["embedding"]:
                    sid_emb[sid] = r["embedding"]  # latest row per sid wins
                entities[name] = _ent(name, "kit:session", [f"date: {r['date']}"])
        finally:
            con.close()

    # Topics (per-session domain keywords) → nodes + session→topic edges
    if contracts_dir.exists():
        for f in contracts_dir.glob("*.json"):
            sid = f.stem[:8]
            if sid not in sid_to_name:
                continue
            try:
                c = json.loads(f.read_text())
            except Exception:
                continue
            if c.get("_skipped"):
                continue
            for kw in c.get("domain_keywords", []):
                kw = str(kw).strip().lower()
                if not kw:
                    continue
                entities.setdefault(kw, _ent(kw, "kit:topic", []))
                relations.append(_rel(sid_to_name[sid], kw, "kit:about"))

    # Insights → nodes + session→insight edges
    if knowledge_db_path.exists():
        con = sqlite3.connect(knowledge_db_path); con.row_factory = sqlite3.Row
        try:
            for r in con.execute("SELECT fact, session_id FROM knowledge WHERE source_type='insight'"):
                fact = (r["fact"] or "").strip()
                if not fact:
                    continue
                iname = fact[:70]
                entities.setdefault(iname, _ent(iname, "kit:insight",
                                                [fact] if len(fact) > 70 else []))
                sid = r["session_id"]
                if sid in sid_to_name:
                    relations.append(_rel(sid_to_name[sid], iname, "kit:produced"))
        finally:
            con.close()

    # Projects (per-project mental-model dbs) → nodes + session→project edges
    for db in discover_mental_model_dbs(project_roots, home):
        try:
            con = sqlite3.connect(db); con.row_factory = sqlite3.Row
            sids = [row["session_id"] for row in
                    con.execute("SELECT DISTINCT session_id FROM mental_model")]
            con.close()
        except Exception:
            continue
        linked = [s for s in sids if s in sid_to_name]
        if not linked:
            continue
        proj = Path(db).parent.parent.name
        entities.setdefault(proj, _ent(proj, "kit:project", []))
        for s in linked:
            relations.append(_rel(sid_to_name[s], proj, "kit:in_project"))

    # Related-session edges — pairwise cosine over the embeddings index_session
    # already computed (reuse, don't recompute). Top-K nearest per session under
    # a distance cap; canonical pairs so each relationship is one edge. The old
    # source (replay [[wikilinks]]) starved to ~4 edges because legacy sessions
    # have dozens of per-turn replay files whose nearest neighbours are their own
    # sibling snapshots.
    vecs = {}
    for sid, ejson in sid_emb.items():
        try:
            v = json.loads(ejson)
            norm = sum(x * x for x in v) ** 0.5
            if norm:
                vecs[sid] = [x / norm for x in v]
        except Exception:
            continue
    pairs = set()
    sids = list(vecs)
    for a in sids:
        va = vecs[a]
        scored = []
        for b in sids:
            if b == a:
                continue
            dist = 1 - sum(x * y for x, y in zip(va, vecs[b]))
            if dist <= RELATED_MAX_DIST:
                scored.append((dist, b))
        scored.sort()
        for _, b in scored[:RELATED_TOP_K]:
            pairs.add(tuple(sorted((a, b))))
    for a, b in pairs:
        relations.append(_rel(sid_to_name[a], sid_to_name[b], "kit:related_to"))

    # Drop session nodes nothing links to (no topics, insights, project, or
    # related session) — typically contract-less "Session" entries; they render
    # as floating dots that read as noise, not memory.
    linked = set()
    for r in relations:
        linked.add(r["from"]); linked.add(r["to"])
    entities = {name: e for name, e in entities.items()
                if e["entityType"] != "kit:session" or name in linked}

    return entities, relations


def _load_manual(memory_file: Path) -> list:
    """Existing graph lines NOT owned by this script (hand-added via memory MCP)."""
    keep = []
    if not memory_file.exists():
        return keep
    for line in memory_file.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        t = o.get("type")
        if t == "entity" and str(o.get("entityType", "")).startswith("kit:"):
            continue
        if t == "relation" and str(o.get("relationType", "")).startswith("kit:"):
            continue
        keep.append(o)
    return keep


def write_graph(entities: dict, relations: list, memory_file: Path) -> tuple:
    """Merge kit-owned nodes/edges with preserved manual ones and write JSONL.
    Manual entities win on name collisions (hand-adds are never overwritten)."""
    manual = _load_manual(memory_file)
    emitted = {o["name"] for o in manual if o.get("type") == "entity"}
    lines = list(manual)

    for name, e in entities.items():
        if name in emitted:
            continue
        lines.append(e)
        emitted.add(name)

    seen = set()
    for r in relations:
        key = (r["from"], r["to"], r["relationType"])
        if key in seen or r["from"] not in emitted or r["to"] not in emitted:
            continue
        lines.append(r)
        seen.add(key)

    memory_file.parent.mkdir(parents=True, exist_ok=True)
    memory_file.write_text("".join(json.dumps(l) + "\n" for l in lines))
    n_ent = sum(1 for l in lines if l.get("type") == "entity")
    n_rel = sum(1 for l in lines if l.get("type") == "relation")
    return n_ent, n_rel


def main():
    entities, relations = build_graph()
    n_ent, n_rel = write_graph(entities, relations, MEMORY_FILE)
    print(f"memory graph → {MEMORY_FILE}: {n_ent} entities, {n_rel} relations")


if __name__ == "__main__":
    main()
