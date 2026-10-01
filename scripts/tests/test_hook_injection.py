#!/usr/bin/env python3
"""Guard: UserPromptSubmit hooks must inject via hookSpecificOutput.additionalContext,
NOT a bare {"additionalSystemPrompt": ...} — which Claude Code (verified on 2.1.185
via a live probe: `additionalContext` reached the model, `additionalSystemPrompt`
was silently dropped) ignores. This regression test keeps the injected context
(contract / mental-model / knowledge / session-memory / start-work advice) actually
reaching the model.

Run: python3 scripts/tests/test_hook_injection.py
"""
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent.parent
passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


# UserPromptSubmit hooks that inject context
for name in ("session-contract.py", "start-work-advisor.py"):
    src = (SCRIPTS / name).read_text()
    compact = src.replace(" ", "").replace("\n", "")
    # must NOT emit the dropped field as a hook payload
    check(f"{name}: no dropped additionalSystemPrompt hook output",
          'json.dumps({"additionalSystemPrompt"' not in compact
          and '{"additionalSystemPrompt":advice' not in compact)
    # must use the working injection shape
    check(f"{name}: injects via hookSpecificOutput.additionalContext",
          "hookSpecificOutput" in src and "additionalContext" in src)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
