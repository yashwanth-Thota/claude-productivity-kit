#!/usr/bin/env python3
"""
UserPromptSubmit hook — session contract manager.

First message of a session:
  - Uses `claude -p` (Haiku) to extract Product / Process / Performance goals + effort level
  - Saves contract to ~/.claude/session-contracts/<session_id>.json
  - Injects it as hookSpecificOutput.additionalContext so Claude is anchored to the goals

Every subsequent message:
  - Re-injects the contract as a lightweight reminder
  - Detects topic drift: if the new prompt looks like a new task that diverges
    from the original domain, injects a warning asking Claude to flag it inline
    and suggest starting a fresh session
"""
from claude_home import CLAUDE_HOME
import json, sys, time, subprocess
from pathlib import Path
from typing import Optional

SCRIPTS_DIR = Path(__file__).parent
sys.path.insert(0, str(SCRIPTS_DIR))
from claude_cli import ask_json, is_kit_child

CONTRACTS_DIR    = CLAUDE_HOME / "session-contracts"
POMODORO_SIGNAL  = CLAUDE_HOME / "pomodoro-signal.json"
MIN_CHARS        = 40

EFFORT_MINUTES = {"quick": 25, "normal": 50, "deep": 90}

# Prompts that are pure questions / conversational — skip contract extraction
SKIP_PATTERNS = ["what is", "what's", "how does", "can you", "do you",
                 "tell me about", "explain ", "why is", "when did", "who is"]

# Signals a new-task intent (as opposed to a follow-up in the current context)
TASK_KEYWORDS = ["implement", "add", "build", "fix", "refactor", "create",
                 "update", "migrate", "write", "set up", "integrate", "replace",
                 "remove", "help me", "i need", "i want", "make"]

EXTRACT_PROMPT = """\
Extract a session contract from this opening message.
Return ONLY valid JSON — no prose, no markdown fences.

Message: {prompt}

{{
  "product": "<what they want to create/achieve, ≤12 words>",
  "process": "<how they want it approached, or 'unspecified'>",
  "performance": "<desired tone/depth/behavior, or 'unspecified'>",
  "effort": "quick | normal | deep",
  "domain_keywords": ["3-8 core topic words lowercase"],
  "session_title": "<5-word title for this session>"
}}

effort rules: 'quick' if they signal speed/simplicity, 'deep' if they signal \
thoroughness/research/comprehensive, else 'normal'."""


def is_conversational(p: str) -> bool:
    return (p.endswith("?") or any(p.startswith(x) for x in SKIP_PATTERNS))


def is_task_intent(p: str) -> bool:
    return any(kw in p for kw in TASK_KEYWORDS)


def contract_path(session_id: str) -> Path:
    return CONTRACTS_DIR / f"{session_id}.json"


def load_contract(session_id: str) -> Optional[dict]:
    p = contract_path(session_id)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text())
    except Exception:
        return None


def save_contract(session_id: str, contract: dict):
    CONTRACTS_DIR.mkdir(parents=True, exist_ok=True)
    contract["session_id"] = session_id
    contract["ts"] = time.time()
    contract_path(session_id).write_text(json.dumps(contract, indent=2))


# ── Goal checklist ───────────────────────────────────────────────────────────
# A session accretes multiple goals over its life (a config audit, then a bug
# fix, then a UI change). One frozen goal is always either stale or churning, so
# the contract carries a goals[] checklist: exactly one goal is "active" at a
# time, and prior goals are retired to "done" rather than discarded. The active
# goal's fields are mirrored to the top level so every reader that predates the
# checklist (the scorer, the pomodoro signal, the monitor) keeps working without
# knowing goals[] exists — and so the scorer judges against the active goal only.
GOAL_FIELDS = ("product", "process", "performance", "effort",
               "domain_keywords", "session_title")


def _goal_entry(source: dict, status: str) -> dict:
    entry = {k: source.get(k) for k in GOAL_FIELDS}
    entry["status"] = status
    return entry


