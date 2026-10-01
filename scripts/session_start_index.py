#!/usr/bin/env python3
"""SessionStart hook — background code-index refresh.

Spawns a non-blocking subprocess to (re)index the current project's source
so search_code is ready without blocking session startup. Returns immediately;
the main agent is accessible while indexing runs in the background.

- First session in a repo: creates the index automatically (no manual opt-in).
- Subsequent sessions: incremental pass, only re-embeds changed files (~fast).
- Kit headless children are skipped to avoid recursive indexing.
"""
import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent


def _git_root(path: Path):
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(path), capture_output=True, text=True, timeout=5,
        )
        if r.returncode == 0:
            return Path(r.stdout.strip())
    except Exception:
        pass
    return None


def main():
    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    # Don't recurse into kit-spawned headless children
    if os.environ.get("CLAUDE_KIT_CHILD"):
        sys.exit(0)

    cwd = hook_input.get("cwd") or os.getcwd()
    root = _git_root(Path(cwd))
    if root is None:
        sys.exit(0)

    python = os.environ.get("CLAUDE_KIT_PYTHON", sys.executable)

    # Spawn index as a detached background process — returns immediately.
    # stdout/stderr go to a log file so errors are inspectable but silent.
    log_path = root / ".claude" / "code-index-log.txt"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(log_path, "w")
        subprocess.Popen(
            [python, str(SCRIPTS_DIR / "code_index.py"), "index", str(root)],
            stdout=log, stderr=log,
            start_new_session=True,   # detach from parent process group
        )
    except Exception:
        pass   # never block session start


if __name__ == "__main__":
    main()
