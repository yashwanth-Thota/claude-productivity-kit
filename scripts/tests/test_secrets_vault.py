#!/usr/bin/env python3
"""Hermetic test for secrets_vault — encrypted round-trip, list-hides-values,
env injection + output scrubbing, encryption-at-rest, wrong-key rejection.
Uses a temp key + temp DB. Requires pyturso.

Run: python3 scripts/tests/test_secrets_vault.py
"""
import os
import sys
import tempfile
from pathlib import Path

KEY = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
VDB = str(Path(tempfile.mkdtemp()) / "secrets.db")
os.environ["CLAUDE_VAULT_KEY"] = KEY
os.environ["CLAUDE_VAULT_DB"] = VDB

try:
    import turso  # noqa: F401  — vault requires the Turso engine (encryption, no fallback)
except Exception:
    print("  - skipped: pyturso not installed (vault is Turso-only)")
    sys.exit(0)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import secrets_vault as v  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


v.set_secret("API_TOKEN", "tok-abc-123", provider="acme", description="test key")
check("set + get round-trips the value", v.get_secret("API_TOKEN") == "tok-abc-123")

lst = v.list_secrets()
check("list returns metadata", lst and lst[0]["name"] == "API_TOKEN" and lst[0]["provider"] == "acme")
check("list never exposes 'value'", all("value" not in s for s in lst))

rc, out = v.exec_with(["API_TOKEN"], ["sh", "-c", "echo using-$API_TOKEN"])
check("exec injects secret as env var (rc 0)", rc == 0)
check("exec scrubs value from output", "tok-abc-123" not in out and "***" in out)

raw = open(VDB, "rb").read()
check("encrypted at rest (value absent from raw file)", b"tok-abc-123" not in raw)

os.environ["CLAUDE_VAULT_KEY"] = "f" * 64
try:
    v.get_secret("API_TOKEN")
    check("wrong key rejected", False)
except Exception:
    check("wrong key rejected", True)
os.environ["CLAUDE_VAULT_KEY"] = KEY

v.delete_secret("API_TOKEN")
check("delete removes the secret", v.get_secret("API_TOKEN") is None)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
