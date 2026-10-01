#!/bin/bash
# Hermetic tests for voice-menubar.sh — cover arg parsing and the
# "LaunchAgent not installed" guard without touching the real running agent.
#
# We point HOME at a temp dir so the plist path resolves to a nonexistent file;
# `start`/`restart` then hit the require_plist guard and exit 1 BEFORE any
# launchctl mutation runs. Only read-only paths are exercised otherwise.
#
# Run: bash scripts/tests/test_voice_menubar_ctl.sh
set -uo pipefail

SCRIPT="$(cd "$(dirname "$0")/.." && pwd)/voice-menubar.sh"
pass=0
fail=0

check() {
    local name="$1" cond="$2"
    if [ "$cond" = "1" ]; then pass=$((pass+1)); echo "  ok   $name"
    else fail=$((fail+1)); echo "  FAIL $name"; fi
}

# 1. Syntax
if bash -n "$SCRIPT"; then check "syntax valid" 1; else check "syntax valid" 0; fi

# 2. Unknown subcommand -> exit 2 + usage on stderr
out=$(bash "$SCRIPT" bogus 2>&1); rc=$?
check "unknown arg exits 2" "$([ $rc -eq 2 ] && echo 1 || echo 0)"
check "unknown arg prints usage" "$(echo "$out" | grep -q 'Usage:' && echo 1 || echo 0)"

# 3. start with no installed plist -> exit 1 + install hint (hermetic via HOME)
TMP="$(mktemp -d)"
out=$(HOME="$TMP" bash "$SCRIPT" start 2>&1); rc=$?
check "start w/o plist exits 1" "$([ $rc -eq 1 ] && echo 1 || echo 0)"
check "start w/o plist warns not installed" "$(echo "$out" | grep -q 'not installed' && echo 1 || echo 0)"

# 4. restart with no installed plist -> also guarded (exit 1)
out=$(HOME="$TMP" bash "$SCRIPT" restart 2>&1); rc=$?
check "restart w/o plist exits 1" "$([ $rc -eq 1 ] && echo 1 || echo 0)"

# 5. help -> exit 0
HOME="$TMP" bash "$SCRIPT" --help >/dev/null 2>&1
check "--help exits 0" "$([ $? -eq 0 ] && echo 1 || echo 0)"

# 6. logs with no log file present -> exit 0, friendly message (hermetic-ish;
#    the real /tmp log may exist, so only assert it runs cleanly)
HOME="$TMP" bash "$SCRIPT" logs 5 >/dev/null 2>&1
check "logs runs cleanly" "$([ $? -eq 0 ] && echo 1 || echo 0)"

rm -rf "$TMP"
echo ""
echo "$pass passed, $fail failed"
[ $fail -eq 0 ]
