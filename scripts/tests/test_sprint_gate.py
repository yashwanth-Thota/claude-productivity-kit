#!/usr/bin/env python3
"""Hermetic tests for sprint_gate.evaluate — the cadence math that decides
whether the sprint-update skill fires. Every sprint-end Friday the task
declares must return True; off-days must return False. Run:
    python3 scripts/tests/test_sprint_gate.py
"""
import importlib
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sg = importlib.import_module("sprint_gate")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


CFG = {
    "user": {"name": "Test User", "email": "t@x.com", "github_login": "tu"},
    "github_org": "Acme",
    "goals_doc_file_id": "FILEID",
    "sprint": {"anchor_end_friday": "2026-06-20", "cadence_days": 14, "lookback_days": 14},
}

# The exact sprint-end Fridays the skill contract declares — all must fire.
SPRINT_END_DAYS = [
    "2026-06-20", "2026-07-04", "2026-07-18", "2026-08-01", "2026-08-15",
    "2026-08-29", "2026-09-12", "2026-09-26", "2026-10-10", "2026-10-24",
    "2026-11-07", "2026-11-21", "2026-12-05", "2026-12-19",
]
for d in SPRINT_END_DAYS:
    check(f"fires on sprint-end {d}", sg.evaluate(CFG, date.fromisoformat(d))["is_sprint_end"])

# Off-days must NOT fire.
check("skips a non-Friday weekday (2026-07-14, Tue)",
      not sg.evaluate(CFG, date(2026, 7, 14))["is_sprint_end"])
check("skips an off-cadence Friday (2026-07-11, +21d)",
      not sg.evaluate(CFG, date(2026, 7, 11))["is_sprint_end"])
check("skips the day after a sprint-end (2026-07-05)",
      not sg.evaluate(CFG, date(2026, 7, 5))["is_sprint_end"])
check("skips any date before the anchor (2026-06-06, on-cadence but pre-anchor)",
      not sg.evaluate(CFG, date(2026, 6, 6))["is_sprint_end"])

# Window + passthrough shape.
r = sg.evaluate(CFG, date(2026, 7, 4))
check("window_end is today", r["window_end"] == "2026-07-04")
check("window_start is today − lookback_days", r["window_start"] == "2026-06-20")
check("passthrough carries user + goals_doc_file_id for the skill",
      r["user"]["email"] == "t@x.com" and r["goals_doc_file_id"] == "FILEID")

# Cadence is config-driven, not hardcoded to 14.
weekly = dict(CFG, sprint={"anchor_end_friday": "2026-06-20", "cadence_days": 7, "lookback_days": 7})
check("respects a non-default cadence (weekly → 2026-06-27 fires)",
      sg.evaluate(weekly, date(2026, 6, 27))["is_sprint_end"])

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
