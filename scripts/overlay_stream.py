#!/usr/bin/env python3
"""Bubble planning for the voice overlay's streamed assistant output.

Claude Code's stream-json emits one `assistant` event per message; a multi-turn
(agent/tool-use) run emits several, each with a distinct `message.id`. The overlay
must show each distinct message as its own bubble instead of overwriting the last
one. This decides, for each streamed chunk, whether to update the current bubble
or start a new one — kept pure so it can be unit-tested without the GUI.
"""


def plan_bubble(last_line, text, msg_key):
    """Return ("update", new_tuple) or ("append", new_tuple) for a streamed chunk.

    last_line: current last (role, text, key) tuple in the overlay, or None.

    The chunk continues the current bubble when:
      - it carries no message key (legacy callers: errors, status, result
        fallback, diff) — preserves the old update-last-assistant behavior; or
      - its key matches the current assistant bubble's key (same message still
        streaming token-by-token); or
      - the current assistant bubble is still an empty placeholder.
    Otherwise a new `message.id` opens a fresh assistant bubble.
    """
    reuse = (
        last_line is not None
        and last_line[0] == "assistant"
        and (msg_key is None or last_line[2] == msg_key or last_line[1] == "")
    )
    if reuse:
        key = last_line[2] if msg_key is None else msg_key
        return "update", ("assistant", text, key)
    return "append", ("assistant", text, msg_key)
