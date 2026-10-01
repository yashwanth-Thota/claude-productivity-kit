#!/usr/bin/env python3
"""Hermetic tests for auto_index.py hook logic.

Tests cover: non-code file skipping, missing index db skipping, code file
with no existing index (no-op), systemMessage only emitted when files changed.

Run: python3 scripts/tests/test_auto_index.py
"""
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "auto_index", str(Path(__file__).resolve().parent.parent / "auto_index.py"))
ai = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ai)

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


def run_hook(payload, fake_root=None, index_db_exists=False, index_stats=None):
    """Run main() with stubbed stdin and optional mocks."""
    out = io.StringIO()
    with patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
         patch.object(sys, "stdout", out):
        if fake_root is not None:
            # Stub _git_root to return fake_root
            with patch.object(ai, "_git_root", return_value=fake_root):
                if index_db_exists:
                    db = fake_root / ".claude" / "code-index.db"
                    db.parent.mkdir(parents=True, exist_ok=True)
                    db.touch()
                if index_stats is not None:
                    with patch("code_index.index", return_value=index_stats):
                        try:
                            ai.main()
                        except SystemExit:
                            pass
                else:
                    try:
                        ai.main()
                    except SystemExit:
                        pass
        else:
            try:
                ai.main()
            except SystemExit:
                pass
    return out.getvalue()


# ── non-code file → silent exit ─────────────────────────────────────────────
out = run_hook({"tool_name": "Write", "tool_input": {"file_path": "/proj/README.md"}, "cwd": "/proj"})
check("non-code file extension (.md) produces no output", out.strip() == "")

out = run_hook({"tool_name": "Edit", "tool_input": {"file_path": "/proj/image.png"}, "cwd": "/proj"})
check("non-code file extension (.png) produces no output", out.strip() == "")

# ── no file_path in input → silent exit ─────────────────────────────────────
out = run_hook({"tool_name": "Write", "tool_input": {}, "cwd": "/proj"})
check("missing file_path is a silent no-op", out.strip() == "")

# ── code file but no code-index.db → silent exit ────────────────────────────
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    out = run_hook(
        {"tool_name": "Write", "tool_input": {"file_path": str(root / "auth.py")}, "cwd": str(root)},
        fake_root=root, index_db_exists=False,
    )
    check("no existing code-index.db → no output (opt-in only)", out.strip() == "")

# ── code file, index exists, no files changed → silent ──────────────────────
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    out = run_hook(
        {"tool_name": "Edit", "tool_input": {"file_path": str(root / "api.ts")}, "cwd": str(root)},
        fake_root=root, index_db_exists=True,
        index_stats={"seen": 10, "changed": 0, "chunks": 100},
    )
    check("0 files changed → no systemMessage (silent)", out.strip() == "")

# ── code file, index exists, files changed → emits systemMessage ────────────
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    out = run_hook(
        {"tool_name": "Write", "tool_input": {"file_path": str(root / "service.py")}, "cwd": str(root)},
        fake_root=root, index_db_exists=True,
        index_stats={"seen": 5, "changed": 2, "chunks": 60},
    )
    check("changed > 0 → systemMessage emitted", '"systemMessage"' in out)
    check("systemMessage mentions file count", '"2 file(s) re-indexed"' in out or "2 file" in out)

# ── MultiEdit uses file_path too ─────────────────────────────────────────────
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    out = run_hook(
        {"tool_name": "MultiEdit", "tool_input": {"file_path": str(root / "router.go")}, "cwd": str(root)},
        fake_root=root, index_db_exists=True,
        index_stats={"seen": 3, "changed": 1, "chunks": 20},
    )
    check("MultiEdit .go file triggers re-index", '"systemMessage"' in out)

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
