#!/usr/bin/env python3
"""Spend monitor for the kit — Claude usage per model, split by source.

Two sources feed the report:

  interactive — your real Claude Code sessions. Recovered from the transcripts
                under ~/.claude/projects/**/*.jsonl, which record `model` and a
                full `usage` block on every assistant turn. No instrumentation.

  hook        — the kit's own background `claude -p` calls (session-replay,
                discernment-scorer, session-contract, …). These run with
                --no-session-persistence and write NO transcript, so they are
                invisible to the transcript scan. claude_cli.ask() logs each one
                here via log_hook_call().

Both bill the same account/quota, so the split shows how much of the month is
you vs. the kit, and which model drives it.

Run: python3 scripts/spend_tracker.py [--month YYYY-MM|all] [--json]
"""
import argparse
import json
import os
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

HOME = Path.home()
DB_PATH = Path(os.environ.get("CLAUDE_SPEND_DB", HOME / ".claude" / "spend" / "spend.db"))
PROJECTS_DIR = Path(os.environ.get("CLAUDE_PROJECTS_DIR", HOME / ".claude" / "projects"))

# List-price estimates, USD per 1M tokens. Cache reads are billed far cheaper
# than fresh input and cache writes slightly more; the multipliers approximate
# that. These drive the "est $" column only — token counts are the ground
# truth. Edit to match your account's actual rates.
PRICES = {
    "fable":  {"input": 10.0, "output": 50.0},
    "opus":   {"input": 5.0,  "output": 25.0},
    "sonnet": {"input": 3.0,  "output": 15.0},
    "haiku":  {"input": 1.0,  "output": 5.0},
}
CACHE_READ_MULT = 0.1
CACHE_WRITE_MULT = 1.25


def model_family(model: str) -> str:
    m = (model or "").lower()
    for fam in ("fable", "opus", "sonnet", "haiku"):
        if fam in m:
            return fam
    return "unknown"


def estimate_cost(model, input_tokens=0, output_tokens=0, cache_read=0, cache_write=0) -> float:
    price = PRICES.get(model_family(model))
    if not price:
        return 0.0
    inp = price["input"]
    return (
        (input_tokens or 0) / 1e6 * inp
        + (output_tokens or 0) / 1e6 * price["output"]
        + (cache_read or 0) / 1e6 * inp * CACHE_READ_MULT
        + (cache_write or 0) / 1e6 * inp * CACHE_WRITE_MULT
    )


def _month_of(ts: str) -> str:
    return (ts or "")[:7]  # YYYY-MM


# ── hook-call log (SQLite) ──────────────────────────────────────────────────

