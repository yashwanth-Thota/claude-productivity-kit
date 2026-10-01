#!/usr/bin/env python3
"""
PreToolUse hook — enforces a pre-push quality gate.

Before `git push`, Claude must self-review the diff, add/adjust tests for
changed code, and run lint + tests. This hook blocks the first push attempt
with that checklist, then allows the identical retry through (so Claude does
the work, then pushes). Each distinct push command is gated exactly once.

The lint/test commands in the checklist are detected from the repo's toolchain
(Gradle, Maven, pnpm, yarn, npm, Cargo, Go, Python) rather than hardcoded.
"""
from claude_home import CLAUDE_HOME
import json, sys, hashlib, re, os
from pathlib import Path

GATE_DIR = CLAUDE_HOME / ".push-gate"
SESSION_ID_FILE = CLAUDE_HOME / "active-session-id"

PUSH_RE = re.compile(r"\bgit\s+push\b")


def session_id() -> str:
    try:
        sid = SESSION_ID_FILE.read_text().strip()
    except Exception:
        sid = ""
    return sid or "default"


def cmd_key(command: str) -> str:
    return hashlib.sha256(command.strip().encode("utf-8")).hexdigest()[:16]


def deny(reason: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }))
    sys.exit(0)


def find_repo_root(start: Path) -> Path:
    cur = start
    for _ in range(40):
        if (cur / ".git").exists():
            return cur
        if cur.parent == cur:
            break
        cur = cur.parent
    return start


def detect_checks(root: Path):
    """Return (lint_cmd, test_cmd) appropriate for the repo's toolchain."""
    def has(*names):
        return any((root / n).exists() for n in names)

    if has("gradlew", "build.gradle", "build.gradle.kts",
           "settings.gradle", "settings.gradle.kts"):
        return ("./gradlew spotlessCheck checkstyleMain checkstyleTest", "./gradlew test")
    if has("pom.xml", "mvnw"):
        return ("./mvnw -q -DskipTests verify", "./mvnw test")
    if has("pnpm-lock.yaml"):
        return ("pnpm lint", "pnpm test:run")
    if has("yarn.lock"):
        return ("yarn lint", "yarn test")
    if has("package-lock.json", "package.json"):
        return ("npm run lint", "npm test")
    if has("Cargo.toml"):
        return ("cargo clippy --all-targets", "cargo test")
    if has("go.mod"):
        return ("go vet ./...", "go test ./...")
    if has("pyproject.toml", "setup.py", "setup.cfg"):
        return ("ruff check .", "pytest")
    return ("<project lint command>", "<project test command>")


def build_checklist(lint: str, test: str) -> str:
    return (
        "Pre-push quality gate — complete these before pushing, then run the exact "
        "same `git push` again to proceed:\n"
        "1. Self-review the diff: `git diff @{upstream}...HEAD` (or `git diff origin/HEAD...HEAD`). "
        "Confirm every changed line traces to the task; no stray debug code, leftovers, or unrelated edits.\n"
        "2. Add or update tests for new/changed code (happy path + edge cases). New code without tests is not done.\n"
        "3. Run lint: `" + lint + "`\n"
        "4. Run tests: `" + test + "`\n"
        "Fix anything that fails. Once review is clean and lint + tests pass, re-run the same push command "
        "and it will go through."
    )


def main():
    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    command = hook_input.get("tool_input", {}).get("command", "")
    if not command or not PUSH_RE.search(command):
        sys.exit(0)

    # Skip pushes that don't publish code (dry runs)
    if "--dry-run" in command:
        sys.exit(0)

    GATE_DIR.mkdir(parents=True, exist_ok=True)
    marker = GATE_DIR / f"{session_id()}.key"
    key = cmd_key(command)

    if marker.exists():
        try:
            acked = marker.read_text().strip()
        except Exception:
            acked = ""
        if acked == key:
            # Same push retried after the gate — allow and re-arm for next push.
            try:
                marker.unlink()
            except Exception:
                pass
            sys.exit(0)

    marker.write_text(key)

    cwd = hook_input.get("cwd") or os.getcwd()
    root = find_repo_root(Path(cwd))
    lint, test = detect_checks(root)
    deny(build_checklist(lint, test))


if __name__ == "__main__":
    main()
