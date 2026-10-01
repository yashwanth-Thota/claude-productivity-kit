#!/usr/bin/env python3
"""Hermetic tests for context-monitor's status-line math — model-aware context
window and the usage→percent calculation.

Regression cover for the bug where a hardcoded 200K denominator reported a 1M-window
model at 100% CRIT when it was actually ~76% full.

Run: python3 scripts/tests/test_context_monitor.py
"""
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
spec = importlib.util.spec_from_file_location(
    "cm", str(Path(__file__).resolve().parent.parent / "context-monitor.py"))
cm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cm)

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


# ── context window inference from the model display name ──────────────────────
check("1M window parsed from display name", cm.context_window_for("Opus 4.8 (1M context)") == 1_000_000)
check("1M window regardless of family", cm.context_window_for("Claude Sonnet 4.6 (1M context)") == 1_000_000)
check("200K window parsed", cm.context_window_for("Haiku 4.5 (200K)") == 200_000)
check("unknown → conservative 200K default", cm.context_window_for("Claude") == 200_000)
check("empty/None → default", cm.context_window_for(None) == 200_000)

# ── usage → percent against the correct window ────────────────────────────────
with tempfile.TemporaryDirectory() as d:
    tp = Path(d) / "t.jsonl"
    # a real-world block: tiny fresh input, large cached prefix (whole conversation)
    tp.write_text(json.dumps({"type": "assistant", "message": {"usage": {
        "input_tokens": 2, "cache_read_input_tokens": 754798,
        "cache_creation_input_tokens": 3492}}}) + "\n")

    info_1m = cm.parse_context_from_transcript(str(tp), 1_000_000)
    check("758K tokens on a 1M window ≈ 76% (not clamped)", 74 <= info_1m["percent"] <= 78)
    check("reports the raw token total", info_1m["tokens"] == 758_292)

    info_200k = cm.parse_context_from_transcript(str(tp), 200_000)
    check("same tokens on a 200K window clamps to 100% (the old bug)", info_200k["percent"] == 100)

    # display reflects severity: 76% is orange (no CRIT), 100% is CRIT
    check("76% renders without CRIT", "CRIT" not in cm.get_context_display(info_1m))
    check("100% renders CRIT", "CRIT" in cm.get_context_display(info_200k))

# ── missing / empty transcript is safe ────────────────────────────────────────
check("missing transcript → None", cm.parse_context_from_transcript("/no/such/file.jsonl", 1_000_000) is None)

# ── system-message auto-compact warning still parsed ─────────────────────────
with tempfile.TemporaryDirectory() as d:
    tp = Path(d) / "s.jsonl"
    tp.write_text(json.dumps({"type": "system_message",
                              "content": "Context left until auto-compact: 8%"}) + "\n")
    info = cm.parse_context_from_transcript(str(tp), 1_000_000)
    check("auto-compact warning → 92% + warning flag",
          info["percent"] == 92 and info.get("warning") == "auto-compact")

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