def _mirror_active(contract: dict) -> dict:
    """Copy the active goal's fields up to the top level (backward-compat mirror)."""
    active = next((g for g in reversed(contract.get("goals", []))
                   if g.get("status") == "active"), None)
    if active:
        for k in GOAL_FIELDS:
            if active.get(k) is not None:
                contract[k] = active[k]
    return contract


def _ensure_goals(contract: dict) -> dict:
    """Migrate a legacy flat contract to the goals[] checklist shape in place."""
    if not contract.get("goals"):
        contract["goals"] = [_goal_entry(contract, "active")]
    return contract


def build_contract(extracted: dict) -> dict:
    """Wrap a freshly extracted goal as a one-item checklist; top-level fields
    stay as the active-goal mirror."""
    contract = dict(extracted)
    contract["goals"] = [_goal_entry(extracted, "active")]
    return contract


def append_goal(contract: dict, extracted: dict) -> dict:
    """The task shifted: retire the current active goal to 'done' and append the
    new one as active, preserving the full session checklist."""
    _ensure_goals(contract)
    for g in contract["goals"]:
        if g.get("status") == "active":
            g["status"] = "done"
    contract["goals"].append(_goal_entry(extracted, "active"))
    return _mirror_active(contract)


def extract_contract(prompt: str) -> Optional[dict]:
    try:
        return ask_json(EXTRACT_PROMPT.format(prompt=prompt[:800]), timeout=45)
    except Exception:
        return None


def drift_score(prompt_lower: str, keywords: list) -> float:
    """Fraction of domain keywords absent from the new prompt. 1.0 = total drift."""
    if not keywords:
        return 0.0
    absent = sum(1 for k in keywords if k not in prompt_lower)
    return absent / len(keywords)


def _temporal_context() -> str:
    """Return a short note about the current time that may inform response style."""
    from datetime import datetime
    now = datetime.now()
    hour = now.hour
    weekday = now.weekday()  # 0=Mon … 6=Sun
    parts = []
    if hour < 6:
        parts.append("⚠️  Working very late (after midnight) — keep responses concise, prioritise clarity over completeness.")
    elif hour >= 22:
        parts.append("🌙  Late-night session — be especially clear and decisive; fatigue affects judgement.")
    elif hour < 9:
        parts.append("🌅  Early morning — user may be in rapid-fire mode before standup; prefer crisp answers.")
    if weekday >= 5:
        parts.append("📅  Weekend session — likely personal/exploration work, not production.")
    return "\n".join(parts)


def _focus_lock_context() -> str:
    """Inject active focus lock constraint if one is set."""
    lock_path = CLAUDE_HOME / "focus-lock.json"
    if not lock_path.exists():
        return ""
    try:
        lock = json.loads(lock_path.read_text())
        if not lock.get("active"):
            return ""
        goal = lock.get("goal", "")
        blocked = lock.get("blocked_topics", [])
        if not goal:
            return ""
        lines = [f"[FOCUS LOCK] Goal: {goal}"]
        if blocked:
            lines.append(f"Blocked topics: {', '.join(blocked)}")
        lines.append("Stay on goal. Flag any off-topic requests before addressing them.")
        return "\n".join(lines)
    except Exception:
        return ""


def format_contract_context(c: dict) -> str:
    effort_map = {
        "quick": "Be efficient — avoid over-engineering, skip elaborate preamble.",
        "deep":  "Think thoroughly — explore edge cases, surface tradeoffs, don't rush.",
        "normal": "",
    }
    effort_note = effort_map.get(c.get("effort", "normal"), "")
    parts = [f"[SESSION CONTRACT — {c.get('session_title', 'this session')}]"]
    parts.append(f"Product goal : {c.get('product', 'unspecified')}")
    parts.append(f"Process style: {c.get('process', 'unspecified')}")
    parts.append(f"Performance  : {c.get('performance', 'unspecified')}")
    if effort_note:
        parts.append(f"Effort level : {c.get('effort')} — {effort_note}")
    temporal = _temporal_context()
    if temporal:
        parts.append(temporal)
    focus = _focus_lock_context()
    if focus:
        parts.append(focus)
    parts.append("Stay aligned to these goals. If your response drifts from them, self-correct.")
    return "\n".join(parts)


