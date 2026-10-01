"""Resolve the Claude config-dir base.

Honors CLAUDE_CONFIG_DIR so an isolated profile (e.g. ~/.claude-personal launched
via `ccp`) reads and writes its own stores instead of the default ~/.claude. Falls
back to ~/.claude when the env var is unset, preserving legacy behavior exactly.
"""
import os
from pathlib import Path


def get_claude_home() -> Path:
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(override).expanduser() if override else Path.home() / ".claude"


CLAUDE_HOME = get_claude_home()
