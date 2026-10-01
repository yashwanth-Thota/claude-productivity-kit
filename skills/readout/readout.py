#!/usr/bin/env python3
"""
readout — speak text (last terminal output by default), with a tone chosen by
sentiment analysis. TTS is cheap/local by default; the tone can come from
Haiku 4.5 when an Anthropic key is present, else a local heuristic.

Usage:
  readout                       speak the captured last output (if any)
  readout <text...>             speak the given text
  echo hi | readout             speak stdin
  readout --tts edge <text>     TTS backend: say (default) | edge | piper
  readout --tone calm <text>    force a tone (neutral|success|error|calm)
  readout --dry-run <text>      print chosen tone/voice without speaking
  readout --auto on|off|status  toggle auto-speak (persisted flag)
  readout --install             print zsh hook for last-output capture

All flags may appear before the text; everything after is spoken. When both
stdin and args are present, stdin wins.

"Last output" is captured by a zsh precmd hook (--install) that tees the
previous command's stdout to ~/.cache/readout/last.txt.
"""

import os
import re
import subprocess
import sys

CACHE = os.path.expanduser("~/.cache/readout")
LAST_FILE = os.path.join(CACHE, "last.txt")
FLAG_FILE = os.path.join(CACHE, "auto")  # "1" = auto-speak on

TONES = ("neutral", "success", "error", "calm")

# tone -> (macOS `say` voice, rate in words/min). Calm analytic voice for code.
VOICES = {
    "neutral": ("Samantha", 175),  # coding/status default
    "success": ("Moira", 190),     # crisp, upbeat
    "error": ("Daniel", 165),      # lower, steadier
    "calm": ("Karen", 150),        # slow, soft
}

ANSI = re.compile(r"\x1b\[[0-9;]*m")
POS = set("done ok good yay success passed green works built great love win fast up".split())
NEG = set("fail failed error errored crash crashed broken bad wrong denied refused missing".split())


# ---------- text ----------

def clean(text: str) -> str:
    text = ANSI.sub("", text)
    text = text.replace("`", "").replace("→", "to").replace("✗", "error")
    return text


def gather_stdin():
    if not sys.stdin.isatty():
        return sys.stdin.read().strip()
    return None


