#!/usr/bin/env python3
"""SessionStart hook — symlink shared .claude resources into git worktrees.

When Claude starts inside a git worktree, replaces per-worktree copies of
mental-model.db, code-index.db, docs/, and tasks/ with symlinks pointing
to the main repo's .claude/ so all worktrees share the same index and context.

Existing files in the worktree .claude/ are backed up as <name>.worktree-backup
before being replaced.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

SHARED = ["mental-model.db", "code-index.db", "docs", "tasks", "prime-results.md"]


def git(*args, cwd):
    r = subprocess.run(
        ["git"] + list(args), cwd=str(cwd),
        capture_output=True, text=True, timeout=5,
    )
    return r.stdout.strip() if r.returncode == 0 else None


def main():
    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    if os.environ.get("CLAUDE_KIT_CHILD"):
        sys.exit(0)

    cwd = Path(hook_input.get("cwd") or os.getcwd()).resolve()

    git_dir = git("rev-parse", "--git-dir", cwd=cwd)
    common_dir = git("rev-parse", "--git-common-dir", cwd=cwd)

    if not git_dir or not common_dir:
        sys.exit(0)

    # Resolve both to absolute paths for comparison
    abs_git_dir = (cwd / git_dir).resolve() if not Path(git_dir).is_absolute() else Path(git_dir).resolve()
    abs_common_dir = (cwd / common_dir).resolve() if not Path(common_dir).is_absolute() else Path(common_dir).resolve()

    if abs_git_dir == abs_common_dir:
        sys.exit(0)  # not in a worktree

    # Submodule guard — submodules also have git-dir != common-dir
    superproject = git("rev-parse", "--show-superproject-working-tree", cwd=cwd)
    if superproject:
        sys.exit(0)

    main_root = abs_common_dir.parent
    main_claude = main_root / ".claude"

    if not main_claude.is_dir():
        sys.exit(0)

    worktree_claude = cwd / ".claude"
    if not worktree_claude.is_dir():
        sys.exit(0)

    # Don't link if worktree .claude IS the main .claude (shouldn't happen, but guard)
    if worktree_claude.resolve() == main_claude.resolve():
        sys.exit(0)

    linked = []
    for name in SHARED:
        target = main_claude / name
        link = worktree_claude / name

        if link.is_symlink():
            continue  # already linked, skip

        if not target.exists():
            continue  # nothing in main repo to link to yet

        if link.exists():
            backup = worktree_claude / f"{name}.worktree-backup"
            link.rename(backup)

        rel = os.path.relpath(str(target), str(worktree_claude))
        link.symlink_to(rel)
        linked.append(name)

    if linked:
        print(json.dumps({
            "systemMessage": f"🔗 Worktree .claude/ linked: {', '.join(linked)} → main repo"
        }))


if __name__ == "__main__":
    main()