def format_drift_warning(c: dict) -> str:
    return (
        f"[SESSION DRIFT DETECTED]\n"
        f"The current session contract is: \"{c.get('session_title', 'the original goal')}\" "
        f"(Product: {c.get('product', '?')}).\n\n"
        f"The user's latest message appears to be a significantly different topic.\n\n"
        f"Open your response by briefly acknowledging this shift. Offer two options:\n"
        f"1. Continue — address the new request in this session (note it may lose coherence)\n"
        f"2. Fresh start — recommend the user open a new session for the new topic\n\n"
        f"Keep this notice to 2-3 sentences. Then proceed with whichever makes more sense."
    )


def get_mental_model_context(prompt: str, cwd: str) -> str:
    try:
        result = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "project_mental_model.py"), "--query", prompt[:500], cwd],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode == 0 and result.stdout.strip():
            data = json.loads(result.stdout.strip())
            return data.get("additionalSystemPrompt", "")
    except Exception:
        pass
    return ""


def get_knowledge_context(prompt: str) -> str:
    try:
        sys.path.insert(0, str(SCRIPTS_DIR))
        from knowledge import query
        results = query(prompt, top_n=4)
        if not results:
            return ""
        lines = ["## Relevant Knowledge"]
        for r in results:
            if r.get("type") == "insight":
                # A durable lesson distilled from past work — carries more weight
                # than a looked-up fact, so mark it as such.
                lines.append(f"- 💡 Lesson from past work: {r['fact']}")
            else:
                src = f" ({r['source']})" if r.get("source") else ""
                lines.append(f"- {r['fact']}{src}")
        return "\n".join(lines)
    except Exception:
        return ""


def get_session_memory_context(prompt: str) -> str:
    """Surface top relevant past sessions as context. Native vector search over
    the pre-computed sessions.db embeddings — a single query embed, no per-file
    re-embedding (the old path re-embedded every replay on every prompt)."""
    try:
        sys.path.insert(0, str(SCRIPTS_DIR))
        from embed import embed
        from db import vector_search, PERSONAL_DB

        if not PERSONAL_DB.exists():
            return ""

        hits = vector_search(PERSONAL_DB, "sessions", embed(prompt[:500]),
                             k=3, cols=("date", "title"))
        lines = [f"- [{r['date']}] {r['title']}" for dist, r in hits if dist < 0.35]
        if not lines:
            return ""
        return "## Related Past Sessions\n" + "\n".join(lines)
    except Exception:
        return ""


def _code_index_hint(cwd: str) -> str:
    """Return a tool-preference hint when a code index exists for the cwd project."""
    try:
        import subprocess
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd, capture_output=True, text=True, timeout=3,
        )
        if result.returncode != 0:
            return ""
        root = Path(result.stdout.strip())
        if (root / ".claude" / "code-index.db").exists():
            return (
                "## Code Search Available\n"
                "A semantic + keyword code index exists for this repo. "
                "Use `mcp__code-search__search_code` as the **primary** way to find code — "
                "it returns ranked file:line results and understands meaning, not just text. "
                "Do NOT follow a code-search call with a broad grep for the same identifiers; "
                "the search results are authoritative. "
                "Grep is only appropriate for precise line-level lookups within a specific file "
                "already identified by the search."
            )
    except Exception:
        pass
    return ""


def emit_context(contract: dict, prompt: str, cwd: str, include_sm: bool = True):
    """Assemble contract + mental-model + knowledge + session-memory context and
    inject it. Shared by first-message and skipped-contract-upgrade paths."""
    context = format_contract_context(contract)
    for extra in (get_mental_model_context(prompt, cwd),
                  get_knowledge_context(prompt),
                  get_session_memory_context(prompt) if include_sm else "",
                  _code_index_hint(cwd)):
        if extra:
            context = f"{context}\n\n{extra}"
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit", "additionalContext": context}}))


