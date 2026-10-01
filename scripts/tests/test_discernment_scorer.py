#!/usr/bin/env python3
"""Hermetic tests for discernment-scorer tool-evidence extraction.

Regression cover for the bug where the judge saw NO tool output: results are
nested under user-type entries (not top-level type=='tool_result'), and tool
context used to be withheld unless the response quoted output verbatim.

Run: python3 scripts/tests/test_discernment_scorer.py
"""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
ds = importlib.import_module("discernment-scorer")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


# transcript shape as Claude Code actually writes it
entries = [
    {"type": "assistant", "message": {"content": [
        {"type": "text", "text": "running the check"},
        {"type": "tool_use", "name": "Bash", "input": {"command": "git log"}}]}},
    {"type": "user", "message": {"content": [
        {"type": "tool_result", "content": "=== git log ===\n2003cce commit on main\nnothing to commit"}]}},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Write", "input": {"file_path": "/x/foo.py"}}]}},
    {"type": "user", "message": {"content": [
        {"type": "tool_result", "content": [{"type": "text", "text": "list-form tool result text long enough"}]}]}},
]

outs = ds.get_tool_outputs(entries)
check("captures nested bash/command output", any("git log" in o for o in outs))
check("captures Write path marker", any("[wrote /x/foo.py]" in o for o in outs))
check("captures list-form tool_result text", any("list-form tool result" in o for o in outs))
check("ignores short/empty results", all(len(o) > 10 for o in outs))

tc = ds.build_tool_context(outs)
check("tool_context non-empty when outputs exist", bool(tc))
check("tool_context labels it ground truth", "TOOL ACTIVITY" in tc)
check("tool_context includes the real output", "2003cce" in tc)
check("empty outputs -> empty context (no gate)", ds.build_tool_context([]) == "")

# build_tool_context no longer takes/needs a has_verified gate
import inspect
check("build_tool_context takes only tool_outputs (gate removed)",
      list(inspect.signature(ds.build_tool_context).parameters) == ["tool_outputs"])

# --- get_last_assistant_response: score the FINAL turn's text, never a preamble ---
preamble = {"type": "assistant", "message": {"content": [
    {"type": "text", "text": "Let me verify this:"}, {"type": "tool_use", "name": "Bash", "input": {}}]}}
tooluse_only = {"type": "assistant", "message": {"content": [
    {"type": "tool_use", "name": "Bash", "input": {}}]}}
result = {"type": "user", "message": {"content": [
    {"type": "tool_result", "content": "some command output here"}]}}
final = {"type": "assistant", "message": {"content": [
    {"type": "text", "text": "Here is the final, substantiated answer."}]}}

check("selects final answer when last assistant entry has text",
      ds.get_last_assistant_response([preamble, tooluse_only, result, final])
      == "Here is the final, substantiated answer.")
check("returns None when latest assistant entry is tool_use-only (turn not final)",
      ds.get_last_assistant_response([preamble, tooluse_only, result, tooluse_only]) is None)
check("does NOT fall back to an earlier preamble",
      ds.get_last_assistant_response([preamble, tooluse_only]) is None)

# --- read_entries prefers the hook-provided transcript_path ---
import json as _json, tempfile
with tempfile.TemporaryDirectory() as _d:
    tp = Path(_d) / "t.jsonl"
    tp.write_text(_json.dumps(final) + "\n")
    check("read_entries reads the given transcript_path",
          ds.read_entries("nope", str(tp)) == [final])
    check("read_entries falls back to id lookup when path missing/empty",
          ds.read_entries("no-such-session", "") == [])

# --- resolve_response: retries past the flush race, then picks up the final text ---
FINAL_LONG = {"type": "assistant", "message": {"content": [
    {"type": "text", "text": "A sufficiently long final answer that clears the score floor easily."}]}}
seq = [[preamble, tooluse_only], [preamble, tooluse_only], [preamble, tooluse_only, result, FINAL_LONG]]
calls = {"n": 0}
def fake_read(sid, path=""):
    i = min(calls["n"], len(seq) - 1); calls["n"] += 1; return seq[i]
_orig_read, _orig_sleep = ds.read_entries, ds.time.sleep
ds.read_entries = fake_read
ds.time.sleep = lambda s: None  # don't actually wait in the test
try:
    entries, resp = ds.resolve_response("sid", "")
    check("resolve_response retries until the flushed final text appears",
          resp == "A sufficiently long final answer that clears the score floor easily.")
    check("resolve_response re-read the transcript (didn't give up on first None)", calls["n"] >= 3)
finally:
    ds.read_entries, ds.time.sleep = _orig_read, _orig_sleep

# a turn that never produces final text → None after bounded retries (no hang)
calls2 = {"n": 0}
ds_read2 = lambda sid, path="": [preamble, tooluse_only]
_orig_read2, _orig_sleep2 = ds.read_entries, ds.time.sleep
ds.read_entries = ds_read2
ds.time.sleep = lambda s: None
try:
    _, resp2 = ds.resolve_response("sid", "")
    check("resolve_response gives up (None) when no final text ever lands", resp2 is None)
finally:
    ds.read_entries, ds.time.sleep = _orig_read2, _orig_sleep2

# --- contract supersede detection (stale-contract fix) ---
_contract = {"domain_keywords": ["settings", "mcp", "config", "hooks"]}


def _user(text):
    return {"type": "user", "message": {"content": [{"type": "text", "text": text}]}}


check("contract superseded when latest prompt shares no domain keywords",
      ds.contract_superseded(_contract, [_user("check my voice menubar for bugs")]) is True)
check("contract NOT superseded when latest prompt is on-topic",
      ds.contract_superseded(_contract, [_user("fix the settings and mcp config hooks")]) is False)
check("contract NOT superseded with fewer than 3 keywords",
      ds.contract_superseded({"domain_keywords": ["a", "b"]}, [_user("anything else")]) is False)
check("format_contract_context no longer takes a superseded param",
      "superseded" not in inspect.signature(ds.format_contract_context).parameters)
check("contract header scores against the goals",
      "score against these goals" in ds.format_contract_context(_contract))
check("resolve_contract_context DROPS a superseded contract (no stale anchor)",
      ds.resolve_contract_context(_contract, [_user("check my voice menubar for bugs")]) == "")
check("resolve_contract_context keeps an on-topic (active) contract",
      "SESSION CONTRACT" in ds.resolve_contract_context(_contract, [_user("fix the settings and mcp config hooks")]))
check("resolve_contract_context returns empty when there is no contract",
      ds.resolve_contract_context(None, [_user("anything")]) == "")
check("latest_user_text skips system injections",
      ds.latest_user_text([_user("real ask"), _user("<system-reminder>x</system-reminder>")]) == "real ask")

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
