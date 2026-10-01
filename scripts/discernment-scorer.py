#!/usr/bin/env python3
"""
Stop hook — scores the last Claude response using three discernment dimensions:
  Product:     accuracy, relevance, coherence, completeness of the output
  Process:     quality of reasoning, tool usage, step sequencing, attention gaps
  Performance: communication style, conciseness, appropriate tone, transparency

If the composite score is below RETRY_THRESHOLD, outputs a decision:block asking
Claude to retry with specific improvement guidance. Otherwise exits silently.

Scores via `claude -p` (Haiku) — provider-agnostic, no AWS/API key. Reads last
assistant turn from the current session transcript.
"""
from claude_home import CLAUDE_HOME
import json, sys, time, pathlib, subprocess
from typing import Optional

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from claude_cli import ask_json, is_kit_child
import retry_insight

# Stop can fire before the turn's final text is flushed to the transcript; re-read
# a few times so we don't skip a scoreable turn (see get_last_assistant_response).
FLUSH_RETRIES = 5
FLUSH_DELAY_S = 0.5

# --- Config ---
RETRY_THRESHOLD       = 6.5   # out of 10 — below this triggers a retry nudge
MISCALIBRATION_FLOOR  = 4.0   # below this, scorer is likely wrong — skip retry
SESSION_BAIL_N        = 3     # sub-threshold scores in a session → compute session offset
SESSION_DIR           = CLAUDE_HOME / "projects"
CONTRACTS_DIR         = CLAUDE_HOME / "session-contracts"

SCORE_PROMPT = """\
You are an AI quality evaluator. Score the LAST assistant response across three dimensions.
Be critical but fair. Return ONLY valid JSON — no prose, no markdown.

{tool_context}\
{contract_context}\
{knowledge_context}\
=== RECENT CONVERSATION CONTEXT (last {n_turns} turns) ===
{conversation_context}
=== END CONTEXT ===

=== LAST ASSISTANT RESPONSE (the one to score) ===
{response}
=== END ===

IMPORTANT: The response must be evaluated in light of the conversation context above.
Do NOT penalise the response for omitting information already established earlier in the
conversation — brevity that relies on prior context is a feature, not a flaw.
Where a session contract is provided, score each dimension against the stated goals —
e.g. if the contract says "concise" and the response is verbose, penalise Performance;
if the product goal is misaddressed, penalise Product.
Where known lessons/preferences or project history are provided above, penalise Process
if the response contradicts or ignores one that was clearly applicable — but only when
it was actually relevant to this turn; do not penalise for lessons that don't apply here.

Score each dimension 1–10 and give a one-line reason:

{{
  "product": {{
    "score": <int 1-10>,
    "reason": "<accuracy, relevance, completeness — note if it missed the contract product goal>"
  }},
  "process": {{
    "score": <int 1-10>,
    "reason": "<quality of reasoning, tool use, step sequencing — note contract process alignment>"
  }},
  "performance": {{
    "score": <int 1-10>,
    "reason": "<tone, conciseness, transparency — note contract performance/effort alignment>"
  }},
  "composite": <float, weighted average: product 40% + process 35% + performance 25%>,
  "retry_guidance": "<if composite < {threshold}, one specific instruction to improve the response; else empty string>"
}}"""


def load_session_contract(session_id: str) -> Optional[dict]:
    p = CONTRACTS_DIR / f"{session_id}.json"
    if not p.exists():
        return None
    try:
        c = json.loads(p.read_text())
        if c.get("_skipped"):
            return None
        return c
    except Exception:
        return None


def format_contract_context(c: dict) -> str:
    """Render the contract's ACTIVE goal for the judge. session-contract.py
    mirrors the active goal (the last one in goals[]) to these top-level fields,
    so this always scores against the current goal, never a retired one."""
    lines = [
        "=== SESSION CONTRACT (score against these goals) ===",
        f"Title      : {c.get('session_title', '?')}",
        f"Product    : {c.get('product', 'unspecified')}",
        f"Process    : {c.get('process', 'unspecified')}",
        f"Performance: {c.get('performance', 'unspecified')}",
        f"Effort     : {c.get('effort', 'normal')}",
        "=== END CONTRACT ===\n",
    ]
    return "\n".join(lines)