def _connect(db_path=None) -> sqlite3.Connection:
    path = Path(db_path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS hook_calls (
            ts            TEXT,
            source        TEXT,
            model         TEXT,
            input_tokens  INTEGER,
            output_tokens INTEGER,
            cache_read    INTEGER,
            cache_write   INTEGER,
            cost_usd      REAL,
            session_id    TEXT
        )
        """
    )
    return conn


def log_hook_call(source, model, usage, cost_usd=None, session_id=None, db_path=None) -> None:
    """Append one background `claude -p` call. Best-effort — never raises into
    the caller, so a logging hiccup can never take a kit hook down."""
    try:
        usage = usage or {}
        conn = _connect(db_path)
        with conn:
            conn.execute(
                "INSERT INTO hook_calls VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    datetime.now().isoformat(timespec="seconds"),
                    source or "unknown",
                    model or "unknown",
                    int(usage.get("input_tokens", 0) or 0),
                    int(usage.get("output_tokens", 0) or 0),
                    int(usage.get("cache_read_input_tokens", 0) or 0),
                    int(usage.get("cache_creation_input_tokens", 0) or 0),
                    float(cost_usd) if cost_usd is not None else None,
                    session_id,
                ),
            )
        conn.close()
    except Exception:
        pass


def read_hook_spend(month=None, db_path=None) -> list:
    path = Path(db_path or DB_PATH)
    if not path.exists():
        return []
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("SELECT * FROM hook_calls").fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [dict(r) for r in rows if not month or _month_of(r["ts"]) == month]


# ── interactive spend (transcripts) ─────────────────────────────────────────

def _iter_jsonl(path):
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue
    except OSError:
        return


def read_interactive_spend(month=None, projects_dir=None) -> list:
    base = Path(projects_dir or PROJECTS_DIR)
    rows = []
    if not base.exists():
        return rows
    for f in base.rglob("*.jsonl"):
        session_id = f.stem
        for entry in _iter_jsonl(f):
            if entry.get("type") != "assistant":
                continue
            msg = entry.get("message") or {}
            usage = msg.get("usage")
            if not isinstance(usage, dict):
                continue
            ts = entry.get("timestamp", "")
            if month and _month_of(ts) != month:
                continue
            rows.append({
                "ts": ts,
                "session_id": session_id,
                "model": msg.get("model", "unknown"),
                "input_tokens": int(usage.get("input_tokens", 0) or 0),
                "output_tokens": int(usage.get("output_tokens", 0) or 0),
                "cache_read": int(usage.get("cache_read_input_tokens", 0) or 0),
                "cache_write": int(usage.get("cache_creation_input_tokens", 0) or 0),
            })
    return rows


# ── aggregation + reporting ─────────────────────────────────────────────────

def _blank():
    return {"calls": 0, "input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "cost": 0.0}


def aggregate(rows, key="model", use_logged_cost=False) -> dict:
    """Group rows by `key` (model or source). Uses the logged cost_usd when
    present and requested, else falls back to a list-price estimate."""
    agg = defaultdict(_blank)
    for r in rows:
        a = agg[r.get(key, "unknown")]
        a["calls"] += 1
        a["input"] += r.get("input_tokens", 0) or 0
        a["output"] += r.get("output_tokens", 0) or 0
        a["cache_read"] += r.get("cache_read", 0) or 0
        a["cache_write"] += r.get("cache_write", 0) or 0
        if use_logged_cost and r.get("cost_usd") is not None:
            a["cost"] += r["cost_usd"]
        else:
            a["cost"] += estimate_cost(r.get("model"), r.get("input_tokens", 0),
                                       r.get("output_tokens", 0),
                                       r.get("cache_read", 0), r.get("cache_write", 0))
    return dict(agg)


def build_report(month=None, db_path=None, projects_dir=None) -> dict:
    inter = read_interactive_spend(month, projects_dir)
    hooks = read_hook_spend(month, db_path)
    return {
        "month": month or "all",
        "interactive_by_model": aggregate(inter, "model"),
        "hook_by_model": aggregate(hooks, "model", use_logged_cost=True),
        "interactive_by_session": aggregate(inter, "session_id"),
        "hook_by_source": aggregate(hooks, "source", use_logged_cost=True),
    }


def _n(x):
    return f"{int(x):,}"


def _table(title, agg, cost_hdr="est $"):
    lines = [title, f"  {'model/key':<28}{'calls':>7}{'input':>14}{'output':>12}{'cache_rd':>14}{cost_hdr:>11}"]
    subtotal = 0.0
    for k, a in sorted(agg.items(), key=lambda kv: kv[1]["cost"], reverse=True):
        subtotal += a["cost"]
        lines.append(f"  {k[:28]:<28}{_n(a['calls']):>7}{_n(a['input']):>14}"
                     f"{_n(a['output']):>12}{_n(a['cache_read']):>14}{'$'+format(a['cost'], ',.2f'):>11}")
    lines.append(f"  {'subtotal':<28}{'':>7}{'':>14}{'':>12}{'':>14}{'$'+format(subtotal, ',.2f'):>11}")
    return "\n".join(lines), subtotal


def format_report(report: dict) -> str:
    out = [f"Spend — {report['month']}   (token counts exact; $ are list-price estimates "
           f"except hook rows, which use the CLI's reported cost)", ""]
    it, it_total = _table("INTERACTIVE  (your Claude Code sessions)", report["interactive_by_model"])
    hk, hk_total = _table("HOOK  (kit background claude -p calls)", report["hook_by_model"], cost_hdr="logged $")
    out += [it, "", hk, "", f"TOTAL est. this period: ${it_total + hk_total:,.2f}"
                            f"   (interactive ${it_total:,.2f} + hook ${hk_total:,.2f})", ""]
    top_sessions = sorted(report["interactive_by_session"].items(),
                          key=lambda kv: kv[1]["cost"], reverse=True)[:8]
    if top_sessions:
        out.append("Top interactive sessions:")
        for sid, a in top_sessions:
            out.append(f"  ${a['cost']:>9,.2f}  {sid[:36]:<36}  ({_n(a['calls'])} turns)")
        out.append("")
    if report["hook_by_source"]:
        out.append("Hook spend by script:")
        for src, a in sorted(report["hook_by_source"].items(), key=lambda kv: kv[1]["cost"], reverse=True):
            out.append(f"  ${a['cost']:>9,.2f}  {src:<28}  ({_n(a['calls'])} calls)")
    return "\n".join(out)


def _default_month():
    return datetime.now().strftime("%Y-%m")


def main(argv=None):
    p = argparse.ArgumentParser(description="Kit spend monitor — per model, interactive vs hook calls")
    p.add_argument("--month", default=_default_month(),
                   help="YYYY-MM (default: current month); 'all' for everything")
    p.add_argument("--json", action="store_true", help="emit JSON instead of a table")
    args = p.parse_args(argv)
    month = None if args.month == "all" else args.month
    report = build_report(month)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_report(report))


if __name__ == "__main__":
    main()
