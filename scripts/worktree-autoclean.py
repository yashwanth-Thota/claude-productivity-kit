#!/usr/bin/env python3
"""
SessionStart hook — autocleans worktrees whose branch is already merged.

For every worktree in the session registry:
  - skip the one the current session is inside (never pull the rug out)
  - skip if it has uncommitted changes (dirty → leave it alone)
  - if its branch is merged into origin/<default-branch>, remove the worktree
    directory and unregister the session — but KEEP the local branch.

Merged is detected two ways:
  1. `git merge-base --is-ancestor` — true/rebase/ff merges.
  2. `gh pr list --state merged` fallback — catches squash-merged PRs whose
     commits are no longer ancestors of the default branch.

Safe by construction: any error is swallowed and the hook always exits 0 so a
bad git state can never block session startup.
"""
from claude_home import CLAUDE_HOME
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REGISTRY_PATH = Path(
    os.environ.get("CLAUDE_SESSION_REGISTRY", CLAUDE_HOME / "session-registry.json")
)


def run(args, cwd=None, timeout=10):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def load_registry():
    if not REGISTRY_PATH.exists():
        return {"sessions": []}
    with open(REGISTRY_PATH) as f:
        return json.load(f)


def save_registry(data):
    REGISTRY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(REGISTRY_PATH, "w") as f:
        json.dump(data, f, indent=2)


def default_branch(repo):
    r = run(["git", "-C", repo, "symbolic-ref", "refs/remotes/origin/HEAD"])
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip().rsplit("/", 1)[-1]
    for b in ("main", "master"):
        if run(["git", "-C", repo, "rev-parse", "--verify", f"origin/{b}"]).returncode == 0:
            return b
    return "main"


def is_clean(worktree):
    r = run(["git", "-C", worktree, "status", "--porcelain"])
    return r.returncode == 0 and not r.stdout.strip()


def is_merged(repo, branch, default):
    ancestor = run(["git", "-C", repo, "merge-base", "--is-ancestor", branch, f"origin/{default}"])
    if ancestor.returncode == 0:
        return True
    if shutil.which("gh"):
        try:
            r = run(
                ["gh", "pr", "list", "--head", branch, "--state", "merged", "--json", "number"],
                cwd=repo,
                timeout=8,
            )
            if r.returncode == 0 and r.stdout.strip():
                return bool(json.loads(r.stdout))
        except Exception:
            pass
    return False


def autoclean(registry, cwd):
    """Mutates `registry` in place. Returns list of removed branch names."""
    cwd_resolved = str(Path(cwd).resolve())
    survivors = []
    removed = []

    for s in registry.get("sessions", []):
        repo, worktree, branch = s.get("repo"), s.get("worktree"), s.get("branch")
        wt_path = Path(worktree) if worktree else None

        if not (repo and wt_path and branch) or not wt_path.exists():
            survivors.append(s)
            continue

        wt_resolved = str(wt_path.resolve())
        # Never touch the worktree this session is running in.
        if cwd_resolved == wt_resolved or cwd_resolved.startswith(wt_resolved + os.sep):
            survivors.append(s)
            continue

        if not is_clean(wt_resolved):
            survivors.append(s)
            continue

        if not is_merged(repo, branch, default_branch(repo)):
            survivors.append(s)
            continue

        rm = run(["git", "-C", repo, "worktree", "remove", wt_resolved])
        if rm.returncode == 0:
            removed.append(branch)  # branch kept on disk by design
        else:
            survivors.append(s)

    registry["sessions"] = survivors
    return removed


def main():
    try:
        raw = sys.stdin.read()
        hook_input = json.loads(raw) if raw.strip() else {}
    except Exception:
        hook_input = {}

    cwd = hook_input.get("cwd") or os.getcwd()

    try:
        registry = load_registry()
        removed = autoclean(registry, cwd)
        if removed:
            save_registry(registry)
            joined = ", ".join(removed)
            print(f"[worktree-autoclean] Removed {len(removed)} merged worktree(s), branches kept: {joined}")
    except Exception:
        pass

    sys.exit(0)


if __name__ == "__main__":
    main()
