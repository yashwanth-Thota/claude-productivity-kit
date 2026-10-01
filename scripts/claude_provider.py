#!/usr/bin/env python3
"""Provider + model resolution for the `claude` subprocess spawned by voice-menubar.

`settings.json` is the single source of truth. If it opts into Bedrock (or Vertex)
we route there; otherwise we use plain Anthropic login auth and actively strip any
inherited Bedrock/Vertex env — a stale launchd plist or shell export can never
silently force the spawned `claude` onto a provider the account is no longer
authenticated for (the failure mode that made voice agent replies never return).
"""
from claude_home import CLAUDE_HOME
import json
import os
from pathlib import Path

DEFAULT_SETTINGS = CLAUDE_HOME / "settings.json"

# Bedrock routing + credentials. In this kit ANTHROPIC_MODEL / ANTHROPIC_SMALL_FAST_MODEL
# hold Bedrock model IDs, so they are stripped alongside the AWS vars when not on Bedrock.
BEDROCK_ENV_KEYS = (
    "CLAUDE_CODE_USE_BEDROCK",
    "AWS_PROFILE", "AWS_REGION", "AWS_DEFAULT_REGION",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
    "AWS_BEARER_TOKEN_BEDROCK",
    "ANTHROPIC_MODEL", "ANTHROPIC_SMALL_FAST_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL",
    "ENABLE_PROMPT_CACHING_1H_BEDROCK",
)
VERTEX_ENV_KEYS = (
    "CLAUDE_CODE_USE_VERTEX",
    "ANTHROPIC_VERTEX_PROJECT_ID", "CLOUD_ML_REGION",
)


def _load_settings(path) -> dict:
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return {}


def _truthy(v) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes")


def resolve_provider(settings_path=DEFAULT_SETTINGS) -> str:
    """Return 'bedrock', 'vertex', or 'anthropic' based on settings.json env."""
    env = _load_settings(settings_path).get("env", {})
    if _truthy(env.get("CLAUDE_CODE_USE_BEDROCK")):
        return "bedrock"
    if _truthy(env.get("CLAUDE_CODE_USE_VERTEX")):
        return "vertex"
    return "anthropic"


def claude_model(settings_path=DEFAULT_SETTINGS):
    """Model to pass via --model, from settings.json 'model'. None → claude default."""
    return _load_settings(settings_path).get("model") or None


def build_claude_env(settings_path=DEFAULT_SETTINGS, base_env=None) -> dict:
    """Build the env for the claude subprocess.

    settings.json 'env' is overlaid on the inherited environment, then provider
    routing is enforced: whichever provider settings.json selects wins, and the
    routing/credential vars belonging to the *other* providers are removed so a
    stale plist or shell export can't force the wrong one.
    """
    env = dict(os.environ if base_env is None else base_env)
    for k, v in _load_settings(settings_path).get("env", {}).items():
        env[k] = str(v)

    provider = resolve_provider(settings_path)
    if provider != "bedrock":
        for k in BEDROCK_ENV_KEYS:
            env.pop(k, None)
    if provider != "vertex":
        for k in VERTEX_ENV_KEYS:
            env.pop(k, None)
    return env
