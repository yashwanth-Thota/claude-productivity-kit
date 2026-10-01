#!/usr/bin/env python3
"""
Integration tests for worktree-autoclean.py using real git repos.

Run: python3 scripts/tests/test_worktree_autoclean.py
Exits 0 if all pass, 1 otherwise. No external test framework required.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
SCRIPT = Path(__file__).resolve().parents[1] / "worktree-autoclean.py"


def load_module():
    spec = importlib.util.spec_from_file_location("worktree_autoclean", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), *args], check=True,
                   capture_output=True, text=True)


def make_repo(root):
    """origin (bare) + a clone with main pushed. Returns clone path."""
    origin = root / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)],
                   check=True, capture_output=True)
    clone = root / "clone"
    subprocess.run(["git", "clone", str(origin), str(clone)],
                   check=True, capture_output=True)
    git(clone, "config", "user.email", "t@t.t")
    git(clone, "config", "user.name", "t")
    (clone / "README").write_text("hello\n")
    git(clone, "add", "README")
    git(clone, "commit", "-m", "init")
    git(clone, "push", "origin", "main")
    git(clone, "remote", "set-head", "origin", "main")
    return clone


def add_worktree(clone, branch, wt_path, extra_commit=False):
    git(clone, "worktree", "add", "-b", branch, str(wt_path))
    if extra_commit:
        (Path(wt_path) / f"{branch}.txt").write_text("work\n")
        git(wt_path, "add", ".")
        git(wt_path, "commit", "-m", f"work on {branch}")


def results():
    passed = failed = 0

    def check(name, cond):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  ok   {name}")
        else:
            failed += 1
            print(f"  FAIL {name}")

    return check, lambda: (passed, failed)


def main():
    mod = load_module()
    check, tally = results()

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        clone = make_repo(root)

        # feat-merged: branch merged into main → should be removed, branch kept
        merged_wt = root / "wt-merged"
        add_worktree(clone, "feat-merged", merged_wt, extra_commit=True)
        git(clone, "merge", "--no-ff", "feat-merged", "-m", "merge feat")
        git(clone, "push", "origin", "main")

        # feat-open: unmerged branch → should survive
        open_wt = root / "wt-open"
        add_worktree(clone, "feat-open", open_wt, extra_commit=True)

        # feat-dirty: merged branch but dirty tree → should survive
        dirty_wt = root / "wt-dirty"
        add_worktree(clone, "feat-dirty", dirty_wt, extra_commit=True)
        git(clone, "merge", "--no-ff", "feat-dirty", "-m", "merge dirty")
        git(clone, "push", "origin", "main")
        (dirty_wt / "uncommitted.txt").write_text("scratch\n")

        registry = {"sessions": [
            {"id": "a", "repo": str(clone), "worktree": str(merged_wt), "branch": "feat-merged", "task": "x"},
            {"id": "b", "repo": str(clone), "worktree": str(open_wt), "branch": "feat-open", "task": "y"},
            {"id": "c", "repo": str(clone), "worktree": str(dirty_wt), "branch": "feat-dirty", "task": "z"},
        ]}

        removed = mod.autoclean(registry, cwd=str(root))

        check("merged worktree reported removed", removed == ["feat-merged"])
        check("merged worktree dir gone", not merged_wt.exists())
        check("merged branch kept", branch_exists(clone, "feat-merged"))
        check("merged session unregistered",
              "feat-merged" not in [s["branch"] for s in registry["sessions"]])

        check("open worktree survives", open_wt.exists())
        check("open session kept", "feat-open" in [s["branch"] for s in registry["sessions"]])

        check("dirty merged worktree survives", dirty_wt.exists())
        check("dirty session kept", "feat-dirty" in [s["branch"] for s in registry["sessions"]])

        # current-session guard: rebuild a merged worktree, but pass cwd inside it
        guard_wt = root / "wt-guard"
        add_worktree(clone, "feat-guard", guard_wt, extra_commit=True)
        git(clone, "merge", "--no-ff", "feat-guard", "-m", "merge guard")
        git(clone, "push", "origin", "main")
        reg2 = {"sessions": [
            {"id": "g", "repo": str(clone), "worktree": str(guard_wt), "branch": "feat-guard", "task": "g"},
        ]}
        removed2 = mod.autoclean(reg2, cwd=str(guard_wt))
        check("current worktree not removed even if merged", guard_wt.exists() and removed2 == [])

    passed, failed = tally()
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


def branch_exists(clone, branch):
    r = subprocess.run(["git", "-C", str(clone), "rev-parse", "--verify", branch],
                       capture_output=True, text=True)
    return r.returncode == 0


if __name__ == "__main__":
    main()