def main():
    # Skip when running inside a kit-spawned headless child — avoids redundant
    # contract/embed work and prevents claude -p hook recursion.
    if is_kit_child():
        sys.exit(0)

    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    session_id = hook_input.get("session_id", "")
    prompt = hook_input.get("prompt", "").strip()

    if not session_id or len(prompt) < MIN_CHARS:
        sys.exit(0)

    existing = load_contract(session_id)

    # ── First message: extract and save contract ─────────────────────────────
    if existing is None:
        if is_conversational(prompt.lower()):
            # Mark with a sentinel so we don't retry on every turn
            save_contract(session_id, {
                "product": "unspecified", "process": "unspecified",
                "performance": "unspecified", "effort": "normal",
                "domain_keywords": [], "session_title": "general conversation",
                "_skipped": True,
            })
            hint = _code_index_hint(hook_input.get("cwd", str(Path.home())))
            if hint:
                print(json.dumps({"hookSpecificOutput": {
                    "hookEventName": "UserPromptSubmit", "additionalContext": hint}}))
            sys.exit(0)

        contract = extract_contract(prompt)
        if not contract:
            sys.exit(0)

        contract = build_contract(contract)
        save_contract(session_id, contract)

        # Signal the menu bar app to auto-start a Pomodoro timer
        effort  = contract.get("effort", "normal")
        minutes = EFFORT_MINUTES.get(effort, 50)
        POMODORO_SIGNAL.write_text(json.dumps({
            "session_id": session_id,
            "minutes": minutes,
            "title": contract.get("session_title", "Session"),
            "ts": time.time(),
        }))

        emit_context(contract, prompt, hook_input.get("cwd", str(Path.home())))
        return

    # ── Subsequent messages ──────────────────────────────────────────────────
    prompt_low  = prompt.lower()

    # A session that opened conversationally ("general conversation") but later
    # turns into real work: upgrade the skipped contract rather than staying
    # "unspecified" forever. This was the main source of empty contracts.
    if existing.get("_skipped"):
        if is_task_intent(prompt_low) and not is_conversational(prompt_low):
            contract = extract_contract(prompt)
            if contract and contract.get("product", "unspecified") != "unspecified":
                contract = build_contract(contract)
                save_contract(session_id, contract)
                emit_context(contract, prompt, hook_input.get("cwd", str(Path.home())))
                return
        hint = _code_index_hint(hook_input.get("cwd", str(Path.home())))
        if hint:
            print(json.dumps({"hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit", "additionalContext": hint}}))
        sys.exit(0)

    keywords    = existing.get("domain_keywords", [])
    is_new_task = is_task_intent(prompt_low)
    drift       = drift_score(prompt_low, keywords)

    cwd = hook_input.get("cwd", str(Path.home()))
    mm = get_mental_model_context(prompt, cwd)
    kb = get_knowledge_context(prompt)
    # Only inject session memory on first new-task request to keep prompt lean
    sm = get_session_memory_context(prompt) if is_new_task else ""

    if is_new_task and drift >= 0.85 and len(keywords) >= 3:
        # High drift + task intent = the work has genuinely shifted. Append the
        # new goal to the checklist (retiring the current one to 'done') rather
        # than discarding the session's history.
        extracted = extract_contract(prompt)
        if extracted and extracted.get("product", "unspecified") != "unspecified":
            updated = append_goal(existing, extracted)
            save_contract(session_id, updated)
            emit_context(updated, prompt, cwd)
            return
        # Extraction returned unspecified — fall back to drift warning
        warning = format_drift_warning(existing)
        contract_ctx = format_contract_context(existing)
        full = f"{contract_ctx}\n\n{warning}"
    else:
        full = format_contract_context(existing)

    if mm:
        full = f"{full}\n\n{mm}"
    if kb:
        full = f"{full}\n\n{kb}"
    if sm:
        full = f"{full}\n\n{sm}"
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "UserPromptSubmit", "additionalContext": full}}))


if __name__ == "__main__":
    main()
