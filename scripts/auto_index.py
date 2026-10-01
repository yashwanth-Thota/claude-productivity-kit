#!/usr/bin/env python3
"""PostToolUse hook — incremental code-index refresh after file edits.

Fires after Edit, Write, or MultiEdit. Finds the git root of the edited file
and runs an incremental index pass (only re-embeds changed files, ~fast).

Only runs when a code-index.db already exists for that root — won't silently
create a large index on first write. Users run `index_repo` once to opt in,
then this hook keeps the index current.
"""
import json
import subprocess
import sys
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))

CODE_EXTS = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".kt", ".go", ".rs",
    ".rb", ".php", ".c", ".h", ".cpp", ".hpp", ".cs", ".scala",
    ".swift", ".sql", ".sh", ".vue",
}


def _git_root(path: Path) -> Optional[Path]:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(path.parent if path.is_file() else path),
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            return Path(result.stdout.strip())
    except Exception:
        pass
    return None


def main():
    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    tool_name = hook_input.get("tool_name", "")
    tool_input = hook_input.get("tool_input", {})

    # Extract the edited file path
    file_path = tool_input.get("file_path") or tool_input.get("path") or ""
    if not file_path:
        sys.exit(0)

    p = Path(file_path)
    if p.suffix not in CODE_EXTS:
        sys.exit(0)

    root = _git_root(p)
    if root is None:
        sys.exit(0)

    # session_start_index.py creates the DB on first session; skip if somehow missing
    index_db = root / ".claude" / "code-index.db"
    if not index_db.exists():
        sys.exit(0)

    try:
        from code_index import index
        stats = index(root)          # incremental — skips unchanged files
        changed = stats.get("changed", 0)
        if changed:
            # Emit a quiet system message only when chunks actually changed
            print(json.dumps({
                "systemMessage": f"🔍 code-index: {changed} file(s) re-indexed in {root.name}"
            }))
    except Exception:
        pass   # never block the edit


if __name__ == "__main__":
    main()
