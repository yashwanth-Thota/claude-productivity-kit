#!/usr/bin/env python3
"""
Preserve in-progress work across context compaction.

Two-phase, because a PreCompact hook's output is display-only — its `systemMessage`
is shown to the user but NOT injected into the compacted context (see Claude Code
hooks docs). The only field that survives compaction is SessionStart's
`hookSpecificOutput.additionalContext`. So:

  • PreCompact  → build a summary from the (still-full) transcript, write it to a
                  sidecar file keyed by session_id.
  • SessionStart (source compact|resume) → read that sidecar and re-inject it via
                  additionalContext, then delete it.

  • Stop       → same refresh, run silently every turn, so the sidecar is always
                  current (not just whatever existed at the compaction instant).

The same script handles all three events; it branches on `hook_event_name`. The
refresh is threshold-gated (only maintained once context passes trigger_threshold_percent),
so early low-context turns are a cheap no-op.

Config: ~/.claude/smart-compact.config.json
  trigger_threshold_percent  - only summarize if context usage >= this (default 80)
  max_files                  - max changed files to list (default 20)
  max_commands               - max bash commands to list (default 5)
  max_user_messages          - max user messages to include (default 3)
  context_window_tokens      - used to calculate % from token counts (default 200000)
"""
from claude_home import CLAUDE_HOME
import json, sys, re
from pathlib import Path

CONFIG_PATH = CLAUDE_HOME / "smart-compact.config.json"
SIDECAR_DIR = CLAUDE_HOME / ".smart-compact"

DEFAULTS = {
    "trigger_threshold_percent": 80,
    "max_files": 20,
    "max_commands": 5,
    "max_user_messages": 3,
    "context_window_tokens": 200000,
}

# Resume/confirmation/harness noise that must never be mistaken for the real task.
_FILLER_RE = re.compile(
    r"^(continue from where you left off|continue|resume|proceed|go on|"
    r"\[request interrupted|yes|no|ok|okay|sure|k|lgtm|great|perfect|thanks|"
    r"thank you|looks good|nice|cool|done|next)\b",
    re.I,
)


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH) as f:
                return {**DEFAULTS, **json.load(f)}
        except Exception:
            pass
    return DEFAULTS.copy()


