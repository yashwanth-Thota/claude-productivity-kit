#!/usr/bin/env python3
"""Hermetic tests for claude_cli — fence stripping, JSON parse, recursion sentinel.

Covers the parsing shared by session-replay / discernment-scorer / extract_contract
without spawning a real `claude -p`.

Run: python3 scripts/tests/test_claude_cli.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import claude_cli as cc  # noqa: E402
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


# --- strip_fences ---
check("plain text is untouched",
      cc.strip_fences('{"a": 1}') == '{"a": 1}')

check("```json fence stripped",
      cc.strip_fences('```json\n{"a": 1}\n```') == '{"a": 1}')

check("bare ``` fence stripped",
      cc.strip_fences('```\n{"a": 1}\n```') == '{"a": 1}')

check("surrounding whitespace trimmed",
      cc.strip_fences('  \n{"a": 1}\n  ') == '{"a": 1}')

check("multiline body inside fence preserved",
      json.loads(cc.strip_fences('```json\n{\n  "a": 1,\n  "b": 2\n}\n```')) == {"a": 1, "b": 2})

# --- ask() parses the --output-format json envelope and records spend ---
class _FakeCompleted:
    def __init__(self, stdout, returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


class _FakeSub:
    """Stand-in for the `subprocess` module used inside claude_cli.ask()."""
    def __init__(self, completed):
        self._completed = completed
        self.last_cmd = None

    def run(self, cmd, **kw):
        self.last_cmd = cmd
        return self._completed


_real_ask = cc.ask  # capture before the ask_json test stubs cc.ask out
_orig_sub = cc.subprocess

with tempfile.TemporaryDirectory() as _d:
    _db = Path(_d) / "spend.db"
    st.DB_PATH = _db  # route best-effort spend logging to a throwaway DB

    _envelope = json.dumps({
        "result": '```json\n{"score": 9}\n```',
        "is_error": False,
        "usage": {"input_tokens": 120, "output_tokens": 30,
                  "cache_read_input_tokens": 7, "cache_creation_input_tokens": 4},
        "total_cost_usd": 0.00042,
        "session_id": "kit-child-1",
        "modelUsage": {"claude-haiku-4-5": {}},
    })
    try:
        cc.subprocess = _FakeSub(_FakeCompleted(_envelope))
        _out = _real_ask("score this", model="haiku")
        check("ask() returns envelope .result text", _out == '```json\n{"score": 9}\n```')
        check("ask() requested --output-format json",
              "--output-format" in cc.subprocess.last_cmd and "json" in cc.subprocess.last_cmd)

        _rows = st.read_hook_spend(db_path=_db)
        check("ask() logged exactly one hook call", len(_rows) == 1)
        check("ask() logged resolved model from modelUsage", _rows[0]["model"] == "claude-haiku-4-5")
        check("ask() logged cost from total_cost_usd", abs(_rows[0]["cost_usd"] - 0.00042) < 1e-9)
        check("ask() logged token usage", _rows[0]["input_tokens"] == 120 and _rows[0]["output_tokens"] == 30)

        # older CLI without JSON output-format: stdout is already the answer
        cc.subprocess = _FakeSub(_FakeCompleted("plain answer, no json"))
        check("ask() falls back to raw stdout when output isn't JSON",
              _real_ask("hi") == "plain answer, no json")

        # error envelope raises like the old failure path
        cc.subprocess = _FakeSub(_FakeCompleted(json.dumps({"result": "", "is_error": True})))
        _raised = False
        try:
            _real_ask("boom")
        except RuntimeError:
            _raised = True
        check("ask() raises on an error envelope", _raised)
    finally:
        cc.subprocess = _orig_sub

# --- ask_json parses fenced JSON (stub out the CLI call) ---
cc.ask = lambda prompt, model=None, timeout=60: '```json\n{"composite": 7.5, "ok": true}\n```'
check("ask_json returns parsed dict from fenced output",
      cc.ask_json("score this") == {"composite": 7.5, "ok": True})

# --- recursion sentinel ---
os.environ.pop(cc.KIT_CHILD_ENV, None)
check("is_kit_child() false when env unset", cc.is_kit_child() is False)
os.environ[cc.KIT_CHILD_ENV] = "1"
check("is_kit_child() true when env=1", cc.is_kit_child() is True)
os.environ[cc.KIT_CHILD_ENV] = "0"
check("is_kit_child() false when env=0", cc.is_kit_child() is False)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
