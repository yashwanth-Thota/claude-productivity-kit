#!/usr/bin/env python3
"""Hermetic tests for smart-compact.py — the two-phase PreCompact→SessionStart
flow that preserves in-progress work across compaction.

Runs the script as a subprocess with HOME pointed at a temp dir (so the sidecar
and config resolve there). Run: python3 scripts/tests/test_smart_compact.py
"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
SCRIPT = str(Path(__file__).resolve().parent.parent / "smart-compact.py")
passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


def run(home, hook_input):
    env = {**os.environ, "HOME": str(home)}
    p = subprocess.run([sys.executable, SCRIPT], input=json.dumps(hook_input),
                       capture_output=True, text=True, env=env, timeout=30)
    return p.stdout.strip()


def make_transcript(path):
    lines = []
    # user messages: fillers + a block-shaped real task ...
    for t in ["Continue from where you left off.", "[Request interrupted by user]",
              "<local-command-stdout>noise</local-command-stdout>",
              "Refactor the auth module and add tests for token refresh across services"]:
        lines.append({"type": "user", "message": {"content": [{"type": "text", "text": t}]}})
    # ... then a plain-STRING-content message (the common shape) ...
    lines.append({"type": "user", "message": {"role": "user",
                  "content": "Now wire the new endpoint into the dashboard UI"}})
    # ... and finally a slash-command's rendered output (must NOT become the task)
    lines.append({"type": "user", "message": {"role": "user",
                  "content": "## Context Usage\n\n**Tokens:** 780.9k / 1m (78%)"}})
    # 10 file edits FIRST ...
    for i in range(10):
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": f"/proj/file_{i}.py"}}]}})
    # ... then 20 Bash calls AFTER (so a "last 20 tool calls" scan would miss every file)
    for i in range(20):
        lines.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Bash", "input": {"command": f"echo cmd_{i}"}}]}})
    # final assistant carries a usage block → ~95% context, above the 80% threshold
    lines.append({"type": "assistant", "message": {
        "content": [{"type": "text", "text": "ok"}],
        "usage": {"input_tokens": 1000, "cache_read_input_tokens": 189000}}})
    Path(path).write_text("\n".join(json.dumps(x) for x in lines))


with tempfile.TemporaryDirectory() as d:
    home = Path(d)
    (home / ".claude").mkdir()
    tpath = home / "transcript.jsonl"
    make_transcript(tpath)
    sid = "SESS1"

    # ── Phase 1: PreCompact writes the sidecar ───────────────────────────────
    out = run(home, {"hook_event_name": "PreCompact", "session_id": sid,
                     "transcript_path": str(tpath)})
    sidecar = home / ".claude" / ".smart-compact" / f"{sid}.md"
    check("PreCompact writes a sidecar file", sidecar.exists())
    summary = sidecar.read_text() if sidecar.exists() else ""
    check("PreCompact prints display-only systemMessage (not context)",
          '"systemMessage"' in out and "additionalContext" not in out)

    # summary quality
    check("string-content user message parsed + chosen as current task (was the bug)",
          "## Current task\nNow wire the new endpoint into the dashboard UI" in summary)
    check("slash-command output (## heading) is NOT chosen as the task",
          "Context Usage" not in summary.split("## Files modified")[0])

    import importlib.util as _iu
    _spec = _iu.spec_from_file_location("sc_mod", SCRIPT)
    sc = _iu.module_from_spec(_spec); _spec.loader.exec_module(sc)
    check("filler: headings + image placeholders + resume noise dropped, real task kept",
          sc.is_filler("## Context Usage") and sc.is_filler("[Image #1]")
          and sc.is_filler("[Image: source: /x.png]") and sc.is_filler("Continue from where you left off.")
          and sc.is_filler("This session is being continued from a previous conversation that ran out of context.")
          and not sc.is_filler("Refactor the auth module and add tests"))
    check("block-shaped user message also captured",
          "Refactor the auth module" in summary)
    check("resume filler never chosen as task",
          "Continue from where you left off" not in summary.split("## ")[1])
    check("scans whole transcript for files (not just last 20 tool calls)",
          all(f"file_{i}.py" in summary for i in range(10)))
    check("recent commands = last N bash", "echo cmd_19" in summary and "echo cmd_0" not in summary)
    check("harness/interrupt noise excluded from user messages",
          "[Request interrupted" not in summary and "<local-command" not in summary)

    # ── Every-turn Stop refresh keeps the sidecar current, silently ──────────
    sidecar.unlink()  # clear, then prove a Stop turn rebuilds it
    out_stop = run(home, {"hook_event_name": "Stop", "session_id": sid,
                          "transcript_path": str(tpath)})
    check("Stop refreshes the sidecar every turn", sidecar.exists())
    check("Stop emits no output (silent, no decision/systemMessage)", out_stop == "")

    # ── Phase 2: SessionStart(compact) injects it, then clears ───────────────
    out2 = run(home, {"hook_event_name": "SessionStart", "source": "compact", "session_id": sid})
    doc = json.loads(out2) if out2 else {}
    inj = doc.get("hookSpecificOutput", {})
    check("SessionStart(compact) injects via additionalContext",
          inj.get("hookEventName") == "SessionStart" and inj.get("additionalContext") == summary)
    check("sidecar is consumed (deleted) after injection", not sidecar.exists())

    # ── SessionStart on plain startup does nothing ───────────────────────────
    make_transcript(tpath)
    run(home, {"hook_event_name": "PreCompact", "session_id": sid, "transcript_path": str(tpath)})
    out3 = run(home, {"hook_event_name": "SessionStart", "source": "startup", "session_id": sid})
    check("SessionStart(startup) emits nothing", out3 == "")
    check("sidecar preserved when startup (only compact/resume consume it)",
          (home / ".claude" / ".smart-compact" / f"{sid}.md").exists())

    # ── below-threshold context → no summary at all ──────────────────────────
    low = home / "low.jsonl"
    low.write_text(json.dumps({"type": "assistant", "message": {
        "content": [{"type": "text", "text": "hi"}],
        "usage": {"input_tokens": 100, "cache_read_input_tokens": 5000}}}))  # ~2.5%
    run(home, {"hook_event_name": "PreCompact", "session_id": "LOW", "transcript_path": str(low)})
    check("below-threshold context writes no sidecar",
          not (home / ".claude" / ".smart-compact" / "LOW.md").exists())
    run(home, {"hook_event_name": "Stop", "session_id": "LOW", "transcript_path": str(low)})
    check("below-threshold Stop is a no-op (threshold-gated every turn)",
          not (home / ".claude" / ".smart-compact" / "LOW.md").exists())

    # ── /smart-compact command: --preview ignores the threshold (manual peek) ─
    lowp = home / "low_preview.jsonl"
    lowp.write_text("\n".join(json.dumps(x) for x in [
        {"type": "user", "message": {"role": "user", "content": "Refactor the auth module and add tests"}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "Edit", "input": {"file_path": "/proj/auth.py"}}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}],
            "usage": {"input_tokens": 100, "cache_read_input_tokens": 5000}}}]))  # ~2.5%, below threshold
    env = {**os.environ, "HOME": str(home)}
    prev = subprocess.run([sys.executable, SCRIPT, "--preview", str(lowp)],
                          capture_output=True, text=True, env=env, timeout=30).stdout
    check("--preview shows the summary even below threshold (forced)",
          "SMART COMPACT SUMMARY" in prev and "Refactor the auth module" in prev and "/proj/auth.py" in prev)
    miss = subprocess.run([sys.executable, SCRIPT, "--preview", str(home / "nope.jsonl")],
                          capture_output=True, text=True, env=env, timeout=30).stdout
    check("--preview on a missing transcript is graceful",
          "nothing to preserve" in miss or "no active transcript" in miss)

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