def read_last():
    try:
        with open(LAST_FILE, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


# ---------- tone ----------

def classify_local(text: str) -> str:
    words = set(re.findall(r"[a-z']+", text.lower()))
    pos = len(words & POS)
    neg = len(words & NEG)
    if neg > pos:
        return "error"
    if pos > neg:
        return "success"
    return "calm" if len(text) > 600 else "neutral"


def classify_ai(text: str):
    """Ask Haiku 4.5 for a tone. ~100 tokens. Needs ANTHROPIC_API_KEY. Cheap."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    import json
    import urllib.request

    resp = urllib.request.urlopen(
        urllib.request.Request(
            os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com") + "/v1/messages",
            data=json.dumps({
                "model": "claude-haiku-4-5-20251001",
                "max_tokens": 8,
                "messages": [{
                    "role": "user",
                    "content": (
                        "Classify the tone of this text as exactly one of: "
                        "neutral, success, error, calm. Reply one word.\n\n" + text[:2000]
                    ),
                }],
            }).encode(),
            headers={
                "content-type": "application/json",
                "x-api-key": key,
                "anthropic-version": "2023-06-01",
            },
        ),
        timeout=15,
    )
    tone = json.loads(resp.read())["content"][0]["text"].strip().lower()
    return tone if tone in TONES else None


def pick_tone(text: str, forced=None, use_ai: bool = False) -> str:
    if forced:
        return forced
    if use_ai:
        ai = classify_ai(text)
        if ai:
            return ai
    return classify_local(text)


# ---------- TTS ----------

def speak_say(text: str, voice: str, rate: int):
    subprocess.run(["say", "-v", voice, "-r", str(rate), text], check=True)


def speak_mp3(text: str, backend: str, prog: str):
    # edge-tts / piper take text on argv and write an audio file; play with afplay
    out = os.path.join(CACHE, "out.mp3")
    try:
        subprocess.run([prog, "--text", text, "--write-media", out], check=True, capture_output=True)
        subprocess.run(["afplay", out], check=True)
    except FileNotFoundError:
        print(f"✗ {backend} not installed — pip install {backend}", file=sys.stderr)
        sys.exit(1)


def speak(text: str, voice: str, rate: int, backend: str):
    os.makedirs(CACHE, exist_ok=True)
    if backend == "say":
        speak_say(text, voice, rate)
    elif backend == "edge":
        speak_mp3(text, backend, "edge-tts")
    elif backend == "piper":
        speak_mp3(text, backend, "piper")
    else:
        sys.exit(f"✗ unknown tts backend: {backend}")


# ---------- auto flag ----------

def flag_read() -> bool:
    try:
        return open(FLAG_FILE).read().strip() == "1"
    except OSError:
        return False


def flag_write(on: bool):
    os.makedirs(CACHE, exist_ok=True)
    open(FLAG_FILE, "w").write("1" if on else "0")


INSTALL_HOOK = r"""# readout: capture last command line + optional auto-speak. Add to ~/.zshrc
CACHE="$HOME/.cache/readout"; mkdir -p "$CACHE"
READOUT_PY="$HOME/.claude/skills/readout/readout.py"

# store previous command line to last.txt (matches script's LAST_FILE);
# pipe-heavy output is captured via `cmd | readout`
function readout_capture() {
  fc -ln -1 2>/dev/null > "$CACHE/last.txt"
}

# auto-speak after each command when the flag file says "1"
function readout_auto_check() {
  if [ -f "$CACHE/auto" ] && [ "$(cat "$CACHE/auto")" = "1" ]; then
    python3 "$READOUT_PY" 2>/dev/null || true
  fi
}
precmd_functions+=(readout_capture readout_auto_check)

readout(){ python3 "$HOME/.claude/skills/readout/readout.py" "$@"; }
"""


def main():
    args = sys.argv[1:]
    backend = "say"
    forced = None
    use_ai = bool(os.environ.get("ANTHROPIC_API_KEY"))
    dry = False
    text_args: list[str] = []

    i = 0
    while i < len(args):
        a = args[i]
        if a == "--tts":
            backend = args[i + 1] if i + 1 < len(args) else "say"
            i += 2
        elif a == "--tone":
            forced = args[i + 1] if i + 1 < len(args) else None
            i += 2
        elif a == "--ai":
            use_ai = True
            i += 1
        elif a == "--dry-run":
            dry = True
            i += 1
        elif a == "--auto":
            if i + 1 >= len(args):
                print("on" if flag_read() else "off")
                return
            v = args[i + 1]
            if v == "on":
                flag_write(True); print("auto-speak: on")
            elif v == "off":
                flag_write(False); print("auto-speak: off")
            elif v == "status":
                print("on" if flag_read() else "off")
            else:
                print("✗ --auto on|off|status", file=sys.stderr)
                sys.exit(1)
            return
        elif a == "--install":
            print(INSTALL_HOOK)
            return
        else:
            text_args.append(a)
            i += 1

    text = gather_stdin() or " ".join(text_args) or read_last()
    if not text:
        print("no text — pipe in, pass args, or capture last output", file=sys.stderr)
        sys.exit(1)
    text = clean(text)
    if not text:
        print("(empty after cleaning)", file=sys.stderr)
        sys.exit(0)

    tone = pick_tone(text, forced, use_ai)
    voice, rate = VOICES[tone]
    if dry:
        print(f"tone={tone} voice={voice} rate={rate} chars={len(text)}")
        return
    print(f"[readout] tone={tone} voice={voice} rate={rate}")
    speak(text, voice, rate, backend)


if __name__ == "__main__":
    main()
