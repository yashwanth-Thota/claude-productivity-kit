#!/usr/bin/env python3
"""Hermetic tests for overlay_stream.plan_bubble — bubble vs overwrite logic.

Run: python3 scripts/tests/test_overlay_stream.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from overlay_stream import plan_bubble  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


PLACEHOLDER = ("assistant", "", "")   # what show_transcribing appends before streaming


def run(seed, events):
    """Replay (text, msg_key) chunks through plan_bubble exactly as stream_chunk
    mutates self._lines, starting from `seed`. Returns the resulting line list."""
    lines = list(seed)
    for text, key in events:
        last = lines[-1] if lines else None
        action, line = plan_bubble(last, text, key)
        if action == "update":
            lines[-1] = line
        else:
            lines.append(line)
    return lines


# ── the reported bug: two consecutive messages must be two bubbles ───────────
res = run([PLACEHOLDER], [
    ("Working…", "msg_A"),
    ("Working… done", "msg_A"),
    ("Second reply.", "msg_B"),
    ("Second reply. more", "msg_B"),
])
check("two message ids produce two bubbles", len(res) == 2)
check("first bubble holds message A final text", res[0] == ("assistant", "Working… done", "msg_A"))
check("second bubble holds message B final text", res[1] == ("assistant", "Second reply. more", "msg_B"))

# ── single message token streaming stays in one bubble ───────────────────────
res = run([PLACEHOLDER], [("H", "m1"), ("He", "m1"), ("Hello", "m1")])
check("single message stays one bubble", len(res) == 1 and res[0][1] == "Hello")

# ── placeholder is reused, never left empty above the first message ──────────
res = run([PLACEHOLDER], [("first", "m1")])
check("placeholder reused by first chunk (no empty bubble)", res == [("assistant", "first", "m1")])

# ── legacy no-key callers keep overwriting the last assistant bubble ─────────
res = run([("assistant", "prev", "m1")], [("error text", None)])
check("no-key chunk updates last assistant bubble (legacy)", res == [("assistant", "error text", "m1")])

# no-key chunk when last is a user bubble → appends a fresh assistant bubble
res = run([("user", "hi", "")], [("reply", None)])
check("no-key chunk after user bubble appends assistant", res == [("user", "hi", ""), ("assistant", "reply", None)])

# ── diff appended with no key updates the final message bubble ───────────────
res = run([("assistant", "answer", "m2")], [("answer\n\n[diff]", None)])
check("diff (no key) updates final bubble in place", res == [("assistant", "answer\n\n[diff]", "m2")])

# ── empty history → append ───────────────────────────────────────────────────
res = run([], [("hello", "m1")])
check("empty history appends a bubble", res == [("assistant", "hello", "m1")])

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