def is_filler(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if t.startswith("<"):            # <system-reminder>, <local-command-*>, <command-name>, etc.
        return True
    if re.match(r"#{1,6}\s", t):     # markdown heading = slash-command / tool output (e.g. /context)
        return True
    if t.startswith("[Image"):       # synthesized image-attachment placeholder, not a task
        return True
    if t.startswith("This session is being continued from a previous conversation"):
        return True                  # Claude Code's auto-compaction summary, not a user message
    return bool(_FILLER_RE.match(t))


def sidecar_path(session_id: str) -> Path:
    return SIDECAR_DIR / f"{session_id or 'unknown'}.md"


def estimate_context_percent(entries: list, context_window: int):
    """Return % used from the most recent assistant usage block, or None if unavailable."""
    for e in reversed(entries):
        if e.get("type") == "assistant":
            usage = e.get("message", {}).get("usage", {})
            if usage:
                total = (
                    usage.get("input_tokens", 0)
                    + usage.get("cache_read_input_tokens", 0)
                    + usage.get("cache_creation_input_tokens", 0)
                )
                if total > 0:
                    return min(100.0, (total / context_window) * 100)
    return None


def parse_transcript(path: str) -> list:
    if not path or not Path(path).exists():
        return []
    entries = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return entries


def extract_user_messages(entries: list) -> list:
    """Substantive user text only — resume filler and harness tags dropped."""
    msgs = []
    for e in entries:
        if e.get("type") == "user":
            msg = e.get("message", {})
            texts = []
            if isinstance(msg, dict):
                content = msg.get("content", "")
                if isinstance(content, str):           # common shape: plain-string user text
                    texts.append(content)
                elif isinstance(content, list):        # block shape: pull the text blocks
                    for block in content:
                        if isinstance(block, dict) and block.get("type") == "text":
                            texts.append(block["text"])
            elif isinstance(msg, str):
                texts.append(msg)
            for t in texts:
                if not is_filler(t):
                    msgs.append(t.strip())
    return msgs


def extract_tool_calls(entries: list) -> list:
    """ALL tool calls across the transcript (name + input), in order."""
    calls = []
    for e in entries:
        if e.get("type") == "assistant":
            msg = e.get("message", {})
            for block in msg.get("content", []):
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    calls.append({"name": block.get("name", ""), "input": block.get("input", {})})
    return calls


def extract_file_changes(tool_calls: list, max_files: int) -> list:
    """Most-recent distinct files written/edited anywhere in the session."""
    files = []
    for c in reversed(tool_calls):   # newest first
        if c["name"] in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
            path = c["input"].get("file_path") or c["input"].get("path", "")
            if path and path not in files:
                files.append(path)
        if len(files) >= max_files:
            break
    return list(reversed(files))     # back to chronological order for display


def extract_bash_commands(tool_calls: list, max_commands: int) -> list:
    cmds = []
    for c in tool_calls:
        if c["name"] == "Bash":
            cmd = c["input"].get("command", "")
            cmd = re.sub(r"^rtk bash -c\s+'?", "", cmd).rstrip("'")  # trim rtk wrapper
            if cmd and len(cmd) < 200:
                cmds.append(cmd)
    return cmds[-max_commands:]


def extract_current_task(user_msgs: list) -> str:
    for msg in reversed(user_msgs):
        if len(msg) > 20:
            return msg[:300] + ("..." if len(msg) > 300 else "")
    return user_msgs[-1][:300] if user_msgs else ""


def extract_todos(entries: list) -> list:
    """Pull any TodoWrite items still in_progress or pending."""
    todos = []
    for e in entries:
        if e.get("type") == "tool_result":
            for block in e.get("content", []):
                if isinstance(block, dict) and "todos" in str(block):
                    try:
                        for t in json.loads(block.get("content", "[]")):
                            if t.get("status") in ("in_progress", "pending"):
                                todos.append(f"[{t['status']}] {t['content']}")
                    except Exception:
                        pass
    return todos[-10:]


def build_summary(transcript_path: str, cfg: dict) -> str:
    entries = parse_transcript(transcript_path)
    if not entries:
        return ""

    pct = estimate_context_percent(entries, cfg["context_window_tokens"])
    if pct is not None and pct < cfg["trigger_threshold_percent"]:
        return ""

    user_msgs = extract_user_messages(entries)
    tool_calls = extract_tool_calls(entries)
    changed_files = extract_file_changes(tool_calls, cfg["max_files"])
    recent_commands = extract_bash_commands(tool_calls, cfg["max_commands"])
    todos = extract_todos(entries)
    current_task = extract_current_task(user_msgs)
    pct_str = f"{pct:.0f}%" if pct is not None else "unknown"

    lines = [f"=== SMART COMPACT SUMMARY (context at ~{pct_str}, "
             f"threshold {cfg['trigger_threshold_percent']}%) ===", ""]
    if current_task:
        lines += ["## Current task", current_task, ""]
    if todos:
        lines += ["## Open todos", *todos, ""]
    if changed_files:
        lines += ["## Files modified this session", *[f"  - {f}" for f in changed_files], ""]
    if recent_commands:
        lines += [f"## Recent shell commands (last {cfg['max_commands']})",
                  *[f"  $ {c}" for c in recent_commands], ""]
    if user_msgs:
        n = cfg["max_user_messages"]
        lines += [f"## Last {n} user messages", *[f"  > {m[:200]}" for m in user_msgs[-n:]], ""]
    lines += ["=== END SUMMARY — resume from here after compaction ==="]
    return "\n".join(lines)


def refresh_sidecar(hook_input: dict, cfg: dict) -> str:
    """Rebuild the summary from the current transcript and persist it to the sidecar.
    Called every turn (Stop) and again just before compaction (PreCompact) so the
    preserved state is always current. Returns the summary ("" if below threshold)."""
    summary = build_summary(hook_input.get("transcript_path", ""), cfg)
    if not summary:
        return ""
    sid = hook_input.get("session_id") or "unknown"
    try:
        SIDECAR_DIR.mkdir(parents=True, exist_ok=True)
        sidecar_path(sid).write_text(summary)
    except Exception:
        return ""
    return summary


def handle_sessionstart(hook_input: dict, cfg: dict):
    """After compaction/resume, re-inject the stashed summary so it survives."""
    if hook_input.get("source") not in ("compact", "resume"):
        return
    p = sidecar_path(hook_input.get("session_id") or "unknown")
    try:
        summary = p.read_text() if p.exists() else ""
    except Exception:
        summary = ""
    if not summary:
        return
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext": summary,
    }}))
    try:
        p.unlink()
    except Exception:
        pass


def latest_transcript() -> str:
    """Newest session transcript under ~/.claude/projects/*/ — the active session."""
    projects = CLAUDE_HOME / "projects"
    if not projects.exists():
        return ""
    files = list(projects.glob("*/*.jsonl"))
    if not files:
        return ""
    return str(max(files, key=lambda p: p.stat().st_mtime))


def preview(argv) -> None:
    """`--preview [transcript_path]` — print what smart-compact would preserve right
    now, ignoring the threshold (a manual peek isn't gated on context being high)."""
    cfg = {**load_config(), "trigger_threshold_percent": 0}
    args = [a for a in argv if a != "--preview"]
    tp = args[0] if args else latest_transcript()
    summary = build_summary(tp, cfg) if tp else ""
    print(summary or "smart-compact: no active transcript found, or nothing to preserve yet.")


def main():
    if "--preview" in sys.argv:
        preview(sys.argv[1:])
        return

    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    cfg = load_config()
    event = hook_input.get("hook_event_name", "")
    if event == "Stop":
        refresh_sidecar(hook_input, cfg)          # silent every-turn refresh
    elif event == "PreCompact":
        if refresh_sidecar(hook_input, cfg):      # final refresh before compaction
            # Display-only (not injected) — just confirms capture to the user.
            print(json.dumps({"systemMessage": "🧠 smart-compact: session state captured; "
                                                "re-injecting after compaction."}))
    elif event == "SessionStart":
        handle_sessionstart(hook_input, cfg)


if __name__ == "__main__":
    main()
