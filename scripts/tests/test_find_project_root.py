#!/usr/bin/env python3
"""Hermetic tests for db.find_project_root — project-root detection + kit exclusion.

Regression cover for the nested ~/.claude/.claude/mental-model.db bug: a session
whose cwd is under the kit dir (~/.claude, itself a git repo) must NOT resolve the
kit as its project root.

Run: python3 scripts/tests/test_find_project_root.py
"""
import os
import sys
import tempfile
from pathlib import Path

# Point HOME at a temp dir BEFORE importing db so its _NON_PROJECT_ROOTS
# (computed from Path.home() at import time) is hermetic. Resolve first so it
# matches on macOS, where /var/folders is a symlink to /private/var/folders.
_TMP_HOME = str(Path(tempfile.mkdtemp()).resolve())
os.environ["HOME"] = _TMP_HOME
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db  # noqa: E402

HOME = Path(_TMP_HOME)
passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


def mkdir(*parts) -> Path:
    p = HOME.joinpath(*parts)
    p.mkdir(parents=True, exist_ok=True)
    return p


# The kit: ~/.claude is a git repo (has both .git and .claude-style markers).
mkdir(".claude", "scripts")
mkdir(".claude", ".git")
mkdir(".git")  # $HOME itself is a git repo

# A real project marked by .git, and another marked only by .claude.
proj_git = mkdir("work", "proj-git")
(proj_git / ".git").mkdir(exist_ok=True)
mkdir("work", "proj-git", "src", "deep")

proj_claude = mkdir("work", "proj-claude")
(proj_claude / ".claude").mkdir(exist_ok=True)

# An unmarked tree directly under $HOME.
unmarked = mkdir("work", "loose")

fpr = db.find_project_root

check("walks up to nearest .git ancestor",
      fpr(proj_git / "src" / "deep") == proj_git.resolve())

check(".claude alone marks a project root",
      fpr(proj_claude) == proj_claude.resolve())

# The bug: cwd under the kit must not resolve the kit (or $HOME) as root.
check("cwd under ~/.claude does NOT resolve kit as root",
      fpr(HOME / ".claude" / "scripts") is None)

check("~/.claude itself is excluded",
      fpr(HOME / ".claude") is None)

check("$HOME itself is excluded even though it's a git repo",
      fpr(HOME) is None)

check("unmarked tree under $HOME resolves to nothing (home excluded)",
      fpr(unmarked) is None)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
