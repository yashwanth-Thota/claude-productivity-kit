#!/usr/bin/env python3
"""macOS fix: re-enable pynput's CGEventTap after macOS disables it.

pynput's Quartz listener never handles kCGEventTapDisabledByTimeout /
kCGEventTapDisabledByUserInput. Under sustained load — e.g. while the voice
menubar streams a Claude reply — macOS disables the event tap and pynput never
turns it back on, silently killing every global hotkey until the app restarts.
This patches pynput's ListenerMixin to re-enable the tap when that event fires.

Idempotent, macOS-only, and a no-op if pynput/Quartz internals ever change.
"""
import sys


def apply(listener_mixin=None, cg_event_tap_enable=None, disabled_events=None, log=None) -> bool:
    """Patch pynput's macOS ListenerMixin to re-enable a disabled event tap.

    All dependencies are injectable for testing; in production they are resolved
    from pynput / Quartz. Returns True if the patch is in effect (including when
    it was already applied), False if it could not be applied (non-macOS, missing
    internals). `log`, if given, is called with a message each time the tap is
    re-enabled.
    """
    if listener_mixin is None:
        if sys.platform != "darwin":
            return False
        try:
            from pynput._util.darwin import ListenerMixin as listener_mixin
        except Exception:
            return False
    if cg_event_tap_enable is None:
        try:
            from Quartz import CGEventTapEnable as cg_event_tap_enable
        except Exception:
            return False
    if disabled_events is None:
        try:
            from Quartz import kCGEventTapDisabledByTimeout, kCGEventTapDisabledByUserInput
        except Exception:
            return False
        disabled_events = (kCGEventTapDisabledByTimeout, kCGEventTapDisabledByUserInput)

    if getattr(listener_mixin, "_tap_reenable_patched", False):
        return True

    orig_create = listener_mixin._create_event_tap
    orig_handler = listener_mixin._handler
    disabled = tuple(disabled_events)

    def _create_event_tap(self):
        tap = orig_create(self)
        self._reenable_tap = tap
        return tap

    def _handler(self, proxy, event_type, event, refcon):
        self._tap_event_count = getattr(self, "_tap_event_count", 0) + 1
        if event_type in disabled:
            if log:
                log(f"macOS disabled the tap (event={event_type!r}); re-enabling")
            tap = getattr(self, "_reenable_tap", None)
            if tap is not None:
                cg_event_tap_enable(tap, True)
            return event
        return orig_handler(self, proxy, event_type, event, refcon)

    listener_mixin._create_event_tap = _create_event_tap
    listener_mixin._handler = _handler
    listener_mixin._tap_reenable_patched = True
    return True
