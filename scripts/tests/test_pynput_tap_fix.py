#!/usr/bin/env python3
"""Hermetic tests for pynput_tap_fix — event-tap re-enable patch.

Uses a fake ListenerMixin + fake CGEventTapEnable so it runs on any platform
without pynput/Quartz. Run: python3 scripts/tests/test_pynput_tap_fix.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pynput_tap_fix as fix  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


DISABLED = (0xFFFFFFFE, 0xFFFFFFFF)   # kCGEventTapDisabledByTimeout / ByUserInput
KEYDOWN  = 10                          # any ordinary event type
TAP      = object()                    # sentinel "tap handle"


def make_fake_mixin():
    """A stand-in with the two methods the patch wraps, recording original calls."""
    class Fake:
        handled = []                   # (proxy, event_type) the ORIGINAL handler saw
        def _create_event_tap(self):
            return TAP
        def _handler(self, proxy, event_type, event, refcon):
            type(self).handled.append((proxy, event_type))
            return "orig-return"
    return Fake


enable_calls = []


def fake_enable(tap, on):
    enable_calls.append((tap, on))


# ── apply wires the patch ────────────────────────────────────────────────────
Fake = make_fake_mixin()
ok = fix.apply(listener_mixin=Fake, cg_event_tap_enable=fake_enable, disabled_events=DISABLED)
check("apply returns True", ok is True)
check("marks class as patched", getattr(Fake, "_tap_reenable_patched", False) is True)

inst = Fake()

# ── _create_event_tap captures the tap handle on the instance ────────────────
returned = inst._create_event_tap()
check("_create_event_tap returns the tap", returned is TAP)
check("tap captured on instance", getattr(inst, "_reenable_tap", None) is TAP)

# ── disable event → re-enable, and DON'T fall through to original handler ────
enable_calls.clear()
Fake.handled.clear()
r = inst._handler("proxy", 0xFFFFFFFE, "evt", None)
check("timeout-disable re-enables tap", enable_calls == [(TAP, True)])
check("timeout-disable does NOT call original handler", Fake.handled == [])
check("disable handler returns the event", r == "evt")

enable_calls.clear()
inst._handler("proxy", 0xFFFFFFFF, "evt2", None)
check("user-input-disable re-enables tap", enable_calls == [(TAP, True)])

# ── normal event → delegate to original, no re-enable ────────────────────────
enable_calls.clear()
Fake.handled.clear()
r = inst._handler("proxy", KEYDOWN, "evt3", None)
check("normal event delegates to original", Fake.handled == [("proxy", KEYDOWN)])
check("normal event does not re-enable", enable_calls == [])
check("normal event returns original's value", r == "orig-return")

# ── every event increments the counter (2 disable + 1 normal so far) ─────────
check("increments tap event counter", getattr(inst, "_tap_event_count", 0) == 3)

# ── idempotent: re-applying doesn't rewrap ──────────────────────────────────
handler_before = Fake._handler
ok2 = fix.apply(listener_mixin=Fake, cg_event_tap_enable=fake_enable, disabled_events=DISABLED)
check("second apply returns True", ok2 is True)
check("second apply does not rewrap handler", Fake._handler is handler_before)

# ── missing internals → no-op False (simulate by forcing darwin-import path) ──
check("non-darwin auto-resolve returns False",
      (fix.apply() is False) if sys.platform != "darwin" else True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(0 if failed == 0 else 1)
