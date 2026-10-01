#!/usr/bin/env python3
"""Provider-agnostic one-shot LLM calls via the Claude Code CLI (`claude -p`).

Kit background tasks (session summaries, contract extraction, discernment
scoring) used to call AWS Bedrock directly via boto3, which broke the moment the
provider changed or an SSO session lapsed. Routing them through `claude -p`
instead means they use whatever auth/provider Claude Code itself is configured
with — plain Anthropic login, Bedrock, or Vertex — so switching providers never
takes the kit's background intelligence down with it.

Recursion guard: `claude -p` starts a real Claude session that fires the kit's
own hooks (UserPromptSubmit, Stop). Those hooks would call `claude -p` again,
ad infinitum. Every call here sets CLAUDE_KIT_CHILD=1 on the child; the
model-calling hooks short-circuit via is_kit_child() so the chain stops at
depth 1.
"""
import json
import os
import shutil
import subprocess

CLAUDE_BIN    = shutil.which("claude") or "/opt/homebrew/bin/claude"
DEFAULT_MODEL = os.environ.get("CLAUDE_KIT_MODEL", "haiku")
KIT_CHILD_ENV = "CLAUDE_KIT_CHILD"


def is_kit_child() -> bool:
    """True when running inside a kit-spawned headless `claude -p` child."""
    return os.environ.get(KIT_CHILD_ENV) == "1"


def ask(prompt: str, model: str = None, timeout: int = 60, cwd: str = None,
        allowed_tools: list = None) -> str:
    """Run `claude -p` headless and return the model's text answer. Raises on failure.

    --no-session-persistence keeps these internal tooling calls ephemeral: they
    write no transcript under ~/.claude/projects, so they can never be mistaken
    for (or indexed/backfilled/scored as) real user conversations.

    --output-format json lets us read the call's token usage / cost from the
    result envelope and record it (best-effort) for the spend monitor — these
    background calls leave no transcript, so there is nothing else to account
    for them against the shared quota.

    cwd runs the call rooted in a specific repo (e.g. an agentic doc-update
    pass). allowed_tools restricts the tool set for that call — e.g. omitting
    Bash so a background job physically cannot run `git commit` itself; the
    caller stays in control of any git mutation.
    """
    env = {**os.environ, KIT_CHILD_ENV: "1"}
    # Pin internal judge/summarizer calls to the real Anthropic backend: when the
    # main session runs against a local model (e.g. `ollama launch claude`), hooks
    # inherit its ANTHROPIC_BASE_URL and the judge would silently hit the local
    # endpoint, where "haiku" doesn't exist.
    #
    # Opt out with CLAUDE_KIT_JUDGE_INHERIT_ENV=1 to keep the session's backend for
    # judges — e.g. an OpenRouter profile with no separate Anthropic login. In that
    # mode CLAUDE_KIT_MODEL is authoritative: a caller's Anthropic-specific model id
    # (e.g. session-replay's SUMMARY_MODEL) would not resolve on the custom backend.
    if os.environ.get("CLAUDE_KIT_JUDGE_INHERIT_ENV", "").lower() in ("1", "true", "yes"):
        requested_model = DEFAULT_MODEL
    else:
        for key in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"):
            env.pop(key, None)
        requested_model = model or DEFAULT_MODEL
    cmd = [CLAUDE_BIN, "-p", prompt, "--model", requested_model,
           "--no-session-persistence", "--output-format", "json"]
    if allowed_tools:
        cmd += ["--allowedTools", ",".join(allowed_tools)]
    result = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd,
    )
    raw = result.stdout.strip()
    if result.returncode != 0 or not raw:
        raise RuntimeError(f"claude -p failed (rc={result.returncode}): {result.stderr[:200]}")
    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        # Older CLI without JSON output-format: stdout is already the answer.
        return raw
    _record_spend(envelope, requested_model)
    text = (envelope.get("result") or "").strip()
    if envelope.get("is_error") or not text:
        raise RuntimeError(f"claude -p returned error envelope: {raw[:200]}")
    return text


def _record_spend(envelope: dict, requested_model: str) -> None:
    """Best-effort: log this call's usage to the spend monitor. Never raises, so
    spend accounting can't break a background hook."""
    try:
        import sys
        from spend_tracker import log_hook_call
        model_usage = envelope.get("modelUsage") or {}
        actual_model = next(iter(model_usage), None) or requested_model
        log_hook_call(
            source=os.path.basename(sys.argv[0]) or "unknown",
            model=actual_model,
            usage=envelope.get("usage") or {},
            cost_usd=envelope.get("total_cost_usd"),
            session_id=envelope.get("session_id"),
        )
    except Exception:
        pass


def strip_fences(raw: str) -> str:
    """Drop a leading ```/```lang fence line and trailing ``` from model output."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = "\n".join(raw.splitlines()[1:]).rsplit("```", 1)[0].strip()
    return raw


def ask_json(prompt: str, model: str = None, timeout: int = 60) -> dict:
    """Like ask(), but strips markdown fences and parses the result as JSON."""
    return json.loads(strip_fences(ask(prompt, model=model, timeout=timeout)))
