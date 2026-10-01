#!/usr/bin/env python3
"""Hermetic tests for session_start_index.py.

Tests: CLAUDE_KIT_CHILD skip, no-git-root skip, background Popen spawned
on a real git cwd, and that the hook returns immediately (non-blocking).

Run: python3 scripts/tests/test_session_start_index.py
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

spec = importlib.util.spec_from_file_location(
    "ssi", str(Path(__file__).resolve().parent.parent / "session_start_index.py"))
ssi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ssi)

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


def run_hook(payload, env_extra=None):
    env = {k: v for k, v in os.environ.items()}
    env.pop("CLAUDE_KIT_CHILD", None)
    if env_extra:
        env.update(env_extra)
    out = io.StringIO()
    with patch.dict(os.environ, env, clear=True), \
         patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
         patch.object(sys, "stdout", out):
        try:
            ssi.main()
        except SystemExit:
            pass
    return out.getvalue()


# ── kit child skipped ────────────────────────────────────────────────────────
popen_mock = MagicMock()
with patch("subprocess.Popen", popen_mock):
    run_hook({"cwd": "/some/repo"}, env_extra={"CLAUDE_KIT_CHILD": "1"})
check("CLAUDE_KIT_CHILD env set → Popen never called", not popen_mock.called)

# ── no git root → silent exit ────────────────────────────────────────────────
popen_mock = MagicMock()
with patch.object(ssi, "_git_root", return_value=None), \
     patch("subprocess.Popen", popen_mock):
    run_hook({"cwd": "/not/a/git/repo"})
check("no git root → Popen never called", not popen_mock.called)

# ── git root found → Popen spawned with index command ───────────────────────
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    popen_mock = MagicMock()
    with patch.object(ssi, "_git_root", return_value=root), \
         patch("subprocess.Popen", popen_mock):
        run_hook({"cwd": str(root)})

    check("git root found → Popen called once", popen_mock.call_count == 1)
    args = popen_mock.call_args[0][0]  # first positional: the command list
    check("Popen command includes 'index'", "index" in args)
    check("Popen command targets the root", str(root) in args)
    kwargs = popen_mock.call_args[1]
    check("start_new_session=True (detached)", kwargs.get("start_new_session") is True)

# ── malformed stdin → silent exit ────────────────────────────────────────────
popen_mock = MagicMock()
out = io.StringIO()
with patch("subprocess.Popen", popen_mock), \
     patch.object(sys, "stdin", io.StringIO("not json")), \
     patch.object(sys, "stdout", out):
    try:
        ssi.main()
    except SystemExit:
        pass
check("malformed stdin → Popen never called", not popen_mock.called)

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
