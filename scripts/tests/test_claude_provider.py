#!/usr/bin/env python3
"""Hermetic tests for claude_provider — provider/model resolution + env hardening.

Run: python3 scripts/tests/test_claude_provider.py
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import claude_provider as cp  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


def write_settings(tmp: Path, cfg: dict) -> Path:
    p = tmp / "settings.json"
    p.write_text(json.dumps(cfg))
    return p


with tempfile.TemporaryDirectory() as d:
    tmp = Path(d)

    # A launchd-style base env that still carries stale Bedrock routing.
    stale = {
        "HOME": "/Users/x", "PATH": "/usr/bin",
        "CLAUDE_CODE_USE_BEDROCK": "1", "AWS_PROFILE": "prod", "AWS_REGION": "us-east-1",
        "ANTHROPIC_MODEL": "anthropic.claude-sonnet", "ANTHROPIC_SMALL_FAST_MODEL": "anthropic.claude-haiku",
    }

    # ── provider resolution ────────────────────────────────────────────────
    s = write_settings(tmp, {"env": {"CLAUDE_CODE_USE_BEDROCK": "1"}})
    check("bedrock detected from settings", cp.resolve_provider(s) == "bedrock")

    s = write_settings(tmp, {"env": {"CLAUDE_CODE_USE_VERTEX": "true"}})
    check("vertex detected from settings", cp.resolve_provider(s) == "vertex")

    s = write_settings(tmp, {"env": {}})
    check("anthropic is the default", cp.resolve_provider(s) == "anthropic")

    check("missing settings file → anthropic", cp.resolve_provider(tmp / "nope.json") == "anthropic")

    # ── model resolution ───────────────────────────────────────────────────
    s = write_settings(tmp, {"model": "opus[1m]"})
    check("model read from settings", cp.claude_model(s) == "opus[1m]")

    s = write_settings(tmp, {})
    check("no model key → None", cp.claude_model(s) is None)

    # ── env hardening: Anthropic mode strips stale Bedrock routing ──────────
    s = write_settings(tmp, {"env": {}})
    env = cp.build_claude_env(s, base_env=stale)
    check("anthropic strips CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_BEDROCK" not in env)
    check("anthropic strips AWS_PROFILE", "AWS_PROFILE" not in env)
    check("anthropic strips AWS_REGION", "AWS_REGION" not in env)
    check("anthropic strips ANTHROPIC_MODEL (bedrock id)", "ANTHROPIC_MODEL" not in env)
    check("anthropic keeps HOME/PATH", env.get("HOME") == "/Users/x" and env.get("PATH") == "/usr/bin")

    # ── env: Bedrock mode keeps its routing ─────────────────────────────────
    s = write_settings(tmp, {"env": {
        "CLAUDE_CODE_USE_BEDROCK": "1", "AWS_PROFILE": "dev", "AWS_REGION": "eu-west-1",
    }})
    env = cp.build_claude_env(s, base_env={"HOME": "/Users/x", "PATH": "/usr/bin"})
    check("bedrock keeps CLAUDE_CODE_USE_BEDROCK", env.get("CLAUDE_CODE_USE_BEDROCK") == "1")
    check("bedrock overlays AWS_PROFILE from settings", env.get("AWS_PROFILE") == "dev")
    check("bedrock strips vertex vars", "CLAUDE_CODE_USE_VERTEX" not in env)

    # ── settings.json env wins over inherited env ───────────────────────────
    s = write_settings(tmp, {"env": {"CLAUDE_CODE_USE_BEDROCK": "1", "AWS_PROFILE": "fromsettings"}})
    env = cp.build_claude_env(s, base_env={"AWS_PROFILE": "fromenv"})
    check("settings env overrides inherited env", env.get("AWS_PROFILE") == "fromsettings")

    # ── resilience: settings has leftover AWS keys but no bedrock flag ───────
    s = write_settings(tmp, {"env": {"AWS_PROFILE": "leftover"}})
    env = cp.build_claude_env(s, base_env=stale)
    check("leftover AWS keys stripped when bedrock flag absent", "AWS_PROFILE" not in env)

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