def get_knowledge_context(prompt: str) -> str:
    """User-level knowledge — facts + durable cross-project lessons from
    ~/.claude/knowledge.db. Mirrors session-contract.py's get_knowledge_context
    so the judge sees the same store Claude itself gets nudged with."""
    if not prompt:
        return ""
    try:
        from knowledge import query
        results = query(prompt, top_n=3)
        if not results:
            return ""
        lines = ["## Relevant Knowledge"]
        for r in results:
            if r.get("type") == "insight":
                lines.append(f"- 💡 Lesson from past work: {r['fact']}")
            else:
                src = f" ({r['source']})" if r.get("source") else ""
                lines.append(f"- {r['fact']}{src}")
        return "\n".join(lines)
    except Exception:
        return ""


def get_mental_model_context(prompt: str, cwd: str) -> str:
    """Project-level knowledge — this repo's mental-model.db, via the same
    project_mental_model.py CLI session-contract.py shells out to."""
    if not prompt:
        return ""
    try:
        result = subprocess.run(
            [sys.executable, str(pathlib.Path(__file__).resolve().parent / "project_mental_model.py"),
             "--query", prompt[:500], cwd],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode == 0 and result.stdout.strip():
            data = json.loads(result.stdout.strip())
            return data.get("additionalSystemPrompt", "")
    except Exception:
        pass
    return ""


def build_knowledge_context(prompt: str, cwd: str) -> str:
    """Combine user-level + project-level knowledge into one prompt block."""
    parts = [p for p in (get_mental_model_context(prompt, cwd), get_knowledge_context(prompt)) if p]
    if not parts:
        return ""
    return (
        "=== KNOWN PREFERENCES / PROJECT HISTORY (score Process against these if applicable) ===\n"
        + "\n\n".join(parts)
        + "\n=== END KNOWN PREFERENCES ===\n\n"
    )


def latest_user_text(entries: list) -> str:
    """The most recent plain-text user message (skipping system injections)."""
    for entry in reversed(entries):
        if entry.get("type") != "user":
            continue
        msg = entry.get("message", {})
        if isinstance(msg, dict):
            text = " ".join(
                b["text"] for b in msg.get("content", [])
                if isinstance(b, dict) and b.get("type") == "text"
            ).strip()
        else:
            text = str(msg).strip()
        if text and not text.startswith("<"):
            return text
    return ""


def contract_superseded(c: dict, entries: list) -> bool:
    """Mirror session-contract.py's drift signal at scoring time: if most of the
    contract's domain keywords are absent from the latest user message, the task
    has moved on and the contract file may lag one turn behind."""
    keywords = c.get("domain_keywords", [])
    prompt = latest_user_text(entries).lower()
    if not prompt or len(keywords) < 3:
        return False
    absent = sum(1 for k in keywords if k.lower() not in prompt)
    return absent / len(keywords) >= 0.85


def resolve_contract_context(contract: Optional[dict], entries: list) -> str:
    """Decide what contract context (if any) the judge sees.

    The active goal is mirrored to the contract's top level, so a live contract
    judges the response against the current goal. But session-contract.py only
    re-points the active goal on task-intent drift; a purely conversational shift
    leaves the contract a turn behind. When that happens the keyword-absence
    signal fires, and we drop the contract ENTIRELY rather than anchor the score
    to a goal the user has moved past."""
    if not contract or contract_superseded(contract, entries):
        return ""
    return format_contract_context(contract)


def _parse_jsonl(path: pathlib.Path) -> list:
    entries = []
    try:
        for line in path.read_text().strip().splitlines():
            try:
                entries.append(json.loads(line))
            except Exception:
                continue
    except Exception:
        return []
    return entries


def get_session_entries(session_id: str) -> list:
    """Return all transcript entries for the given session (found by id)."""
    for project_dir in SESSION_DIR.iterdir():
        transcript = project_dir / f"{session_id}.jsonl"
        if transcript.exists():
            return _parse_jsonl(transcript)
    return []


def read_entries(session_id: str, transcript_path: str = "") -> list:
    """Prefer the transcript_path the hook handed us; fall back to id lookup."""
    if transcript_path:
        e = _parse_jsonl(pathlib.Path(transcript_path))
        if e:
            return e
    return get_session_entries(session_id)


CONTEXT_TURNS = 6  # number of recent user+assistant turns to include as context


def get_conversation_context(entries: list, skip_last_assistant: bool = True) -> str:
    """
    Extract the last CONTEXT_TURNS user/assistant text exchanges as a readable
    thread, excluding the final assistant turn (which is the one being scored).
    """
    turns = []
    skipped_last = False
    for entry in reversed(entries):
        role = entry.get("type")
        if role == "assistant":
            if not skipped_last and skip_last_assistant:
                skipped_last = True
                continue
            content = entry.get("message", {}).get("content", [])
            text = " ".join(
                b["text"] for b in content
                if isinstance(b, dict) and b.get("type") == "text"
            ).strip()
            if text:
                turns.append(f"Assistant: {text[:400]}")
        elif role == "user":
            msg = entry.get("message", {})
            if isinstance(msg, dict):
                text = " ".join(
                    b["text"] for b in msg.get("content", [])
                    if isinstance(b, dict) and b.get("type") == "text"
                ).strip()
            else:
                text = str(msg).strip()
            if text and not text.startswith("<"):  # skip system injections
                turns.append(f"User: {text[:300]}")
        if len(turns) >= CONTEXT_TURNS * 2:
            break
    turns.reverse()
    return "\n".join(turns) if turns else "(no prior context)"


def resolve_response(session_id: str, transcript_path: str = ""):
    """Read the transcript and pull the final answer, retrying briefly while the
    tail is still a tool_use (final text not flushed yet — the Stop-hook race).
    A short-but-present answer is NOT retried (it's complete). Returns
    (entries, response_text|None)."""
    entries = read_entries(session_id, transcript_path)
    response_text = get_last_assistant_response(entries)
    tries = 0
    while response_text is None and tries < FLUSH_RETRIES:
        time.sleep(FLUSH_DELAY_S)
        entries = read_entries(session_id, transcript_path)
        response_text = get_last_assistant_response(entries)
        tries += 1
    return entries, response_text


def get_last_assistant_response(entries: list) -> Optional[str]:
    """Return the FINAL assistant turn's text — but only when the most recent
    assistant entry actually contains text.

    If the latest assistant entry is a tool_use (the turn is still resolving, or
    the final text response hasn't been written to the transcript yet at
    hook-fire time), return None so we DON'T fall back to — and score — an earlier
    preamble that merely precedes tool calls. Scoring that preamble was making the
    judge penalise completed, tool-backed turns as "announces intent but does
    nothing".
    """
    for entry in reversed(entries):
        if entry.get("type") != "assistant":
            continue
        content = entry.get("message", {}).get("content", [])
        text_parts = [
            block["text"]
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        # First assistant entry from the end = the most recent one. Decide on it
        # alone; never skip past it to an earlier (preamble) text entry.
        return "\n".join(text_parts) if text_parts else None
    return None


def get_last_assistant_model(entries: list) -> Optional[str]:
    """Read the model of the most recent assistant text turn (the scored one)."""
    for entry in reversed(entries):
        if entry.get("type") != "assistant":
            continue
        message = entry.get("message", {})
        content = message.get("content", [])
        has_text = any(
            isinstance(block, dict) and block.get("type") == "text"
            for block in content
        )
        if has_text:
            return message.get("model")
    return None


def get_tool_outputs(entries: list) -> list[str]:
    """Collect recent tool EVIDENCE: command/file results returned to the agent,
    plus Write/Edit file paths.

    Tool results are nested inside user-type entries as tool_result content
    blocks (there are no top-level type=='tool_result' entries), and the block
    content may be a plain string or a list of text blocks.
    """
    outputs = []
    for entry in entries:
        etype = entry.get("type")
        if etype == "user":
            msg = entry.get("message", {})
            content = msg.get("content", []) if isinstance(msg, dict) else []
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        c = block.get("content", "")
                        if isinstance(c, list):
                            c = " ".join(
                                b.get("text", "") for b in c
                                if isinstance(b, dict) and b.get("type") == "text"
                            )
                        if isinstance(c, str) and len(c.strip()) > 10:
                            outputs.append(c.strip()[:500])
        elif etype == "assistant":
            for block in entry.get("message", {}).get("content", []):
                if isinstance(block, dict) and block.get("type") == "tool_use" \
                        and block.get("name") in ("Write", "Edit", "MultiEdit"):
                    path = block.get("input", {}).get("file_path", "")
                    if path:
                        outputs.append(f"[wrote {path}]")
    return outputs[-12:]


def has_verified_tool_output(response_text: str, tool_outputs: list[str]) -> bool:
    """
    Return True if the response references content that appeared verbatim
    in tool call results — i.e. the response is reporting real output, not
    generating claims from scratch.
    """
    if not tool_outputs:
        return False
    response_lower = response_text.lower()
    for output in tool_outputs:
        # Check if a meaningful chunk of the tool output appears in the response
        lines = [l.strip() for l in output.splitlines() if len(l.strip()) > 15]
        for line in lines[:5]:
            if line.lower() in response_lower:
                return True
    return False


def build_tool_context(tool_outputs: list[str]) -> str:
    """Always surface this turn's tool activity to the judge. Previously this was
    gated behind a verbatim-match check, so a response that SUMMARISED real
    command output (rather than pasting it) left the judge blind to the evidence
    and it penalised genuine work as unsubstantiated claims. The outputs below are
    produced by the system, so the judge should treat them as ground truth and
    credit claims that they support — even when paraphrased."""
    if not tool_outputs:
        return ""
    snippets = "\n".join(f"  {o[:200]}" for o in tool_outputs[-6:])
    return (
        "=== TOOL ACTIVITY THIS TURN (real command output / files written by the "
        "system — ground truth) ===\n"
        f"{snippets}\n"
        "The response may summarise or paraphrase the above; credit claims backed "
        "by this evidence rather than treating them as unverified.\n"
        "=== END TOOL ACTIVITY ===\n\n"
    )


def score_response(text: str, tool_context: str, conv_context: str, contract_context: str,
                    knowledge_context: str = "") -> dict:
    prompt = SCORE_PROMPT.format(
        response=text[:4000],
        threshold=RETRY_THRESHOLD,
        tool_context=tool_context,
        contract_context=contract_context,
        knowledge_context=knowledge_context,
        conversation_context=conv_context[:2000],
        n_turns=CONTEXT_TURNS,
    )
    return ask_json(prompt, timeout=30)


def get_session_scores(session_id: str, log_path: pathlib.Path) -> list:
    """Return all composite scores logged for this session so far."""
    if not log_path.exists():
        return []
    scores = []
    for line in log_path.read_text().splitlines():
        try:
            entry = json.loads(line)
            if entry.get("session_id") == session_id:
                scores.append(float(entry["composite"]))
        except Exception:
            continue
    return scores


def compute_session_offset(session_scores: list) -> float:
    """
    Average of all session scores so far. Used as the effective threshold
    once SESSION_BAIL_N low scores have accumulated — the scorer is calibrated
    to this session's typical score level rather than the global threshold.
    """
    return sum(session_scores) / len(session_scores)


def main():
    # Don't score kit-spawned headless children (would recurse via claude -p).
    if is_kit_child():
        sys.exit(0)

    try:
        hook_input = json.load(sys.stdin)
    except Exception:
        sys.exit(0)

    session_id = hook_input.get("session_id", "")
    if not session_id:
        sys.exit(0)

    transcript_path = hook_input.get("transcript_path", "")
    entries, response_text = resolve_response(session_id, transcript_path)
    if not response_text or len(response_text) < 80:
        sys.exit(0)

    model = get_last_assistant_model(entries)

    tool_outputs  = get_tool_outputs(entries)
    has_verified  = has_verified_tool_output(response_text, tool_outputs)  # logged only
    tool_context  = build_tool_context(tool_outputs)   # always shown to the judge now
    conv_context  = get_conversation_context(entries)
    contract      = load_session_contract(session_id)
    contract_ctx  = resolve_contract_context(contract, entries)

    cwd           = hook_input.get("cwd", str(pathlib.Path.home()))
    query_text    = latest_user_text(entries) or response_text[:200]
    knowledge_ctx = build_knowledge_context(query_text, cwd)

    try:
        scores = score_response(response_text, tool_context, conv_context, contract_ctx, knowledge_ctx)
    except Exception:
        sys.exit(0)

    composite = float(scores.get("composite", 10))

    log_path = CLAUDE_HOME / "discernment-log.jsonl"

    # Check how many sub-threshold scores this session has already accumulated
    prior_scores     = get_session_scores(session_id, log_path)
    prior_low_count  = sum(1 for s in prior_scores if s < RETRY_THRESHOLD)
    session_bailed   = prior_low_count >= SESSION_BAIL_N

    # Compute session offset: average of all prior scores for this session
    # Once bailed, use this as the effective threshold instead of the global one
    session_offset   = compute_session_offset(prior_scores) if prior_scores else None
    effective_threshold = session_offset if session_bailed and session_offset else RETRY_THRESHOLD

    with open(log_path, "a") as f:
        f.write(json.dumps({
            "session_id": session_id,
            "model": model,
            "composite": composite,
            "product": scores.get("product"),
            "process": scores.get("process"),
            "performance": scores.get("performance"),
            "had_verified_tool_output": has_verified,
            "had_contract": contract is not None,
            "session_bailed": session_bailed,
            "session_offset": round(session_offset, 2) if session_offset else None,
            "skipped_retry_floor": composite < MISCALIBRATION_FLOOR,
        }) + "\n")

    # Miscalibration floor — score this low almost certainly means the scorer
    # is wrong (e.g. flagging real CLI output as hallucination), not the response
    if composite < MISCALIBRATION_FLOOR:
        sys.exit(0)

    # Local (non-Claude) models can't act on retry feedback — they just
    # regenerate slowly and score low again. Log the score for comparison,
    # but never block/retry them; the retry loop is Claude self-correction.
    if model and not model.startswith("claude-"):
        sys.exit(0)

    # Retry-recovery learning: remember a block, and on a passing turn capture
    # the mistake→fix as a durable lesson if this turn recovered a prior block.
    # Fails safe — never affects scoring or the block decision below.
    try:
        if composite < effective_threshold:
            retry_insight.mark_blocked(session_id, composite, scores, response_text)
        else:
            retry_insight.spawn_capture(session_id, response_text)
    except Exception:
        pass

    if composite < effective_threshold:
        guidance   = scores.get("retry_guidance", "")
        product_r  = scores["product"]["reason"]
        process_r  = scores["process"]["reason"]
        perf_r     = scores["performance"]["reason"]

        threshold_note = (
            f"session offset {effective_threshold:.1f}" if session_bailed
            else f"threshold {RETRY_THRESHOLD}"
        )
        message = (
            f"[Discernment Score: {composite:.1f}/10 — below {threshold_note}]\n\n"
            f"Product ({scores['product']['score']}/10): {product_r}\n"
            f"Process ({scores['process']['score']}/10): {process_r}\n"
            f"Performance ({scores['performance']['score']}/10): {perf_r}\n\n"
            f"Improvement needed: {guidance}\n\n"
            f"Please revise your response addressing the above."
        )
        print(json.dumps({"decision": "block", "reason": message}))


if __name__ == "__main__":
    main()
