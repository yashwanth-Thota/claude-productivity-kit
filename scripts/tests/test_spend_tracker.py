#!/usr/bin/env python3
"""Hermetic tests for spend_tracker — cost math, hook-call log roundtrip,
transcript aggregation, and report shape. No real `claude -p`, no real DB path.

Run: python3 scripts/tests/test_spend_tracker.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import spend_tracker as st  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


# --- model_family ---
check("opus id maps to opus", st.model_family("claude-opus-4-8") == "opus")
check("sonnet id maps to sonnet", st.model_family("claude-sonnet-4-6") == "sonnet")
check("haiku alias maps to haiku", st.model_family("haiku") == "haiku")
check("unknown model → unknown", st.model_family("gpt-9") == "unknown")

# --- estimate_cost (opus: $5 in / $25 out per Mtok) ---
check("1M in + 1M out opus ≈ $30",
      abs(st.estimate_cost("claude-opus-4-8", 1_000_000, 1_000_000) - 30.0) < 1e-6)
check("cache_read billed at 0.1x input",
      abs(st.estimate_cost("claude-opus-4-8", 0, 0, cache_read=1_000_000) - 0.5) < 1e-6)
check("fable id maps to fable", st.model_family("claude-fable-5") == "fable")
check("unknown model costs nothing", st.estimate_cost("gpt-9", 1_000_000, 1_000_000) == 0.0)

# --- hook-call log roundtrip ---
with tempfile.TemporaryDirectory() as d:
    db = Path(d) / "spend.db"
    st.log_hook_call("session-replay.py", "haiku",
                     {"input_tokens": 100, "output_tokens": 20,
                      "cache_read_input_tokens": 5, "cache_creation_input_tokens": 3},
                     cost_usd=0.001234, session_id="abc", db_path=db)
    st.log_hook_call("discernment-scorer.py", "haiku",
                     {"input_tokens": 50, "output_tokens": 10}, cost_usd=0.0005, db_path=db)
    rows = st.read_hook_spend(db_path=db)
    check("two hook calls logged", len(rows) == 2)
    r0 = next(r for r in rows if r["source"] == "session-replay.py")
    check("logged tokens roundtrip", r0["input_tokens"] == 100 and r0["output_tokens"] == 20)
    check("logged cost roundtrip", abs(r0["cost_usd"] - 0.001234) < 1e-9)

    by_source = st.aggregate(rows, "source", use_logged_cost=True)
    check("aggregate by source keeps both scripts", set(by_source) == {"session-replay.py", "discernment-scorer.py"})
    check("aggregate uses logged cost, not estimate",
          abs(by_source["session-replay.py"]["cost"] - 0.001234) < 1e-9)

    check("month filter with no match returns empty", st.read_hook_spend(month="1999-01", db_path=db) == [])

# --- interactive spend from a transcript fixture ---
with tempfile.TemporaryDirectory() as d:
    proj = Path(d) / "projects" / "-Users-x"
    proj.mkdir(parents=True)
    f = proj / "session-1.jsonl"
    lines = [
        {"type": "user", "message": {"role": "user", "content": "hi"}},
        {"type": "assistant", "timestamp": "2026-07-05T10:00:00Z",
         "message": {"model": "claude-opus-4-8",
                     "usage": {"input_tokens": 1000, "output_tokens": 500,
                               "cache_read_input_tokens": 2000, "cache_creation_input_tokens": 100}}},
        {"type": "assistant", "timestamp": "2026-07-05T10:01:00Z",
         "message": {"model": "claude-opus-4-8",
                     "usage": {"input_tokens": 200, "output_tokens": 80}}},
        {"type": "assistant", "timestamp": "2026-06-30T09:00:00Z",  # different month
         "message": {"model": "claude-opus-4-8", "usage": {"input_tokens": 999, "output_tokens": 999}}},
        {"type": "assistant", "timestamp": "2026-07-05T10:02:00Z",
         "message": {"model": "claude-opus-4-8", "content": "no usage block"}},  # skipped
    ]
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n")

    july = st.read_interactive_spend(month="2026-07", projects_dir=Path(d) / "projects")
    check("only July assistant turns with usage counted", len(july) == 2)
    check("session id taken from filename", all(r["session_id"] == "session-1" for r in july))

    all_rows = st.read_interactive_spend(month=None, projects_dir=Path(d) / "projects")
    check("no-month scan includes June turn too", len(all_rows) == 3)

    by_model = st.aggregate(july, "model")
    check("July input tokens summed", by_model["claude-opus-4-8"]["input"] == 1200)
    check("July cost estimated (>0, opus)", by_model["claude-opus-4-8"]["cost"] > 0)

# --- build_report + format_report shape ---
with tempfile.TemporaryDirectory() as d:
    db = Path(d) / "spend.db"
    st.log_hook_call("session-replay.py", "haiku", {"input_tokens": 10, "output_tokens": 2},
                     cost_usd=0.0001, db_path=db)
    rep = st.build_report(month=None, db_path=db, projects_dir=Path(d) / "nope")
    check("report has both model breakdowns",
          "interactive_by_model" in rep and "hook_by_model" in rep)
    text = st.format_report(rep)
    check("format_report mentions both sources",
          "INTERACTIVE" in text and "HOOK" in text and "TOTAL" in text)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
