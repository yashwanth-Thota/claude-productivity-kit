#!/usr/bin/env python3
"""
Voice input + image paste + voice-to-Claude — macOS menu bar app.
Double-tap Ctrl  → start/stop recording, transcribes via Whisper, pastes into active window.
Double-tap Cmd   → start/stop recording, transcribes via Whisper, sends directly to Claude CLI (submits).
Double Ctrl+V    → save clipboard image to ~/.claude/paste-images/, paste @path into active window.

Auto-starts on login via LaunchAgent: com.claude.voice-menubar
To enable:  launchctl load ~/Library/LaunchAgents/com.claude.voice-menubar.plist
To disable: launchctl unload ~/Library/LaunchAgents/com.claude.voice-menubar.plist

Transcript log: ~/.claude/voice-transcripts.jsonl (rolling 100 entries)
"""
from claude_home import CLAUDE_HOME
import sys, argparse, threading, time, json, subprocess, tempfile
from datetime import datetime
from collections import deque
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parent))
import claude_provider as _claude_provider
from overlay_stream import plan_bubble
import numpy as np
import sounddevice as sd
import whisper, pyperclip, rumps, webrtcvad
from pynput import keyboard
import pynput_tap_fix
# macOS disables pynput's event tap under load (e.g. streaming a Claude reply);
# pynput never re-enables it, killing every hotkey. Patch it back on.
pynput_tap_fix.apply(log=lambda m: print(f"[pynput-tap] {m}", flush=True))
from AppKit import (
    NSSound, NSPasteboard,
    NSWindow, NSTextField, NSScrollView, NSTextView, NSButton,
    NSColor, NSFont, NSMakeRect,
    NSWindowStyleMaskBorderless, NSBackingStoreBuffered,
    NSFloatingWindowLevel,
)
from WebKit import WKWebView, WKWebViewConfiguration
from Foundation import NSLocale
from Speech import (
    SFSpeechRecognizer,
    SFSpeechAudioBufferRecognitionRequest,
    SFSpeechRecognizerAuthorizationStatus,
)
from AVFoundation import AVAudioEngine, AVAudioSession

SAMPLE_RATE       = 16000
DOUBLE_TAP_WINDOW = 0.4
MODELS            = ["tiny", "base", "small", "medium", "large"]
DEFAULT_MODEL     = "base"
RECENT_COUNT      = 5     # shown in menu
LOG_MAX           = 100   # entries kept in transcript log
TRAILING_SILENCE  = 2.0   # seconds of silence after speech → auto-stop
VAD_AGGRESSIVENESS = 3    # 0–3; 3 = most aggressive noise filtering
VAD_FRAME_MS      = 30    # webrtcvad frame size (10/20/30 ms)
VAD_FRAME_BYTES   = int(SAMPLE_RATE * VAD_FRAME_MS / 1000) * 2  # 16-bit PCM

LAUNCH_AGENT_LABEL = "com.claude.voice-menubar"
STOP_SCRIPT        = Path(__file__).resolve().parent / "voice-menubar-stop.sh"

ICON_IDLE       = "🎙"
ICON_RECORDING  = "🔴"
ICON_CLAUDE_REC = "🤖"
ICON_PROCESSING = "⏳"
ICON_LOADING    = "⌛"

SOUND_START      = "Ping"
SOUND_STOP       = "Pop"
SOUND_IMAGE      = "Glass"
SOUND_POMO       = "Sosumi"
SOUND_SCREENSHOT = "Purr"

TOOL_RUNNING_SIGNAL  = CLAUDE_HOME / "tool-running.json"
PERMISSION_SIGNAL    = CLAUDE_HOME / "permission-signal.json"
PERMISSION_WAIT_SECS = 12   # fallback: stale tool signal older than this triggers the alert

LOG_PATH            = CLAUDE_HOME / "voice-transcripts.jsonl"
IMAGES_BASE         = CLAUDE_HOME / "paste-images"
ACTIVE_SID_FILE     = CLAUDE_HOME / "active-session-id"
POMODORO_SIGNAL     = CLAUDE_HOME / "pomodoro-signal.json"
POMODORO_STATE      = CLAUDE_HOME / "pomodoro-state.json"
DAILY_BRIEF_SIGNAL  = CLAUDE_HOME / "daily-brief-signal.json"
VOICE_SESSION_FILE  = CLAUDE_HOME / "voice-session-id"
SETTINGS_FILE       = CLAUDE_HOME / "voice-menubar-settings.json"

POMO_WARN_MIN = 5

SPEECH_LOCALE = "en-US"
WAKE_WORD     = "hey claude"

_AGENT_SYSTEM_PROMPT = (
    "You are a computer use agent on macOS with full bash access and Playwright MCP tools.\n\n"
    "ROUTING RULE — decide this first based on the goal:\n"
    "  - Goal involves a WEBSITE or BROWSER task (YouTube, GitHub, Google, any URL):\n"
    "    → Use Playwright MCP tools exclusively: playwright_navigate, playwright_click,\n"
    "      playwright_fill, playwright_screenshot, playwright_select, playwright_hover.\n"
    "      Never use osascript or screencapture for browser tasks.\n"
    "  - Goal involves NATIVE macOS UI (Finder, Settings, desktop apps, system prefs):\n"
    "    → Use the calibration loop below with screencapture + osascript.\n\n"
    "CALIBRATION RULE — for native UI only, mandatory before every click:\n"
    "Coordinates on this display may not match what you expect. Before clicking anything:\n"
    "  1. Estimate target (X, Y) from the last screenshot.\n"
    "  2. Move cursor (no click): `python3 -c \"import Quartz; Quartz.CGWarpMouseCursorPosition((X, Y))\"`\n"
    "  3. Screenshot WITH cursor visible: `screencapture /tmp/cu_screen.png` → attach @/tmp/cu_screen.png\n"
    "  4. If cursor is NOT on target, adjust X/Y and repeat steps 2-3 up to 4 times.\n"
    "  5. Only once confirmed on target: `osascript -e 'tell application \"System Events\" to click at {X, Y}'`\n\n"
    "OTHER RULES:\n"
    "- After every action, verify with a fresh screenshot before the next step.\n"
    "- To open an app: `open -a \"AppName\"`\n"
    "- To press Enter in native UI: `osascript -e 'tell application \"System Events\" to key code 36'`\n\n"
    "Start by deciding: is this a browser task or a native UI task? Then act.\n\nGoal: "
)
WAKE_RESTART_SECS = 45   # SFSpeechRecognizer tasks time out near 60s — restart early

# Configurable defaults (overridden by SETTINGS_FILE at runtime)
DEFAULT_SILENCE      = 1.5
DEFAULT_POMO_PRESETS = [25, 50, 90]
DEFAULT_OVERLAY_POS  = "top-right"
DEFAULT_WAKE_WORD    = False
DEFAULT_TTS               = False
DEFAULT_TTS_VOICE         = "Samantha"
DEFAULT_AUTO_SCREENSHOT   = False
DEFAULT_PERMISSION_ALERT  = True

TTS_MAX_CHARS = 400   # truncate spoken text beyond this
TTS_VOICES    = [
    "Samantha",             # en_US — clear, natural default
    "Daniel",               # en_GB — British male
    "Karen",                # en_AU — Australian female
    "Flo (English (US))",   # en_US — warm female
    "Reed (English (US))",  # en_US — male
    "Eddy (English (US))",  # en_US — casual male
    "Sandy (English (US))", # en_US — friendly female
    "Shelley (English (US))", # en_US — expressive female
]

SILENCE_OPTIONS          = [0.5, 1.0, 1.5, 2.0, 3.0]
OVERLAY_POSITIONS        = ["top-right", "top-left", "bottom-right", "bottom-left"]
POMO_PRESET_OPTIONS      = [15, 25, 50, 90, 120]
FOCUS_GUARD_MULTIPLIER = 2       # threshold = Pomodoro duration × this
FOCUS_BREAK_THRESHOLD  = 15 * 60  # 15 min gap resets accumulated focus

CLAUDE_SETTINGS_FILE = CLAUDE_HOME / "settings.json"


def _toggle_claude_setting(key: str, on_value: str, off_value: str | None = None) -> bool:
    """Toggle a key in ~/.claude/settings.json env block. Returns new enabled state."""
    try:
        cfg = json.loads(CLAUDE_SETTINGS_FILE.read_text())
    except Exception:
        # Never rewrite settings.json from a failed read — a torn/concurrent
        # read here would wipe hooks, permissions, and env on write-back.
        return _get_claude_setting(key, on_value)
    env = cfg.setdefault("env", {})
    enabled = env.get(key) == on_value
    if enabled:
        if off_value is None:
            env.pop(key, None)
        else:
            env[key] = off_value
    else:
        env[key] = on_value
    CLAUDE_SETTINGS_FILE.write_text(json.dumps(cfg, indent=4))
    return not enabled


def _get_claude_setting(key: str, on_value: str) -> bool:
    try:
        cfg = json.loads(CLAUDE_SETTINGS_FILE.read_text())
        return cfg.get("env", {}).get(key) == on_value
    except Exception:
        return False


def _build_claude_env() -> dict:
    """Env for the claude subprocess — provider routing driven by settings.json.

    settings.json is the single source of truth: if it opts into Bedrock/Vertex we
    route there, otherwise plain Anthropic and any inherited Bedrock/Vertex env is
    stripped so a stale launchd plist can't force the wrong provider."""
    return _claude_provider.build_claude_env(CLAUDE_SETTINGS_FILE)


def _claude_model() -> str | None:
    """Return the model from settings.json, or None to let claude use its default."""
    return _claude_provider.claude_model(CLAUDE_SETTINGS_FILE)


def load_settings() -> dict:
    defaults = {
        "silence":           DEFAULT_SILENCE,
        "pomo_presets":      DEFAULT_POMO_PRESETS,
        "overlay_pos":       DEFAULT_OVERLAY_POS,
        "wake_word":         DEFAULT_WAKE_WORD,
        "tts":               DEFAULT_TTS,
        "tts_voice":         DEFAULT_TTS_VOICE,
        "auto_screenshot":   DEFAULT_AUTO_SCREENSHOT,
        "permission_alert":  DEFAULT_PERMISSION_ALERT,
    }
    if SETTINGS_FILE.exists():
        try:
            data = json.loads(SETTINGS_FILE.read_text())
            defaults.update(data)
        except Exception:
            pass
    return defaults


def save_settings(cfg: dict):
    SETTINGS_FILE.write_text(json.dumps(cfg, indent=2))


def current_images_dir() -> Path:
    """Return paste-images/<session_id> if a session is active, else base dir."""
    if ACTIVE_SID_FILE.exists():
        sid = ACTIVE_SID_FILE.read_text().strip()
        if sid:
            return IMAGES_BASE / sid
    return IMAGES_BASE

# NSPasteboard types to try for image data
_IMG_TYPES = [
    ("public.png",          "png"),
    ("NSPasteboardTypePNG", "png"),
    ("public.tiff",         "tiff"),
    ("NSPasteboardTypeTIFF","tiff"),
]


def play_sound(name: str):
    # NSSound.play() only works on the main thread (voice recording callbacks,
    # Pomodoro tick). For background threads use afplay on the system sound file.
    sound_path = f"/System/Library/Sounds/{name}.aiff"
    import os
    if os.path.exists(sound_path):
        subprocess.Popen(["afplay", sound_path])
    else:
        s = NSSound.soundNamed_(name)
        if s:
            s.play()


_MD_STRIP_RE = None

def _md_strip(text: str) -> str:
    """Remove markdown so TTS reads clean prose."""
    import re
    global _MD_STRIP_RE
    if _MD_STRIP_RE is None:
        _MD_STRIP_RE = re.compile(
            r"```.*?```|`[^`]+`"          # code blocks / inline code
            r"|!\[.*?\]\(.*?\)"           # images
            r"|\[([^\]]+)\]\([^)]+\)"     # links → keep label
            r"|#{1,6}\s+"                 # headings
            r"|\*{1,3}([^*]+)\*{1,3}"    # bold/italic → keep text
            r"|_{1,3}([^_]+)_{1,3}"      # underline/italic → keep text
            r"|\|[^\n]+\|"               # table rows
            r"|^[-*+]\s+"                # list bullets
            r"|^\d+\.\s+",               # numbered list
            re.DOTALL | re.MULTILINE,
        )
    # Replace patterns, keeping capture groups (link labels, bold text)
    def _sub(m):
        return m.group(2) or m.group(3) or m.group(1) or " "
    clean = _MD_STRIP_RE.sub(_sub, text)
    # Collapse extra whitespace
    clean = re.sub(r"\s+", " ", clean).strip()
    return clean


def speak(text: str, voice: str = DEFAULT_TTS_VOICE):
    """Speak text via macOS say in a background thread. Fire-and-forget."""
    clean = _md_strip(text)
    if len(clean) > TTS_MAX_CHARS:
        clean = clean[:TTS_MAX_CHARS].rsplit(" ", 1)[0] + "… see overlay for full response."
    if clean:
        # -r 175 is slightly slower than the default 200 — noticeably more natural
        threading.Thread(
            target=subprocess.run,
            args=(["say", "-v", voice, "-r", "175", clean],),
            kwargs={"capture_output": True},
            daemon=True,
        ).start()


def load_log() -> deque:
    """Load existing transcript log into a deque capped at LOG_MAX."""
    entries = deque(maxlen=LOG_MAX)
    if LOG_PATH.exists():
        for line in LOG_PATH.read_text().strip().splitlines():
            try:
                entries.append(json.loads(line))
            except Exception:
                continue
    return entries


def save_log(entries: deque):
    """Rewrite the log file with current entries."""
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(json.dumps(e) for e in entries) + "\n")


def append_transcript(entries: deque, text: str, model: str):
    """Add a new entry and persist. Deque handles the 100-entry cap."""
    entries.append({
        "ts": datetime.now().isoformat(timespec="seconds"),
        "model": model,
        "text": text,
    })
    save_log(entries)


import objc
from Foundation import NSObject


class LiveTranscriber:
    """Real-time speech → text using SFSpeechRecognizer + AVAudioEngine.

    Calls on_partial(text) as the user speaks.
    Calls on_final(text) when stop() is called.
    Auto-stops after SPEECH_SILENCE seconds of silence.
    """

    def __init__(self, on_partial, on_final, on_stop, silence: float = DEFAULT_SILENCE):
        self._on_partial = on_partial
        self._on_final   = on_final
        self._on_stop    = on_stop
        self._silence    = silence
        locale  = NSLocale.alloc().initWithLocaleIdentifier_(SPEECH_LOCALE)
        self._recognizer = SFSpeechRecognizer.alloc().initWithLocale_(locale)
        self._engine     = AVAudioEngine.alloc().init()
        self._request    = None
        self._task       = None
        self._last_text  = ""
        self._last_ts    = time.time()
        self._watchdog   = None
        self._stopped    = False

    def start(self):
        self._request  = SFSpeechAudioBufferRecognitionRequest.alloc().init()
        self._request.setShouldReportPartialResults_(True)
        self._stopped  = False
        self._last_text = ""
        self._last_ts  = time.time()

        input_node = self._engine.inputNode()
        fmt = input_node.outputFormatForBus_(0)

        def _handler(result, error):
            if self._stopped:
                return
            if result:
                text = result.bestTranscription().formattedString()
                if text != self._last_text:
                    self._last_text = text
                    self._last_ts   = time.time()
                    self._on_partial(text)
            if error:
                self._do_stop()

        self._task = self._recognizer.recognitionTaskWithRequest_resultHandler_(
            self._request, _handler
        )

        input_node.installTapOnBus_bufferSize_format_block_(
            0, 1024, fmt,
            lambda buf, when: self._request.appendAudioPCMBuffer_(buf)
        )
        self._engine.prepare()
        self._engine.startAndReturnError_(None)

        self._watchdog = threading.Thread(target=self._silence_watchdog, daemon=True)
        self._watchdog.start()

    def _silence_watchdog(self):
        while not self._stopped:
            time.sleep(0.2)
            if self._last_text and time.time() - self._last_ts >= self._silence:
                self._do_stop()
                return

    def stop(self):
        """Manual stop — same path as auto."""
        self._do_stop()

    def _do_stop(self):
        if self._stopped:
            return
        self._stopped = True
        try:
            self._engine.inputNode().removeTapOnBus_(0)
            self._engine.stop()
            self._request.endAudio()
            if self._task:
                self._task.cancel()
        except Exception:
            pass
        self._on_final(self._last_text)
        self._on_stop()

class WakeWordListener:
    """Always-on recogniser that fires on_triggered() when WAKE_WORD is heard.

    Restarts itself every WAKE_RESTART_SECS to avoid SFSpeechRecognizer's ~60s
    task timeout. Paused during active recording so the engines don't conflict.
    """

    def __init__(self, on_triggered):
        self._on_triggered = on_triggered
        self._stopped      = True
        self._paused       = False
        self._lock         = threading.Lock()
        self._engine       = None
        self._task         = None
        self._request      = None
        self._restart_timer = None
        locale = NSLocale.alloc().initWithLocaleIdentifier_(SPEECH_LOCALE)
        self._recognizer = SFSpeechRecognizer.alloc().initWithLocale_(locale)

    def start(self):
        with self._lock:
            if not self._stopped:
                return
            self._stopped = False
        self._run_cycle()

    def stop(self):
        with self._lock:
            self._stopped = True
        self._teardown()

    def pause(self):
        """Called when main recording starts — silence the wake listener."""
        self._paused = True
        self._teardown()

    def resume(self):
        """Called when main recording ends — restart wake listener."""
        self._paused = False
        with self._lock:
            if not self._stopped:
                self._run_cycle()

    def _run_cycle(self):
        if self._stopped or self._paused:
            return
        try:
            self._engine  = AVAudioEngine.alloc().init()
            self._request = SFSpeechAudioBufferRecognitionRequest.alloc().init()
            self._request.setShouldReportPartialResults_(True)

            def _handler(result, error):
                if self._stopped or self._paused:
                    return
                if result:
                    text = result.bestTranscription().formattedString().lower()
                    if WAKE_WORD in text:
                        self._teardown()
                        self._on_triggered()
                        return
                if error:
                    # Restart on error (e.g. timeout)
                    self._teardown()
                    threading.Timer(0.5, self._run_cycle).start()

            self._task = self._recognizer.recognitionTaskWithRequest_resultHandler_(
                self._request, _handler
            )
            input_node = self._engine.inputNode()
            fmt = input_node.outputFormatForBus_(0)
            input_node.installTapOnBus_bufferSize_format_block_(
                0, 1024, fmt,
                lambda buf, when: self._request.appendAudioPCMBuffer_(buf) if not self._stopped else None,
            )
            self._engine.prepare()
            self._engine.startAndReturnError_(None)

            # Proactive restart before 60s timeout
            self._restart_timer = threading.Timer(WAKE_RESTART_SECS, self._restart)
            self._restart_timer.daemon = True
            self._restart_timer.start()
        except Exception:
            threading.Timer(1.0, self._run_cycle).start()

    def _restart(self):
        if self._stopped or self._paused:
            return
        self._teardown()
        self._run_cycle()

    def _teardown(self):
        if self._restart_timer:
            self._restart_timer.cancel()
            self._restart_timer = None
        try:
            if self._engine:
                self._engine.inputNode().removeTapOnBus_(0)
                self._engine.stop()
            if self._request:
                self._request.endAudio()
            if self._task:
                self._task.cancel()
        except Exception:
            pass
        self._engine  = None
        self._request = None
        self._task    = None


class _MainThreadRunner(NSObject):
    """Tiny NSObject helper that runs a Python callable on the main thread.
    No @objc.python_method — run_ must be a real ObjC selector for performSelectorOnMainThread_ to find it.
    """
    def run_(self, _):
        self._fn()


_OVERLAY_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
body {
    background: #141416;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", sans-serif;
    font-size: 13px;
    color: #e8e8e8;
    overflow: hidden;
    height: 100vh;
    display: flex;
    flex-direction: column;
}
/* ── Tab bar ── */
.tab-bar {
    display: flex;
    background: #1a1a1d;
    border-bottom: 1px solid #333;
    flex-shrink: 0;
}
.tab-btn {
    flex: 1;
    padding: 7px 0;
    background: none;
    border: none;
    color: #888;
    font-size: 12px;
    cursor: pointer;
    position: relative;
    transition: color 0.15s;
}
.tab-btn.active {
    color: #e8e8e8;
    border-bottom: 2px solid #5bb3f5;
}
.tab-btn .badge {
    display: inline-block;
    background: #c87e00;
    color: #fff;
    font-size: 10px;
    font-weight: bold;
    border-radius: 8px;
    padding: 1px 5px;
    margin-left: 4px;
    vertical-align: middle;
}
/* ── Tab panes ── */
.tab-pane {
    display: none;
    flex: 1;
    overflow-y: auto;
    overflow-x: hidden;
    padding: 8px 10px 16px;
}
.tab-pane.active { display: block; }
.bubble { margin-bottom: 10px; display: flex; flex-direction: column; }
.bubble.user  { align-items: flex-end; }
.bubble.assistant, .bubble.status { align-items: flex-start; }
.label {
    font-size: 10px;
    color: #888;
    margin-bottom: 3px;
    padding: 0 4px;
}
.body {
    max-width: 92%;
    padding: 7px 10px;
    border-radius: 12px;
    line-height: 1.5;
    word-break: break-word;
}
.bubble.user .body {
    background: #1a4a7a;
    border-bottom-right-radius: 3px;
}
.bubble.assistant .body {
    background: #2a2a2e;
    border-bottom-left-radius: 3px;
}
.bubble.status .body {
    background: transparent;
    color: #888;
    font-style: italic;
    font-size: 12px;
    padding: 4px 6px;
}
.bubble.permission .body {
    background: #3a2800;
    border: 1px solid #c87e00;
    border-radius: 10px;
    color: #f5c542;
    font-size: 12px;
    padding: 8px 12px;
}
.permission-title { font-weight: bold; margin-bottom: 4px; font-size: 12px; }
.permission-session { font-size: 11px; color: #d4a017; margin-bottom: 6px; }
.permission-cmd {
    background: #1e1800;
    border-radius: 5px;
    padding: 5px 8px;
    font-family: "SF Mono", Menlo, monospace;
    font-size: 11px;
    color: #ffd980;
    word-break: break-all;
    margin-bottom: 8px;
    max-height: 80px;
    overflow-y: auto;
}
.permission-btns { display: flex; gap: 6px; }
.perm-btn {
    flex: 1;
    padding: 5px 0;
    border-radius: 6px;
    border: none;
    font-size: 12px;
    font-weight: bold;
    cursor: pointer;
}
.perm-btn.allow { background: #1a6e1a; color: #90ee90; }
.perm-btn.deny  { background: #6e1a1a; color: #ff9090; }
.perm-btn:hover.allow { background: #228b22; }
.perm-btn:hover.deny  { background: #8b0000; }
.bubble.partial .body { opacity: 0.6; }
/* Markdown elements */
p  { margin: 0 0 6px; }
p:last-child { margin-bottom: 0; }
code {
    background: #1e1e22;
    border-radius: 4px;
    padding: 1px 5px;
    font-family: "SF Mono", Menlo, monospace;
    font-size: 12px;
    color: #e06c75;
}
pre {
    background: #1e1e22;
    border-radius: 8px;
    padding: 10px;
    overflow-x: auto;
    margin: 6px 0;
}
pre code {
    background: none;
    padding: 0;
    color: #abb2bf;
    font-size: 12px;
    line-height: 1.5;
}
table {
    border-collapse: collapse;
    width: 100%;
    margin: 6px 0;
    font-size: 12px;
}
th, td {
    border: 1px solid #444;
    padding: 5px 8px;
    text-align: left;
}
th { background: #333; color: #ccc; }
tr:nth-child(even) td { background: #252528; }
blockquote {
    border-left: 3px solid #555;
    padding-left: 10px;
    color: #aaa;
    margin: 4px 0;
}
ul, ol { padding-left: 18px; margin: 4px 0; }
li { margin-bottom: 2px; }
strong { color: #fff; }
em { color: #bbb; }
a { color: #5bb3f5; text-decoration: none; }
img.thumb {
    max-width: 100%;
    max-height: 160px;
    border-radius: 6px;
    margin-bottom: 4px;
    display: block;
}
::-webkit-scrollbar { width: 6px; }
::-webkit-scrollbar-track { background: #141416; }
::-webkit-scrollbar-thumb { background: #444; border-radius: 3px; }
::-webkit-scrollbar-thumb:hover { background: #666; }
h1,h2,h3 { color: #fff; margin: 8px 0 4px; }
h1 { font-size: 15px; }
h2 { font-size: 14px; }
h3 { font-size: 13px; }
"""

_OVERLAY_HTML_SHELL = """<!DOCTYPE html>
<html><head>
<meta charset="utf-8">
<style>{css}</style>
</head><body>
<div class="tab-bar">
  <button class="tab-btn active" id="btn-chat"   onclick="switchTab('chat')">💬 Chat</button>
  <button class="tab-btn"        id="btn-alerts" onclick="switchTab('alerts')">🔔 Alerts</button>
</div>
<div class="tab-pane active" id="tab-chat"></div>
<div class="tab-pane"        id="tab-alerts"></div>
<script>
function switchTab(name) {{
  document.querySelectorAll('.tab-btn').forEach(function(b){{b.classList.remove('active');}});
  document.querySelectorAll('.tab-pane').forEach(function(p){{p.classList.remove('active');}});
  document.getElementById('btn-' + name).classList.add('active');
  document.getElementById('tab-' + name).classList.add('active');
  if (name === 'alerts') {{
    var b = document.querySelector('#btn-alerts .badge');
    if (b) b.remove();
  }}
}}
function badgeAlerts() {{
  var btn = document.getElementById('btn-alerts');
  if (btn.classList.contains('active')) return;
  if (!btn.querySelector('.badge')) {{
    var b = document.createElement('span');
    b.className = 'badge';
    b.textContent = '!';
    btn.appendChild(b);
  }}
}}
</script>
</body></html>"""

# Append into a specific tab pane
_OVERLAY_JS_APPEND = """
(function() {{
    var pane = document.getElementById('tab-{tab}');
    var div = document.createElement('div');
    div.innerHTML = {html_json};
    pane.appendChild(div);
    pane.scrollTop = pane.scrollHeight;
    {badge_call}
}})();
"""

# Update last child of a specific tab pane
_OVERLAY_JS_UPDATE_LAST = """
(function() {{
    var pane = document.getElementById('tab-{tab}');
    var divs = pane.children;
    if (divs.length > 0) {{
        divs[divs.length - 1].innerHTML = {html_json};
    }} else {{
        var div = document.createElement('div');
        div.innerHTML = {html_json};
        pane.appendChild(div);
    }}
    pane.scrollTop = pane.scrollHeight;
}})();
"""


def _md_to_html(text: str) -> str:
    import mistune
    return mistune.html(text)


def _bubble_html(role: str, text: str, img_path: str = "") -> str:
    extra_class = ""
    if role == "user_partial":
        label = "🎙"
        extra_class = "user partial"
        body = f"<em>{text or '…'}</em>"
    elif role == "user":
        label = "🎙"
        extra_class = "user"
        img_tag = f'<img class="thumb" src="file://{img_path}">' if img_path else ""
        body = img_tag + (f"<p>{text}</p>" if text else "")
    elif role == "status":
        label = ""
        extra_class = "status"
        body = f"<p>{text}</p>"
    else:  # assistant
        label = "Claude"
        extra_class = "assistant"
        body = _md_to_html(text) if text else "<em>…</em>"

    label_html = f'<div class="label">{label}</div>' if label else ""
    return f'<div class="bubble {extra_class}">{label_html}<div class="body">{body}</div></div>'


class VoiceOverlay:
    """Persistent HUD backed by WKWebView — renders markdown, tables, images."""

    W, H        = 400, 480
    MARGIN      = 16
    BTN_H       = 22
    MINI_H      = 36

    def __init__(self, position: str = "top-right"):
        self._window      = None
        self._wv          = None
        self._lines       = []   # chat tab: list of (role, text, img_path)
        self._alert_lines = []   # alerts tab: list of (role, text, img_path)
        self._position    = position
        self._minimized   = False
        self._visible     = False
        self._build_window()

    def _dispatch(self, fn):
        helper = _MainThreadRunner.alloc().init()
        helper._fn = fn
        helper.performSelectorOnMainThread_withObject_waitUntilDone_(
            "run:", None, False
        )

    def _compute_origin(self, frame):
        pos = self._position
        sw, sh = frame.size.width, frame.size.height
        if pos == "top-left":
            x, y = self.MARGIN, sh - self.H - self.MARGIN - 24
        elif pos == "bottom-right":
            x, y = sw - self.W - self.MARGIN, self.MARGIN
        elif pos == "bottom-left":
            x, y = self.MARGIN, self.MARGIN
        else:
            x, y = sw - self.W - self.MARGIN, sh - self.H - self.MARGIN - 24
        return x, y

    def reposition(self, position: str):
        def _fn():
            self._position = position
            from AppKit import NSScreen
            frame = NSScreen.mainScreen().frame()
            x, y  = self._compute_origin(frame)
            self._window.setFrameOrigin_((x, y))
        self._dispatch(_fn)

    def _build_window(self):
        from AppKit import NSScreen
        frame = NSScreen.mainScreen().frame()
        x, y  = self._compute_origin(frame)
        rect  = NSMakeRect(x, y, self.W, self.H)

        win = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, NSWindowStyleMaskBorderless, NSBackingStoreBuffered, False,
        )
        win.setLevel_(NSFloatingWindowLevel + 1)
        win.setOpaque_(False)
        win.setAlphaValue_(0.95)
        win.setIgnoresMouseEvents_(False)
        win.setBackgroundColor_(
            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.10, 0.10, 0.12, 0.95)
        )

        cv = win.contentView()

        # Title bar sits at the TOP of the content view (AppKit y=0 is bottom,
        # so top = H - bar_h in content-view coords)
        bar_h = self.BTN_H + 8
        bar_y = self.H - bar_h

        # NSViewMinYMargin = 0x08 — flexible space below, view stays pinned to top
        # This is critical: when the window shrinks to MINI_H on minimize, the
        # content view shrinks too. Without this mask, bar_y=H-bar_h is outside
        # the shrunken content view and the title bar disappears.
        NSViewMinYMargin = 0x08

        from AppKit import NSView
        bar_bg = NSView.alloc().initWithFrame_(NSMakeRect(0, bar_y, self.W, bar_h))
        bar_bg.setAutoresizingMask_(NSViewMinYMargin)
        bar_bg.setWantsLayer_(True)
        bar_bg.layer().setBackgroundColor_(
            NSColor.colorWithCalibratedRed_green_blue_alpha_(0.08, 0.08, 0.10, 1.0).CGColor()
        )
        cv.addSubview_(bar_bg)

        # Title label — narrowed to make room for 5 buttons
        title_lbl = NSTextField.alloc().initWithFrame_(
            NSMakeRect(8, bar_y + 4, self.W - 150, self.BTN_H)
        )
        title_lbl.setAutoresizingMask_(NSViewMinYMargin)
        title_lbl.setStringValue_("🎙 Claude")
        title_lbl.setBezeled_(False)
        title_lbl.setDrawsBackground_(False)
        title_lbl.setEditable_(False)
        title_lbl.setSelectable_(False)
        title_lbl.setFont_(NSFont.systemFontOfSize_(11.0))
        title_lbl.setTextColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(0.6, 0.6, 0.65, 1.0))
        cv.addSubview_(title_lbl)

        def _mk_btn(x, title, font_size=13.0):
            btn = NSButton.alloc().initWithFrame_(NSMakeRect(x, bar_y + 4, 24, self.BTN_H))
            btn.setAutoresizingMask_(NSViewMinYMargin)
            btn.setTitle_(title)
            btn.setBezelStyle_(0)
            btn.setBordered_(False)
            btn.setFont_(NSFont.systemFontOfSize_(font_size))
            cv.addSubview_(btn)
            return btn

        # Buttons right→left: ✕  –  📸  🔊  🎙
        close_btn      = _mk_btn(self.W - 28, "✕", 12.0)
        mini_btn       = _mk_btn(self.W - 54, "–", 14.0)
        screenshot_btn = _mk_btn(self.W - 82, "📸")
        self._tts_bar_btn  = _mk_btn(self.W - 110, "🔈")
        self._mute_btn     = _mk_btn(self.W - 138, "🎙")

        # WKWebView fills the area below the title bar
        wv_rect = NSMakeRect(0, 0, self.W, self.H - bar_h)
        cfg = WKWebViewConfiguration.alloc().init()
        # Register JS message handler for Allow/Deny button clicks
        self._msg_handler = _PermissionMessageHandler.alloc().init()
        self._msg_handler._overlay = self
        cfg.userContentController().addScriptMessageHandler_name_(
            self._msg_handler, "permissionAction"
        )
        wv = WKWebView.alloc().initWithFrame_configuration_(wv_rect, cfg)
        # Disable WKWebView's own background so the NSWindow dark bg shows through
        wv.setValue_forKey_(False, "drawsBackground")
        cv.addSubview_(wv)

        self._window = win
        self._wv     = wv

        # base URL allows file:// image paths to load
        from Foundation import NSURL
        base_url = NSURL.fileURLWithPath_("/")
        shell = _OVERLAY_HTML_SHELL.format(css=_OVERLAY_CSS)
        wv.loadHTMLString_baseURL_(shell, base_url)

        # Wire buttons
        self._close_helper = _CloseHelper.alloc().init()
        self._close_helper._overlay = self
        close_btn.setTarget_(self._close_helper)
        close_btn.setAction_("close:")

        self._mini_helper = _MiniHelper.alloc().init()
        self._mini_helper._overlay = self
        mini_btn.setTarget_(self._mini_helper)
        mini_btn.setAction_("minimize:")

        self._screenshot_helper = _ScreenshotHelper.alloc().init()
        self._screenshot_helper._overlay = self
        screenshot_btn.setTarget_(self._screenshot_helper)
        screenshot_btn.setAction_("capture:")

        self._mute_helper = _MuteHelper.alloc().init()
        self._mute_helper._overlay = self
        self._mute_btn.setTarget_(self._mute_helper)
        self._mute_btn.setAction_("toggle:")

        self._tts_bar_helper = _TtsBarHelper.alloc().init()
        self._tts_bar_helper._overlay = self
        self._tts_bar_btn.setTarget_(self._tts_bar_helper)
        self._tts_bar_btn.setAction_("toggle:")

    def _js_append(self, role: str, text: str, img_path: str = "", tab: str = "chat"):
        html  = _bubble_html(role, text, img_path)
        badge = "badgeAlerts();" if tab == "alerts" else ""
        js    = _OVERLAY_JS_APPEND.format(tab=tab, html_json=json.dumps(html), badge_call=badge)
        self._wv.evaluateJavaScript_completionHandler_(js, None)

    def _js_update_last(self, role: str, text: str, img_path: str = "", tab: str = "chat"):
        html = _bubble_html(role, text, img_path)
        js   = _OVERLAY_JS_UPDATE_LAST.format(tab=tab, html_json=json.dumps(html))
        self._wv.evaluateJavaScript_completionHandler_(js, None)

    def show_listening(self):
        def _fn():
            self._lines.append(("user_partial", "", ""))
            self._js_append("user_partial", "")
            self._visible = True
            self._window.orderFrontRegardless()
        self._dispatch(_fn)

    def update_partial(self, text: str):
        def _fn():
            if self._lines and self._lines[-1][0] == "user_partial":
                self._lines[-1] = ("user_partial", text, "")
                self._js_update_last("user_partial", text)
        self._dispatch(_fn)

    def finalize_user(self, text: str, img_path: str = ""):
        def _fn():
            if self._lines and self._lines[-1][0] == "user_partial":
                self._lines[-1] = ("user", text, img_path)
                self._js_update_last("user", text, img_path)
            else:
                self._lines.append(("user", text, img_path))
                self._js_append("user", text, img_path)
            self._lines.append(("assistant", "", ""))
            self._js_append("assistant", "")
        self._dispatch(_fn)

    def stream_chunk(self, text: str, msg_key=None):
        def _fn():
            last = self._lines[-1] if self._lines else None
            action, line = plan_bubble(last, text, msg_key)
            if action == "update":
                self._lines[-1] = line
                self._js_update_last("assistant", text)
            else:
                self._lines.append(line)
                self._js_append("assistant", text)
        self._dispatch(_fn)

    def show_transcribing(self, text: str):
        def _fn():
            if self._lines and self._lines[-1][0] in ("user_partial", "status"):
                self._lines[-1] = ("user", text, "")
                self._js_update_last("user", text)
            else:
                self._lines.append(("user", text, ""))
                self._js_append("user", text)
            self._lines.append(("assistant", "", ""))
            self._js_append("assistant", "")
        self._dispatch(_fn)

    def show_response(self, response: str):
        def _fn():
            if self._lines and self._lines[-1][0] in ("assistant", "status"):
                self._lines[-1] = ("assistant", response, "")
                self._js_update_last("assistant", response)
            else:
                self._lines.append(("assistant", response, ""))
                self._js_append("assistant", response)
            self._visible = True
            self._window.orderFrontRegardless()
        self._dispatch(_fn)

    def minimize(self):
        def _fn():
            if self._minimized:
                return
            self._minimized = True
            self._wv.setHidden_(True)
            from AppKit import NSScreen
            frame = NSScreen.mainScreen().frame()
            x, y  = self._compute_origin(frame)
            # AppKit origin is bottom-left. To keep the top edge fixed while
            # shrinking height, shift y up by (H - MINI_H).
            self._window.setFrame_display_(
                NSMakeRect(x, y + self.H - self.MINI_H, self.W, self.MINI_H), True
            )
            self._window.orderFrontRegardless()
        self._dispatch(_fn)

    def restore(self):
        def _fn():
            if not self._minimized:
                return
            self._minimized = False
            from AppKit import NSScreen
            frame = NSScreen.mainScreen().frame()
            x, y  = self._compute_origin(frame)
            # Restore: shift y back down to original origin.
            self._window.setFrame_display_(
                NSMakeRect(x, y, self.W, self.H), True
            )
            self._wv.setHidden_(False)
            self._window.orderFrontRegardless()
        self._dispatch(_fn)

    def hide(self):
        def _fn():
            self._visible = False
            self._window.orderOut_(None)
        self._dispatch(_fn)

    def temp_hide(self, sync: bool = False):
        def _fn():
            self._window.orderOut_(None)
        helper = _MainThreadRunner.alloc().init()
        helper._fn = _fn
        helper.performSelectorOnMainThread_withObject_waitUntilDone_(
            "run:", None, sync
        )

    def temp_show(self):
        def _fn():
            self._window.orderFrontRegardless()
        self._dispatch(_fn)

    def show(self, text: str, auto_hide: bool = False):
        """Show a system/notification message in the Alerts tab."""
        def _fn():
            self._alert_lines.append(("assistant", text, ""))
            self._js_append("assistant", text, tab="alerts")
            self._visible = True
            self._window.orderFrontRegardless()
        self._dispatch(_fn)

    def update(self, text: str):
        """Append or update a status message in the Alerts tab."""
        def _fn():
            if self._alert_lines and self._alert_lines[-1][0] in ("status", "user_partial"):
                self._alert_lines[-1] = ("status", text, "")
                self._js_update_last("status", text, tab="alerts")
            else:
                self._alert_lines.append(("status", text, ""))
                self._js_append("status", text, tab="alerts")
        self._dispatch(_fn)

    def show_permission_alert(self, tool: str, preview: str, session_title: str = "", tty: str = "", message: str = "", can_act: bool = True):
        self._permission_tty = tty
        def _fn():
            import html as _html
            headline     = message or (f"Waiting for permission — {tool}" if tool else "Waiting for permission")
            session_html = f'<div class="permission-session">📋 {_html.escape(session_title)}</div>' if session_title else ""
            cmd_html     = f'<div class="permission-cmd">{_html.escape(preview)}</div>' if preview else ""
            btns_html    = (
                f'<div class="permission-btns">'
                f'<button class="perm-btn allow" onclick="webkit.messageHandlers.permissionAction.postMessage(\'allow\')">✓ Allow</button>'
                f'<button class="perm-btn deny"  onclick="webkit.messageHandlers.permissionAction.postMessage(\'deny\')">✕ Deny</button>'
                f'</div>'
            ) if can_act else ""
            body = (
                f'<div class="permission-title">⚠️ {_html.escape(headline)}</div>'
                f'{session_html}'
                f'{cmd_html}'
                f'{btns_html}'
            )
            html_str = f'<div class="bubble permission"><div class="body">{body}</div></div>'
            if self._alert_lines and self._alert_lines[-1][0] == "permission":
                self._alert_lines[-1] = ("permission", tool, "")
                js = _OVERLAY_JS_UPDATE_LAST.format(tab="alerts", html_json=json.dumps(html_str))
                self._wv.evaluateJavaScript_completionHandler_(js, None)
            else:
                self._alert_lines.append(("permission", tool, ""))
                js = _OVERLAY_JS_APPEND.format(tab="alerts", html_json=json.dumps(html_str), badge_call="badgeAlerts();")
                self._wv.evaluateJavaScript_completionHandler_(js, None)
            self._visible = True
            self._window.orderFrontRegardless()
        self._dispatch(_fn)

    def _handle_permission_action(self, action: str):
        """Called by _PermissionMessageHandler when Allow/Deny is clicked."""
        tty = getattr(self, "_permission_tty", "")
        key = "y" if action == "allow" else "n"
        threading.Thread(target=self._send_permission_key, args=(key, tty), daemon=True).start()
        # Remove the signal so the poller doesn't re-raise the same alert
        try:
            PERMISSION_SIGNAL.unlink(missing_ok=True)
        except Exception:
            pass
        if self._app is not None:
            self._app._permission_alerted = False
        self.clear_permission_alert()

    def _send_permission_key(self, key: str, tty: str):
        """Send y/n keystroke to the Claude terminal session."""
        sent = False
        # Try writing directly to the tty if we have one
        if tty:
            try:
                with open(tty, "w") as f:
                    f.write(key + "\n")
                sent = True
            except Exception:
                pass
        # Fallback: AppleScript to iTerm2 — type into the session whose tty matches
        if not sent and tty:
            script = f'''
tell application "iTerm2"
    repeat with w in windows
        repeat with t in tabs of w
            repeat with s in sessions of t
                if tty of s contains "{tty.replace("/dev/", "")}" then
                    tell s to write text "{key}"
                    return
                end if
            end repeat
        end repeat
    end repeat
end tell'''
            try:
                subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
                sent = True
            except Exception:
                pass
        # Last resort: send to frontmost iTerm2 session
        if not sent:
            script = f'tell application "iTerm2" to tell current session of current window to write text "{key}"'
            try:
                subprocess.run(["osascript", "-e", script], capture_output=True, timeout=5)
            except Exception:
                pass

    def clear_permission_alert(self):
        def _fn():
            if self._alert_lines and self._alert_lines[-1][0] == "permission":
                self._alert_lines.pop()
                js = """(function(){
                    var pane=document.getElementById('tab-alerts');
                    if(pane.children.length>0) pane.removeChild(pane.children[pane.children.length-1]);
                })();"""
                self._wv.evaluateJavaScript_completionHandler_(js, None)
        self._dispatch(_fn)


class _PermissionMessageHandler(NSObject):
    """Receives JS messages from Allow/Deny buttons in the permission bubble."""
    def userContentController_didReceiveScriptMessage_(self, controller, message):
        action = str(message.body())  # "allow" or "deny"
        self._overlay._handle_permission_action(action)


class _CloseHelper(NSObject):
    def close_(self, sender):
        self._overlay.hide()


class _MiniHelper(NSObject):
    def minimize_(self, sender):
        if self._overlay._minimized:
            self._overlay.restore()
        else:
            self._overlay.minimize()


class _ScreenshotHelper(NSObject):
    def capture_(self, sender):
        app = self._overlay._app
        threading.Thread(target=app._capture_interactive_for_claude, daemon=True).start()


class _MuteHelper(NSObject):
    def toggle_(self, sender):
        self._overlay._app._toggle_mute_bar()


class _TtsBarHelper(NSObject):
    def toggle_(self, sender):
        self._overlay._app._toggle_tts_bar()


class VoiceApp(rumps.App):
    def __init__(self, model_name: str):
        super().__init__(ICON_LOADING, quit_button="Quit")
        self._cfg = load_settings()

        self.model_name   = model_name
        self.model        = None
        self.recording    = False
        self.audio_frames = []
        self.stream       = None
        self.last_ctrl         = 0.0
        self.last_ctrl_v       = 0.0
        self.last_cmd          = 0.0
        self.last_alt          = 0.0
        self._ctrl_held        = False
        self._cmd_held         = False
        self._alt_held           = False
        self._pending_screenshot = None  # @path to attach to next Claude prompt
        self._screenshot_busy    = False  # guard against chord re-firing while capture runs
        self._muted              = False  # mute: double-tap hotkeys still work but no auto-listen
        self._claude_busy        = False  # True while _send_to_claude is running
        self._input_queue        = []     # (text, img_path) queued while claude is responding
        self._queue_lock         = threading.Lock()
        self._recording_for_claude = False
        self._agent_mode           = False
        self.frontmost_app     = ""
        self._overlay          = VoiceOverlay(position=self._cfg["overlay_pos"])
        self._overlay._app     = self
        self._model_lock    = threading.Lock()
        self._log           = load_log()
        self._vad           = webrtcvad.Vad(VAD_AGGRESSIVENESS)
        self._speech_seen   = False  # becomes True once VAD detects first speech
        self._last_speech   = 0.0   # timestamp of last frame with speech
        self._silence_timer = None
        self._live_t        = None  # LiveTranscriber instance (Claude mode)

        # Permission-wait tracking
        self._permission_alerted = False

        # Wake word
        self._wake_listener = WakeWordListener(on_triggered=self._on_wake_word)

        # Pomodoro
        self._pomo_end       = 0.0   # epoch when timer expires
        self._pomo_title     = ""
        self._pomo_timer      = None
        self._pomo_warned     = False
        self._signal_mtime    = 0.0
        self._pomo_started_at = 0.0
        self._pomo_ended_at   = 0.0

        # Focus guard — resets per session, threshold = duration × FOCUS_GUARD_MULTIPLIER
        self._focus_accumulated = 0.0
        self._focus_threshold   = 0
        self._focus_fired       = False
        self._focus_session_id  = ""     # session that owns current focus block

        # Status
        self.status_item = rumps.MenuItem("Status: Loading model...")

        # Recent transcripts submenu (last 5)
        self.recent_menu = rumps.MenuItem("Recent Transcripts")
        self.recent_items = []
        for i in range(RECENT_COUNT):
            item = rumps.MenuItem(f"  —", callback=self._copy_recent)
            self.recent_items.append(item)
            self.recent_menu.add(item)
        self.recent_menu.add(None)
        self.recent_menu.add(rumps.MenuItem("Open Log File", callback=self._open_log))
        self._refresh_recent_menu()

        # Model switcher
        self.model_items = {}
        model_menu = rumps.MenuItem("Model")
        for m in MODELS:
            item = rumps.MenuItem(m, callback=self._switch_model)
            item.state = (m == model_name)
            model_menu.add(item)
            self.model_items[m] = item

        # Voice Claude session menu
        self.voice_session_item = rumps.MenuItem("🤖 Voice Session: none")
        voice_menu = rumps.MenuItem("Voice Claude")
        voice_menu.add(self.voice_session_item)
        voice_menu.add(None)
        self._agent_mode_item = rumps.MenuItem("  Computer Use Agent", callback=self._toggle_agent_mode)
        self._agent_mode_item.state = False
        voice_menu.add(self._agent_mode_item)
        voice_menu.add(None)
        voice_menu.add(rumps.MenuItem("  New session", callback=self._new_voice_session))
        self._refresh_voice_session_item()

        # Pomodoro menu — pre-create one slot per possible preset value
        self.pomo_status_item = rumps.MenuItem("🍅 No timer")
        pomo_menu = rumps.MenuItem("Pomodoro")
        # Up to 3 recent session name slots (pre-created, updated by _refresh_session_slots)
        self._session_slots = [rumps.MenuItem("") for _ in range(3)]
        for slot in self._session_slots:
            pomo_menu.add(slot)
        pomo_menu.add(self.pomo_status_item)
        pomo_menu.add(None)
        self._refresh_session_slots()
        self._pomo_preset_slots = []
        for mins in POMO_PRESET_OPTIONS:
            active = mins in self._cfg["pomo_presets"]
            item   = rumps.MenuItem(f"  Start {mins} min", callback=self._pomo_start_manual)
            item._pomo_minutes = mins
            item._pomo_active  = active
            item.state         = active  # checkmark = active preset
            pomo_menu.add(item)
            self._pomo_preset_slots.append(item)
        pomo_menu.add(None)
        pomo_menu.add(rumps.MenuItem("  Stop timer", callback=self._pomo_stop_manual))
        self._pomo_menu = pomo_menu

        # Settings menu
        settings_menu = rumps.MenuItem("Settings")

        # Silence threshold
        silence_sub = rumps.MenuItem("  Silence threshold")
        self._silence_items = {}
        for s in SILENCE_OPTIONS:
            label = f"  {s}s"
            item = rumps.MenuItem(label, callback=self._set_silence)
            item._silence_val = s
            item.state = (s == self._cfg["silence"])
            silence_sub.add(item)
            self._silence_items[s] = item
        settings_menu.add(silence_sub)
        settings_menu.add(None)

        # Overlay position
        pos_sub = rumps.MenuItem("  Overlay position")
        self._pos_items = {}
        for p in OVERLAY_POSITIONS:
            item = rumps.MenuItem(f"  {p}", callback=self._set_overlay_pos)
            item._pos_val = p
            item.state = (p == self._cfg["overlay_pos"])
            pos_sub.add(item)
            self._pos_items[p] = item
        settings_menu.add(pos_sub)
        settings_menu.add(None)

        # Pomodoro presets (multi-select checkmarks)
        pomo_preset_sub = rumps.MenuItem("  Pomodoro presets")
        self._pomo_preset_cfg_items = {}
        for mins in POMO_PRESET_OPTIONS:
            item = rumps.MenuItem(f"  {mins} min", callback=self._toggle_pomo_preset)
            item._preset_mins = mins
            item.state = (mins in self._cfg["pomo_presets"])
            pomo_preset_sub.add(item)
            self._pomo_preset_cfg_items[mins] = item
        settings_menu.add(pomo_preset_sub)
        settings_menu.add(None)

        # Wake word toggle
        self._wake_item = rumps.MenuItem("  Wake word: \"Hey Claude\"", callback=self._toggle_wake_word)
        self._wake_item.state = self._cfg["wake_word"]
        settings_menu.add(self._wake_item)

        # TTS toggle
        self._tts_item = rumps.MenuItem("  Voice reply (TTS)", callback=self._toggle_tts)
        self._tts_item.state = self._cfg["tts"]
        settings_menu.add(self._tts_item)

        # TTS voice picker
        tts_voice_sub = rumps.MenuItem("  TTS voice")
        self._tts_voice_items = {}
        for v in TTS_VOICES:
            item = rumps.MenuItem(f"  {v}", callback=self._set_tts_voice)
            item._tts_voice_val = v
            item.state = (v == self._cfg["tts_voice"])
            tts_voice_sub.add(item)
            self._tts_voice_items[v] = item
        settings_menu.add(tts_voice_sub)

        # Auto-screenshot toggle
        self._auto_screenshot_item = rumps.MenuItem("  Auto-screenshot with voice", callback=self._toggle_auto_screenshot)
        self._auto_screenshot_item.state = self._cfg["auto_screenshot"]
        settings_menu.add(self._auto_screenshot_item)

        # Permission-alert toggle (sound + overlay bubble when Claude needs permission)
        self._perm_alert_item = rumps.MenuItem("  Permission alerts", callback=self._toggle_permission_alert)
        self._perm_alert_item.state = self._cfg["permission_alert"]
        settings_menu.add(self._perm_alert_item)
        settings_menu.add(None)

        # Claude CLI settings (writes to ~/.claude/settings.json)
        self._tool_search_item = rumps.MenuItem("  Lazy-load MCP tools", callback=self._toggle_tool_search)
        self._tool_search_item.state = _get_claude_setting("ENABLE_TOOL_SEARCH", "true")
        settings_menu.add(self._tool_search_item)

        self._autoupdate_item = rumps.MenuItem("  Disable auto-updater", callback=self._toggle_autoupdater)
        self._autoupdate_item.state = _get_claude_setting("DISABLE_AUTOUPDATER", "1")
        settings_menu.add(self._autoupdate_item)

        settings_menu.add(None)
        settings_menu.add(rumps.MenuItem("  ⏻ Stop & disable auto-restart",
                                         callback=self._stop_and_disable))

        # Focus guard status + reset in Pomodoro menu
        self._focus_status_item = rumps.MenuItem("🧠 Focus: 0 sessions")
        self._focus_reset_item  = rumps.MenuItem("  Reset focus guard", callback=self._reset_focus_guard)
        pomo_menu.add(None)
        pomo_menu.add(self._focus_status_item)
        pomo_menu.add(self._focus_reset_item)

        self.menu = [
            self.status_item,
            None,
            self.recent_menu,
            None,
            model_menu,
            None,
            voice_menu,
            None,
            pomo_menu,
            None,
            settings_menu,
            None,
        ]

        threading.Thread(target=self._load_model, args=(model_name,), daemon=True).start()
        self._ensure_accessibility()
        self._start_key_listener()
        threading.Thread(target=self._signal_poller, daemon=True).start()
        threading.Thread(target=self._kbd_watchdog, daemon=True).start()
        if self._cfg["wake_word"]:
            self._wake_listener.start()
        # Sync bar button icons to initial settings state
        threading.Timer(1.0, self._sync_bar_buttons).start()

    def _stop_and_disable(self, _):
        """Stop the menubar and keep it stopped. Unloads the launchd agent so
        KeepAlive can't respawn it, then quits. Bring it back with
        voice-menubar-start.sh (or `launchctl bootstrap`)."""
        try:
            subprocess.Popen(["/bin/bash", str(STOP_SCRIPT)])
        except Exception as e:
            print(f"[stop] failed to run {STOP_SCRIPT}: {e}", flush=True)
        rumps.quit_application()

    # ── Keyboard listener lifecycle + self-healing ─────────────────────────────

    def _ensure_accessibility(self):
        """Register THIS binary with TCC and prompt for Accessibility if it isn't
        trusted yet. Without the grant the global hotkey tap silently receives no
        keys. Prompting from the app (not the CLI) puts the *correct* binary —
        the framework Python.app that launchd runs — into the Accessibility list."""
        try:
            from HIServices import AXIsProcessTrustedWithOptions, kAXTrustedCheckOptionPrompt
            trusted = AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
            if not trusted:
                print("[hotkey] NOT Accessibility-trusted. A prompt was raised and this "
                      "binary was added to System Settings → Privacy & Security → "
                      "Accessibility — toggle it ON and hotkeys start working (no restart).",
                      flush=True)
            return bool(trusted)
        except Exception as e:
            print(f"[hotkey] accessibility check failed: {e}", flush=True)
            return False

    def _kbd_cb(self, fn, key):
        """Run a hotkey callback, swallowing+logging exceptions so a raising
        callback can never make pynput's emitter tear down the whole listener."""
        try:
            fn(key)
        except Exception:
            import traceback
            print(f"[hotkey] {getattr(fn, '__name__', '?')} raised:\n{traceback.format_exc()}", flush=True)

    def _start_key_listener(self):
        self.listener = keyboard.Listener(
            on_press=lambda k: self._kbd_cb(self._on_press, k),
            on_release=lambda k: self._kbd_cb(self._on_release, k),
        )
        self.listener.start()

    def _kbd_watchdog(self):
        """Backstop for the global hotkey listener: re-enable a tap that macOS
        disabled, rebuild the listener if its thread dies, and rebuild once if
        Accessibility is granted after startup. Logs only on state change."""
        prev = None
        while True:
            time.sleep(3)
            lis = getattr(self, "listener", None)
            if lis is None:
                continue
            alive   = lis.is_alive()
            running = getattr(lis, "running", False)
            tap     = getattr(lis, "_reenable_tap", None)
            count   = getattr(lis, "_tap_event_count", 0)
            enabled = None
            try:
                from Quartz import CGEventTapIsEnabled, CGEventTapEnable
                if tap is not None:
                    enabled = bool(CGEventTapIsEnabled(tap))
                    if not enabled:
                        CGEventTapEnable(tap, True)
            except Exception:
                pass
            trusted = None
            try:
                from HIServices import AXIsProcessTrusted
                trusted = bool(AXIsProcessTrusted())
            except Exception:
                pass

            state = (alive, running, enabled, trusted)
            if state != prev:
                print(f"[hotkey] alive={alive} running={running} tap_enabled={enabled} "
                      f"trusted={trusted} events={count}", flush=True)
                prev = state

            # Accessibility granted after the listener was built untrusted:
            # rebuild so it creates a fresh, working tap under the new permission.
            if trusted and getattr(lis, "IS_TRUSTED", False) is False:
                print("[hotkey] accessibility granted → rebuilding listener", flush=True)
                try:
                    lis.stop()
                except Exception:
                    pass
                self._start_key_listener()
                prev = None
                continue

            if (not alive) or (not running):
                print("[hotkey] listener not running → rebuilding", flush=True)
                try:
                    lis.stop()
                except Exception:
                    pass
                self._start_key_listener()
                prev = None

    # ── Session slots ────────────────────────────────────────────────────────

    def _refresh_session_slots(self):
        """Show up to 3 most recent active sessions from contracts dir."""
        contracts_dir = CLAUDE_HOME / "session-contracts"
        sessions = []
        if contracts_dir.exists():
            files = sorted(contracts_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for f in files[:3]:
                try:
                    c = json.loads(f.read_text())
                    if c.get("_skipped"):
                        continue
                    title  = c.get("session_title", "untitled")
                    effort = c.get("effort", "normal")
                    icon   = {"quick": "⚡", "deep": "🔬"}.get(effort, "📋")
                    sessions.append(f"{icon} {title}")
                except Exception:
                    continue
        for i, slot in enumerate(self._session_slots):
            slot.title = sessions[i] if i < len(sessions) else ""

    # ── Recent transcripts ───────────────────────────────────────────────────

    def _refresh_recent_menu(self):
        """Update the last-5 menu items from the log."""
        recent = list(self._log)[-RECENT_COUNT:]
        recent.reverse()  # newest first
        for i, item in enumerate(self.recent_items):
            if i < len(recent):
                entry = recent[i]
                ts    = entry["ts"][11:16]  # HH:MM
                text  = entry["text"]
                label = f"  [{ts}] {text[:50]}{'…' if len(text) > 50 else ''}"
                item.title = label
                item._full_text = entry["text"]  # stash for copy-on-click
            else:
                item.title = "  —"
                item._full_text = ""

    def _copy_recent(self, sender):
        text = getattr(sender, "_full_text", "")
        if text:
            pyperclip.copy(text)
            self.status_item.title = "Status: Copied to clipboard"
            threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _open_log(self, _):
        import subprocess
        subprocess.Popen(["open", str(LOG_PATH)])

    # ── Model loading ────────────────────────────────────────────────────────

    def _load_model(self, name: str):
        self.title = ICON_LOADING
        self.status_item.title = f"Status: Loading {name}..."
        with self._model_lock:
            self.model = whisper.load_model(name, device="cpu")
            self.model_name = name
        self.status_item.title = "Status: Ready"
        self.title = ICON_IDLE

    def _switch_model(self, sender):
        if sender.title == self.model_name and self.model is not None:
            return
        for m, item in self.model_items.items():
            item.state = (m == sender.title)
        threading.Thread(target=self._load_model, args=(sender.title,), daemon=True).start()

    # ── Hotkey ───────────────────────────────────────────────────────────────

    def _reset_modifiers(self):
        self._ctrl_held = False
        self._cmd_held  = False
        self._alt_held  = False

    def _on_release(self, key):
        if key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            self._ctrl_held = False
        elif key in (keyboard.Key.cmd_l, keyboard.Key.cmd_r):
            self._cmd_held = False
        elif key in (keyboard.Key.alt_l, keyboard.Key.alt_r):
            self._alt_held = False

    def _on_press(self, key):
        now = time.time()
        # If there's been a long gap since the last key event, a menu interaction
        # likely swallowed the release events — clear stale modifier state.
        if now - getattr(self, "_last_key_ts", 0) > 1.0:
            self._reset_modifiers()
        self._last_key_ts = now

        # Option+Ctrl chord — guard prevents re-firing while capture is in progress
        if not self._screenshot_busy:
            if key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl_r) and self._alt_held:
                self._screenshot_busy = True
                threading.Thread(target=self._capture_screenshot, daemon=True).start()
                return
            if key in (keyboard.Key.alt_l, keyboard.Key.alt_r) and self._ctrl_held:
                self._screenshot_busy = True
                threading.Thread(target=self._capture_screenshot, daemon=True).start()
                return

        if key in (keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            self._ctrl_held = True
            is_double = (now - self.last_ctrl) < DOUBLE_TAP_WINDOW
            self.last_ctrl = now
            if not is_double:
                return
            if not self.recording:
                self._recording_for_claude = False
                self._start_recording()
            else:
                self._stop_recording()

        elif key in (keyboard.Key.cmd_l, keyboard.Key.cmd_r):
            self._cmd_held = True
            is_double = (now - self.last_cmd) < DOUBLE_TAP_WINDOW
            self.last_cmd = now
            if not is_double:
                return
            if not self.recording:
                self._recording_for_claude = True
                self._start_recording()
            else:
                self._stop_recording()

        elif self._ctrl_held and key == keyboard.KeyCode.from_char('v'):
            is_double = (now - self.last_ctrl_v) < DOUBLE_TAP_WINDOW
            self.last_ctrl_v = now
            if not is_double:
                return
            threading.Thread(target=self._paste_clipboard_image, daemon=True).start()

        elif key in (keyboard.Key.alt_l, keyboard.Key.alt_r):
            self._alt_held = True

    # ── Recording ────────────────────────────────────────────────────────────

    def _audio_callback(self, indata, frame_count, time_info, status):
        if not self.recording:
            return
        self.audio_frames.append(indata.copy())

        # Convert float32 → 16-bit PCM for VAD
        pcm = (indata[:, 0] * 32767).astype(np.int16).tobytes()
        # Feed complete 30ms frames to VAD
        for i in range(0, len(pcm) - VAD_FRAME_BYTES + 1, VAD_FRAME_BYTES):
            frame = pcm[i:i + VAD_FRAME_BYTES]
            try:
                if self._vad.is_speech(frame, SAMPLE_RATE):
                    self._speech_seen = True
                    self._last_speech = time.time()
            except Exception:
                pass

    def _on_wake_word(self):
        """Wake word detected — start Claude recording hands-free."""
        if self.recording:
            return
        self._recording_for_claude = True
        self._start_recording()

    def _toggle_wake_word(self, sender):
        enabled = not self._cfg["wake_word"]
        self._cfg["wake_word"] = enabled
        save_settings(self._cfg)
        self._wake_item.state = enabled
        if enabled:
            self._wake_listener.start()
            self.status_item.title = "Status: Wake word ON — say \"Hey Claude\""
        else:
            self._wake_listener.stop()
            self.status_item.title = "Status: Wake word OFF"
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _toggle_tts(self, sender):
        enabled = not self._cfg["tts"]
        self._cfg["tts"] = enabled
        save_settings(self._cfg)
        self._tts_item.state = enabled
        label = "ON — Claude will speak responses" if enabled else "OFF"
        self.status_item.title = f"Status: Voice reply {label}"
        if enabled:
            speak("Voice reply enabled.", voice=self._cfg["tts_voice"])
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _set_tts_voice(self, sender):
        voice = sender._tts_voice_val
        self._cfg["tts_voice"] = voice
        save_settings(self._cfg)
        for v, item in self._tts_voice_items.items():
            item.state = (v == voice)
        self.status_item.title = f"Status: TTS voice → {voice}"
        speak(f"Hi, I'm {voice.split('(')[0].strip()}. I'll be your voice.", voice=voice)
        threading.Timer(3.0, lambda: self._reset_idle("Ready")).start()

    def _sync_bar_buttons(self):
        """Update mute/TTS button titles to reflect current state (must run on main thread)."""
        def _fn():
            self._overlay._mute_btn.setTitle_("🔕" if self._muted else "🎙")
            self._overlay._tts_bar_btn.setTitle_("🔊" if self._cfg.get("tts") else "🔈")
        self._overlay._dispatch(_fn)

    def _drain_input_queue(self):
        """If inputs were queued while Claude was busy, merge and send as one prompt."""
        with self._queue_lock:
            if not self._input_queue:
                return
            items = list(self._input_queue)
            self._input_queue.clear()
        # Merge all queued texts; use the last screenshot if any
        merged_text = " ".join(t for t, _ in items)
        img_path = next((p for _, p in reversed(items) if p), "")
        threading.Thread(target=self._send_to_claude, args=(merged_text, img_path), daemon=True).start()

    def _toggle_mute_bar(self):
        self._muted = not self._muted
        if self._muted:
            self._wake_listener.pause()
        else:
            if self._cfg.get("wake_word"):
                self._wake_listener.resume()
        self._sync_bar_buttons()
        label = "Wake word muted" if self._muted else "Ready"
        self.status_item.title = f"Status: {label}"

    def _toggle_tts_bar(self):
        enabled = not self._cfg["tts"]
        self._cfg["tts"] = enabled
        save_settings(self._cfg)
        self._tts_item.state = enabled
        self._sync_bar_buttons()
        if enabled:
            speak("Voice reply enabled.", voice=self._cfg["tts_voice"])
        label = "ON" if enabled else "OFF"
        self.status_item.title = f"Status: Voice reply {label}"

    def _toggle_auto_screenshot(self, sender):
        enabled = not self._cfg["auto_screenshot"]
        self._cfg["auto_screenshot"] = enabled
        save_settings(self._cfg)
        self._auto_screenshot_item.state = enabled
        label = "ON — screen captured with every voice prompt" if enabled else "OFF"
        self.status_item.title = f"Status: Auto-screenshot {label}"
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _toggle_permission_alert(self, sender):
        enabled = not self._cfg["permission_alert"]
        self._cfg["permission_alert"] = enabled
        save_settings(self._cfg)
        self._perm_alert_item.state = enabled
        if not enabled:
            self._overlay.clear_permission_alert()
        self.status_item.title = f"Status: Permission alerts {'ON' if enabled else 'OFF'}"
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _toggle_tool_search(self, sender):
        enabled = _toggle_claude_setting("ENABLE_TOOL_SEARCH", "true")
        self._tool_search_item.state = enabled
        self.status_item.title = f"Status: Lazy-load MCP {'ON' if enabled else 'OFF'} — restart Claude to apply"
        threading.Timer(3.0, lambda: self._reset_idle("Ready")).start()

    def _toggle_autoupdater(self, sender):
        enabled = _toggle_claude_setting("DISABLE_AUTOUPDATER", "1")
        self._autoupdate_item.state = enabled
        self.status_item.title = f"Status: Auto-updater {'disabled' if enabled else 'enabled'} — restart Claude to apply"
        threading.Timer(3.0, lambda: self._reset_idle("Ready")).start()

    def _start_recording(self):
        # Pause wake listener so its AVAudioEngine tap doesn't conflict
        self._wake_listener.pause()
        result = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to name of first process whose frontmost is true'],
            capture_output=True, text=True,
        )
        self.frontmost_app = result.stdout.strip()
        self.recording = True
        self.title = ICON_CLAUDE_REC if self._recording_for_claude else ICON_RECORDING
        self.status_item.title = "Status: Recording for Claude..." if self._recording_for_claude else "Status: Recording..."
        play_sound(SOUND_START)

        if self._recording_for_claude:
            self._overlay.show_listening()
            self._live_t = LiveTranscriber(
                on_partial=self._overlay.update_partial,
                on_final=self._on_live_final,
                on_stop=self._on_live_stopped,
                silence=self._cfg["silence"],
            )
            self._live_t.start()
        else:
            if self.model is None:
                rumps.notification("Voice Input", "", "Model still loading, please wait.")
                self.recording = False
                self.title = ICON_IDLE
                return
            self.audio_frames = []
            self._speech_seen = False
            self._last_speech = 0.0
            self.stream = sd.InputStream(
                samplerate=SAMPLE_RATE, channels=1,
                dtype="float32", callback=self._audio_callback,
            )
            self.stream.start()
            self._silence_timer = threading.Timer(1.0, self._silence_watchdog)
            self._silence_timer.daemon = True
            self._silence_timer.start()

    def _silence_watchdog(self):
        if not self.recording:
            return
        if self._speech_seen and time.time() - self._last_speech >= TRAILING_SILENCE:
            self._stop_recording()
        else:
            self._silence_timer = threading.Timer(0.2, self._silence_watchdog)
            self._silence_timer.daemon = True
            self._silence_timer.start()

    def _stop_recording(self):
        self.recording = False
        if self._recording_for_claude:
            if self._live_t:
                self._live_t.stop()   # triggers on_final → on_stop
            return
        # Whisper paste mode
        if self._silence_timer:
            self._silence_timer.cancel()
            self._silence_timer = None
        play_sound(SOUND_STOP)
        if self.stream:
            self.stream.stop()
            self.stream.close()
            self.stream = None
        self.title = ICON_PROCESSING
        self.status_item.title = "Status: Transcribing..."
        threading.Thread(target=self._transcribe_and_paste, daemon=True).start()

    def _on_live_final(self, text: str):
        """SFSpeechRecognizer delivered final text."""
        self._live_final_text = text
        img_path = self._pending_screenshot or ""
        self._overlay.finalize_user(text, img_path=img_path)
        self.title = ICON_PROCESSING
        self.status_item.title = "Status: Asking Claude..."

    def _on_live_stopped(self):
        """AVAudioEngine fully stopped — queue if Claude is busy, else send immediately."""
        # Auto-silence stop never goes through _stop_recording, so clear the flag
        # here or wake word / hotkeys / 📸 auto-record stay disabled afterwards.
        self.recording = False
        play_sound(SOUND_STOP)
        text = getattr(self, "_live_final_text", "")
        if not text.strip():
            self._reset_idle("No speech detected.")
            self._wake_listener.resume()
            return
        append_transcript(self._log, text, "live")
        self._refresh_recent_menu()
        img_path = self._pending_screenshot or ""
        self._pending_screenshot = None
        with self._queue_lock:
            if self._claude_busy:
                self._input_queue.append((text, img_path))
                self._overlay.show(f"⏳ Queued: {text[:60]}{'…' if len(text) > 60 else ''}")
                self._reset_idle("Queued — waiting for Claude")
                self._wake_listener.resume()
                return
        threading.Thread(target=self._send_to_claude, args=(text, img_path), daemon=True).start()

    # ── Transcription + paste ────────────────────────────────────────────────

    def _transcribe_and_paste(self):
        if not self.audio_frames:
            self._reset_idle("No audio captured.")
            return
        audio = np.concatenate(self.audio_frames, axis=0).flatten()
        self.audio_frames = []
        if len(audio) < SAMPLE_RATE:
            self._reset_idle("Too short.")
            return

        # This thread is only ever spawned from Whisper paste mode — don't
        # re-read the live _recording_for_claude flag here: a double-Cmd tap
        # during transcription would hijack the dictation into Claude mode.
        with self._model_lock:
            result = self.model.transcribe(
                audio, fp16=False, language="en",
                initial_prompt="Use proper punctuation, capitalization, and formatting.",
            )

        text = result["text"].strip()
        if not text:
            self._reset_idle("No speech detected.")
            return

        # Log + update menu
        append_transcript(self._log, text, self.model_name)
        self._refresh_recent_menu()

        self._paste_text(text)

        self._reset_idle("Ready")
        self._wake_listener.resume()

    def _capture_full_screen(self):
        """Silently capture the entire screen and set it as the pending screenshot."""
        out = self._next_image_path()
        # -x = no sound, no interactive selection = full screen
        result = subprocess.run(
            ["/usr/sbin/screencapture", "-x", str(out)],
            capture_output=True,
        )
        if out.exists() and out.stat().st_size > 0:
            self._pending_screenshot = str(out)
            play_sound(SOUND_SCREENSHOT)
            self.status_item.title = "Status: Screen captured — speak your prompt"
        else:
            self.status_item.title = "Status: Screen capture failed"
            threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _capture_interactive_for_claude(self):
        """📸 button — interactive region select, then auto-starts voice recording."""
        out = self._next_image_path()
        self.status_item.title = "Status: Select region…"
        self._overlay.temp_hide(sync=True)   # sync: overlay gone before crosshair appears
        time.sleep(0.1)
        subprocess.run(["/usr/sbin/screencapture", "-i", "-x", str(out)], capture_output=True)
        self._overlay.temp_show()
        if not out.exists() or out.stat().st_size == 0:
            self._reset_idle("Screenshot cancelled.")
            return
        self._pending_screenshot = str(out)
        play_sound(SOUND_SCREENSHOT)
        self.status_item.title = "Status: Region captured — keep talking or speak now"
        if not self.recording:
            self._recording_for_claude = True
            # screencapture -i holds the audio session briefly; release before mic init.
            # _start_recording must run on the main thread (SFSpeechRecognizer requirement).
            time.sleep(0.5)
            self._overlay._dispatch(self._start_recording)

    def _paste_text(self, text: str):
        """Paste text into the previously focused window."""
        pyperclip.copy(text)
        app = getattr(self, "frontmost_app", "")
        if app:
            subprocess.run(
                ["osascript", "-e", f'tell application "System Events" to set frontmost of first process whose name is "{app}" to true'],
                capture_output=True,
            )
            time.sleep(0.15)
        subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to keystroke "v" using command down'],
            capture_output=True,
        )

    def _capture_screenshot(self):
        """Option+Ctrl — region screenshot → save to session folder → paste @path."""
        # Pause wake listener — screencapture takes mic/audio exclusively and crashes the tap
        self._wake_listener.pause()
        result = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to name of first process whose frontmost is true'],
            capture_output=True, text=True,
        )
        active_app = result.stdout.strip()

        # Raise the target window to front so screencapture freezes the screen with it visible.
        # set frontmost is async — poll until confirmed or bail after 0.5s.
        if active_app:
            subprocess.run(
                ["osascript", "-e",
                 f'tell application "System Events" to set frontmost of first process whose name is "{active_app}" to true'],
                capture_output=True,
            )
            deadline = time.time() + 0.5
            while time.time() < deadline:
                time.sleep(0.05)
                check = subprocess.run(
                    ["osascript", "-e",
                     'tell application "System Events" to name of first process whose frontmost is true'],
                    capture_output=True, text=True,
                )
                if check.stdout.strip() == active_app:
                    break

        out = self._next_image_path()
        self.status_item.title = "Status: Select region…"

        overlay_was_visible = self._overlay._visible
        if overlay_was_visible:
            self._overlay.temp_hide(sync=True)
            time.sleep(0.1)

        subprocess.run(
            ["/usr/sbin/screencapture", "-i", "-x", str(out)],
            capture_output=True,
        )

        if overlay_was_visible:
            self._overlay.temp_show()
        self._screenshot_busy = False

        if not out.exists() or out.stat().st_size == 0:
            self._reset_idle("Screenshot cancelled.")
            self._wake_listener.resume()
            return

        play_sound(SOUND_SCREENSHOT)

        if self.recording and self._recording_for_claude:
            self._pending_screenshot = str(out)
            self.status_item.title = f"Status: Screenshot ready — speak your prompt"
        else:
            ref = f"@{out}"
            subprocess.run(["pbcopy"], input=ref.encode(), check=True)
            self.status_item.title = f"Status: {out.name} → pasting…"
            time.sleep(0.3)
            if active_app:
                subprocess.run(
                    ["osascript", "-e",
                     f'tell application "System Events" to set frontmost of first process whose name is "{active_app}" to true'],
                    capture_output=True,
                )
                time.sleep(0.25)
            subprocess.run(
                ["osascript", "-e",
                 'tell application "System Events" to keystroke "v" using command down'],
                capture_output=True,
            )
            self._reset_idle("Ready")
        self._wake_listener.resume()

    def _refresh_voice_session_item(self):
        if VOICE_SESSION_FILE.exists():
            sid = VOICE_SESSION_FILE.read_text().strip()
            # Try to show the human-readable session title from the contract
            contract_path = CLAUDE_HOME / "session-contracts" / f"{sid}.json"
            title = ""
            if contract_path.exists():
                try:
                    c = json.loads(contract_path.read_text())
                    title = c.get("session_title", "")
                except Exception:
                    pass
            label = title[:32] if title else sid[:8] + "…"
            self.voice_session_item.title = f"🤖 {label}"
        else:
            self.voice_session_item.title = "🤖 Voice Session: none"

    def _new_voice_session(self, _=None):
        VOICE_SESSION_FILE.unlink(missing_ok=True)
        self._refresh_voice_session_item()
        self.status_item.title = "Status: Voice session reset"
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _toggle_agent_mode(self, sender):
        self._agent_mode = not self._agent_mode
        sender.state = self._agent_mode
        # Menu interaction drops key-release events — reset stale modifier state
        self._reset_modifiers()
        label = "ON — speak a goal" if self._agent_mode else "OFF"
        self.status_item.title = f"Status: Computer Use Agent {label}"
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    # ── Settings callbacks ───────────────────────────────────────────────────

    def _set_silence(self, sender):
        val = sender._silence_val
        self._cfg["silence"] = val
        save_settings(self._cfg)
        for s, item in self._silence_items.items():
            item.state = (s == val)
        self.status_item.title = f"Status: Silence → {val}s"
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _set_overlay_pos(self, sender):
        pos = sender._pos_val
        self._cfg["overlay_pos"] = pos
        save_settings(self._cfg)
        for p, item in self._pos_items.items():
            item.state = (p == pos)
        self._overlay.reposition(pos)
        self.status_item.title = f"Status: Overlay → {pos}"
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _toggle_pomo_preset(self, sender):
        mins    = sender._preset_mins
        presets = list(self._cfg["pomo_presets"])
        if mins in presets:
            if len(presets) == 1:
                return   # must keep at least one
            presets.remove(mins)
        else:
            presets.append(mins)
            presets.sort()
        sender.state = (mins in presets)
        self._cfg["pomo_presets"] = presets
        save_settings(self._cfg)
        self._rebuild_pomo_slots()

    def _rebuild_pomo_slots(self):
        """Sync checkmarks on Pomodoro start slots to current cfg["pomo_presets"]."""
        presets = self._cfg["pomo_presets"]
        for slot in self._pomo_preset_slots:
            active            = slot._pomo_minutes in presets
            slot._pomo_active = active
            slot.state        = active

    # ── Clipboard image ──────────────────────────────────────────────────────

    def _clipboard_image_for_voice(self) -> str:
        """Return @path prefix for any pending screenshot or clipboard image."""
        # Pending screenshot (Option+S taken during recording) takes priority
        if self._pending_screenshot:
            path = self._pending_screenshot
            self._pending_screenshot = None
            return f"@{path} "

        data, fmt = self._clipboard_image()
        if not data:
            return ""
        out = self._next_image_path()
        if fmt == "tiff":
            with tempfile.NamedTemporaryFile(suffix=".tiff", delete=False) as f:
                f.write(data)
                tmp = Path(f.name)
            subprocess.run(
                ["sips", "-s", "format", "png", str(tmp), "--out", str(out)],
                capture_output=True,
            )
            tmp.unlink(missing_ok=True)
        else:
            out.write_bytes(data)
        if out.exists() and out.stat().st_size > 0:
            return f"@{out} "
        return ""

    def _agent_session_name(self, goal: str) -> str:
        """Stable slug for the AgentFS session — reused across turns for the same goal."""
        import re
        slug = re.sub(r"[^a-z0-9]+", "-", goal.lower().strip())[:40].strip("-")
        return f"voice-{slug}" if slug else "voice-agent"

    def _agentfs_bin(self) -> str:
        import os
        for candidate in [
            os.path.expanduser("~/.cargo/bin/agentfs"),
            "/usr/local/bin/agentfs",
            "/opt/homebrew/bin/agentfs",
        ]:
            if os.path.exists(candidate):
                return candidate
        return "agentfs"

    def _ensure_agentfs_session(self, session_name: str):
        """Create the AgentFS session DB if it doesn't exist yet."""
        import os
        db = Path.home() / ".agentfs" / f"{session_name}.db"
        if not db.exists():
            subprocess.run(
                [self._agentfs_bin(), "init", session_name, "--base", str(Path.home())],
                capture_output=True, cwd=str(Path.home()),
            )

    def _agentfs_diff(self, session_name: str) -> str:
        """Return a short summary of what the agent changed."""
        try:
            result = subprocess.run(
                [self._agentfs_bin(), "diff", session_name],
                capture_output=True, text=True, timeout=10, cwd=str(Path.home()),
            )
            diff = result.stdout.strip()
            if not diff or "No changes" in diff:
                return ""
            # Trim to first 800 chars so overlay stays readable
            lines = diff.splitlines()
            summary = "\n".join(lines[:30])
            if len(lines) > 30:
                summary += f"\n… ({len(lines) - 30} more lines)"
            return f"\n\n---\n**Agent changed:**\n```\n{summary}\n```"
        except Exception:
            return ""

    _ART_INTENT_PHRASES = (
        "make art", "generate art", "turn into art", "convert to art",
        "algorithmic art", "particle art", "make it art", "art from this",
        "make this art", "generative art",
    )

    def _maybe_open_art(self, text: str) -> bool:
        """If the request looks like image-to-art, save clipboard image and open the artifact.
        Returns True if handled (caller should skip Claude call)."""
        low = text.lower()
        if not any(p in low for p in self._ART_INTENT_PHRASES):
            return False
        # Resolve image path — pending screenshot or clipboard
        if self._pending_screenshot:
            img_path = str(self._pending_screenshot)
            self._pending_screenshot = None
        else:
            data, fmt = self._clipboard_image()
            if not data:
                return False
            out = self._next_image_path()
            if fmt == "tiff":
                import tempfile
                with tempfile.NamedTemporaryFile(suffix=".tiff", delete=False) as f:
                    f.write(data)
                    tmp = Path(f.name)
                subprocess.run(
                    ["sips", "-s", "format", "png", str(tmp), "--out", str(out)],
                    capture_output=True,
                )
                tmp.unlink(missing_ok=True)
            else:
                out.write_bytes(data)
            if not out.exists() or out.stat().st_size == 0:
                return False
            img_path = str(out)

        art_html = CLAUDE_HOME / "skills" / "algorithmic-art" / "image-to-art.html"
        # Encode image as base64 data URI — avoids file:// CORS block in Chrome/Safari
        import base64, mimetypes
        mime = mimetypes.guess_type(img_path)[0] or "image/png"
        b64 = base64.b64encode(Path(img_path).read_bytes()).decode()
        data_uri = f"data:{mime};base64,{b64}"
        # Write a tiny one-shot HTML wrapper that embeds the data URI and redirects
        # to the artifact with it encoded in sessionStorage (avoids URL length limits)
        launcher = Path(img_path).parent / "art-launcher.html"
        launcher.write_text(f"""<!DOCTYPE html><html><body><script>
sessionStorage.setItem('artImg','{data_uri}');
location.href='file://{art_html}';
</script></body></html>""")
        url = f"file://{launcher}"
        subprocess.Popen(["open", url])
        self._overlay.stream_chunk(f"Opening art generator with your image…\n`{Path(img_path).name}`")
        play_sound(SOUND_STOP)
        self._reset_idle("Ready")
        self._wake_listener.resume()
        return True

    def _send_to_claude(self, text: str, img_path: str = ""):
        """Stream claude response, pushing text chunks to overlay as they arrive."""
        with self._queue_lock:
            self._claude_busy = True
        self.status_item.title = "Status: Asking Claude..."
        try:
            self._send_to_claude_inner(text, img_path)
        finally:
            # Any exception above must not leave the busy flag stuck True —
            # that soft-locks the app (every future prompt queues forever).
            with self._queue_lock:
                self._claude_busy = False
            self._drain_input_queue()

    def _send_to_claude_inner(self, text: str, img_path: str = ""):
        # Attach the explicit/queued image before the art-intent check so
        # "make this art" right after a region capture uses that screenshot.
        if img_path:
            self._pending_screenshot = img_path

        if self._maybe_open_art(text):
            return

        # Auto-screenshot: silently capture full screen before every voice prompt
        if self._cfg.get("auto_screenshot") and not img_path and not self._pending_screenshot:
            out = self._next_image_path()
            subprocess.run(["/usr/sbin/screencapture", "-x", str(out)], capture_output=True)
            if out.exists() and out.stat().st_size > 0:
                self._pending_screenshot = str(out)

        img_prefix = self._clipboard_image_for_voice()
        if self._agent_mode:
            # Include any attached screenshot so agent can see it
            prompt = f"{_AGENT_SYSTEM_PROMPT}{img_prefix}{text}"
        else:
            prompt = f"{img_prefix}{text}"

        claude_cmd = [
            "/opt/homebrew/bin/claude", "--print",
            "--output-format", "stream-json", "--verbose",
            "--dangerously-skip-permissions",
        ]
        model = _claude_model()
        if model:
            claude_cmd += ["--model", model]
        if VOICE_SESSION_FILE.exists():
            sid = VOICE_SESSION_FILE.read_text().strip()
            if sid:
                claude_cmd += ["--resume", sid]
        claude_cmd.append(prompt)

        # Wrap in AgentFS COW sandbox when agent mode is active
        if self._agent_mode:
            session_name = self._agent_session_name(text)
            self._ensure_agentfs_session(session_name)
            cmd = [self._agentfs_bin(), "run", "--session", session_name] + claude_cmd
        else:
            cmd = claude_cmd
            session_name = None

        accumulated = ""
        try:
            # stderr must not be an unread PIPE: claude --verbose can fill the
            # 64KB pipe buffer and deadlock the whole stream loop.
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                env=_build_claude_env(), cwd=str(Path.home()),
            )
            for raw in proc.stdout:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                t = obj.get("type")
                if t == "assistant":
                    msg = obj.get("message", {})
                    texts = [b["text"] for b in msg.get("content", []) if b.get("type") == "text"]
                    if texts:
                        accumulated = "\n\n".join(texts)
                        self._overlay.stream_chunk(accumulated, msg_key=msg.get("id"))
                elif t == "result":
                    is_error = obj.get("is_error", False)
                    errors   = obj.get("errors", [])
                    sid      = obj.get("session_id", "")

                    if is_error and errors:
                        # Session expired/not found — clear stale ID and retry once
                        stale_msg = errors[0]
                        if "No conversation found" in stale_msg and VOICE_SESSION_FILE.exists():
                            VOICE_SESSION_FILE.unlink()
                            self._refresh_voice_session_item()
                            # Retry without --resume: drop the --resume <sid> pair
                            clean_cmd = []
                            skip_next = False
                            for token in cmd:
                                if skip_next:
                                    skip_next = False
                                    continue
                                if token == "--resume":
                                    skip_next = True
                                    continue
                                clean_cmd.append(token)
                            proc2 = subprocess.Popen(
                                clean_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, env=_build_claude_env(), cwd=str(Path.home()),
                            )
                            for raw2 in proc2.stdout:
                                raw2 = raw2.strip()
                                if not raw2:
                                    continue
                                try:
                                    obj2 = json.loads(raw2)
                                except json.JSONDecodeError:
                                    continue
                                t2 = obj2.get("type")
                                if t2 == "assistant":
                                    msg2 = obj2.get("message", {})
                                    texts2 = [b["text"] for b in msg2.get("content", []) if b.get("type") == "text"]
                                    if texts2:
                                        accumulated = "\n\n".join(texts2)
                                        self._overlay.stream_chunk(accumulated, msg_key=msg2.get("id"))
                                elif t2 == "result":
                                    new_sid = obj2.get("session_id", "")
                                    if new_sid:
                                        VOICE_SESSION_FILE.write_text(new_sid)
                                        self._refresh_voice_session_item()
                                    if not accumulated:
                                        accumulated = obj2.get("result", "")
                                        if accumulated:
                                            self._overlay.stream_chunk(accumulated)
                            try:
                                proc2.wait(timeout=5)
                            except subprocess.TimeoutExpired:
                                proc2.kill()
                        else:
                            accumulated = stale_msg
                            self._overlay.stream_chunk(f"⚠️ {stale_msg}")
                    else:
                        if sid:
                            VOICE_SESSION_FILE.write_text(sid)
                            self._refresh_voice_session_item()
                        if not accumulated:
                            accumulated = obj.get("result", "")
                            if accumulated:
                                self._overlay.stream_chunk(accumulated)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        except Exception as e:
            self._overlay.stream_chunk(f"Error: {e}")

        # Show AgentFS diff in overlay after agent run
        if self._agent_mode and session_name:
            diff_summary = self._agentfs_diff(session_name)
            if diff_summary:
                self._overlay.stream_chunk(accumulated + diff_summary)

        if self._cfg.get("tts") and accumulated:
            speak(accumulated, voice=self._cfg.get("tts_voice", DEFAULT_TTS_VOICE))

        play_sound(SOUND_STOP)
        self._reset_idle("Ready")
        self._wake_listener.resume()

    # ── Pomodoro ─────────────────────────────────────────────────────────────

    def _pomo_start(self, minutes: int, title: str = ""):
        if self._pomo_timer:
            self._pomo_timer.cancel()
        now = time.time()
        self._pomo_started_at = now
        self._pomo_mins       = minutes
        self._pomo_end        = now + minutes * 60
        self._pomo_title  = title or f"{minutes} min session"
        self._pomo_warned = False
        self._pomo_tick()

    def _pomo_start_manual(self, sender):
        if not getattr(sender, "_pomo_active", True):
            return
        self._pomo_start(sender._pomo_minutes)

    def _pomo_stop_manual(self, _):
        if self._pomo_timer:
            self._pomo_timer.cancel()
            self._pomo_timer = None
        self._pomo_end = 0.0
        self.pomo_status_item.title = "🍅 No timer"
        self.title = ICON_IDLE
        POMODORO_STATE.unlink(missing_ok=True)

    def _accumulate_focus(self, elapsed_secs: float):
        self._focus_accumulated += elapsed_secs
        total_mins = int(self._focus_accumulated / 60)
        self._focus_status_item.title = f"🧠 Focus: {total_mins} min / {self._focus_threshold} min"
        if not self._focus_fired and self._focus_threshold > 0 and self._focus_accumulated >= self._focus_threshold * 60:
            self._focus_fired = True
            play_sound(SOUND_POMO)
            rumps.notification(
                "Focus Guard",
                f"{total_mins} min of focused work",
                "Time for a proper break — step away for 15+ minutes.",
                sound=False,
            )
            self._overlay.show(
                f"🧠 **Focus guard**\n\n{total_mins} minutes of focused work. "
                "Step away for at least 15 minutes."
            )

    def _reset_focus_guard(self, _=None):
        self._focus_accumulated = 0.0
        self._focus_threshold   = 0
        self._focus_fired       = False
        self._focus_status_item.title = "🧠 Focus: 0 min"
        self.status_item.title = "Status: Focus guard reset"
        threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()

    def _pomo_tick(self):
        remaining = self._pomo_end - time.time()

        if remaining <= 0:
            self.pomo_status_item.title = "🍅 No timer"
            self.title = ICON_IDLE
            POMODORO_STATE.unlink(missing_ok=True)
            play_sound(SOUND_POMO)
            rumps.notification(
                "Pomodoro",
                self._pomo_title,
                "Time's up — take a break.",
                sound=False,
            )
            self._pomo_timer    = None
            self._pomo_ended_at = time.time()
            pomo_mins = getattr(self, "_pomo_mins", 25)
            self._accumulate_focus(pomo_mins * 60)
            return

        mins = int(remaining // 60)
        secs = int(remaining % 60)

        # 5-min warning
        if not self._pomo_warned and remaining <= POMO_WARN_MIN * 60:
            self._pomo_warned = True
            play_sound(SOUND_POMO)
            rumps.notification(
                "Pomodoro",
                self._pomo_title,
                f"{POMO_WARN_MIN} minutes left.",
                sound=False,
            )

        self.pomo_status_item.title = f"🍅 {mins}:{secs:02d} remaining"
        # Show countdown in menu bar icon when not recording/processing
        if not self.recording and self.title not in (ICON_PROCESSING, ICON_LOADING):
            self.title = f"🍅 {mins}m"
        # Write live state so context-monitor.py can read it without waiting for a turn
        try:
            sid = ACTIVE_SID_FILE.read_text().strip() if ACTIVE_SID_FILE.exists() else ""
            POMODORO_STATE.write_text(json.dumps({
                "session_id": sid,
                "end_ts": self._pomo_end,
                "title": self._pomo_title,
            }))
        except Exception:
            pass
        self._pomo_timer = threading.Timer(1.0, self._pomo_tick)
        self._pomo_timer.daemon = True
        self._pomo_timer.start()

    def _signal_poller(self):
        """Check for signal files written by external scripts."""
        # Baseline mtimes at startup so stale signal files from before this
        # launch don't replay (phantom pomodoros / old briefs after a restart).
        def _mtime_or_zero(p):
            try:
                return p.stat().st_mtime
            except OSError:
                return 0.0
        self._signal_mtime      = _mtime_or_zero(POMODORO_SIGNAL)
        self._brief_mtime       = _mtime_or_zero(DAILY_BRIEF_SIGNAL)
        self._session_end_mtime = _mtime_or_zero(CLAUDE_HOME / "session-end-signal.json")
        self._perm_signal_mtime = 0.0
        while True:
            time.sleep(3)
            try:
                # Pomodoro signal
                if POMODORO_SIGNAL.exists():
                    mtime = POMODORO_SIGNAL.stat().st_mtime
                    if mtime > self._signal_mtime:
                        signal     = json.loads(POMODORO_SIGNAL.read_text())
                        self._signal_mtime = mtime
                        minutes    = int(signal.get("minutes", 50))
                        title      = signal.get("title", "")
                        session_id = signal.get("session_id", "")
                        if session_id and session_id != self._focus_session_id:
                            self._focus_session_id  = session_id
                            self._focus_accumulated = 0.0
                            self._focus_threshold   = minutes * FOCUS_GUARD_MULTIPLIER
                            self._focus_fired       = False
                            self._focus_status_item.title = f"🧠 Focus: 0 min / {self._focus_threshold} min"
                        self._refresh_session_slots()
                        self._pomo_start(minutes, title)
            except Exception:
                pass

            try:
                # Daily brief signal
                if DAILY_BRIEF_SIGNAL.exists():
                    mtime = DAILY_BRIEF_SIGNAL.stat().st_mtime
                    if mtime > self._brief_mtime:
                        signal = json.loads(DAILY_BRIEF_SIGNAL.read_text())
                        self._brief_mtime = mtime
                        content = signal.get("content", "")
                        if content:
                            play_sound(SOUND_START)
                            self._overlay.show(content)
            except Exception:
                pass

            try:
                # Session-end summary signal (written by session-replay.py Stop hook)
                session_end_signal = CLAUDE_HOME / "session-end-signal.json"
                if session_end_signal.exists():
                    mtime = session_end_signal.stat().st_mtime
                    if mtime > self._session_end_mtime:
                        signal = json.loads(session_end_signal.read_text())
                        self._session_end_mtime = mtime
                        content = signal.get("content", "")
                        voice_sid = VOICE_SESSION_FILE.read_text().strip() if VOICE_SESSION_FILE.exists() else ""
                        is_voice = voice_sid and signal.get("session_id") == voice_sid
                        if content and signal.get("type") == "session_end" and not is_voice:
                            play_sound(SOUND_STOP)
                            self._overlay.show(f"**Session complete**\n\n{content}")
            except Exception:
                pass

            try:
                # Ignore signals from the voice agent's own session — it runs with
                # --dangerously-skip-permissions so it never blocks on permission
                voice_sid = VOICE_SESSION_FILE.read_text().strip() if VOICE_SESSION_FILE.exists() else ""

                alert_on = self._cfg.get("permission_alert", True)
                # Primary: exact Notification-hook signal — real message, fires immediately
                if alert_on and PERMISSION_SIGNAL.exists():
                    mtime = PERMISSION_SIGNAL.stat().st_mtime
                    if mtime > self._perm_signal_mtime:
                        self._perm_signal_mtime = mtime
                        sig = json.loads(PERMISSION_SIGNAL.read_text())
                        is_voice_session = voice_sid and sig.get("session_id") == voice_sid
                        if not is_voice_session:
                            self._permission_alerted = True
                            play_sound(SOUND_START)
                            self._overlay.show_permission_alert(
                                sig.get("tool", ""),
                                sig.get("preview", ""),
                                session_title=sig.get("session_title", ""),
                                tty=sig.get("tty", ""),
                                message=sig.get("message", ""),
                                can_act=sig.get("is_permission", True),
                            )
                # Fallback: infer from a tool blocked longer than PERMISSION_WAIT_SECS
                elif alert_on and TOOL_RUNNING_SIGNAL.exists():
                    sig = json.loads(TOOL_RUNNING_SIGNAL.read_text())
                    age = time.time() - sig.get("ts", 0)
                    is_voice_session = voice_sid and sig.get("session_id") == voice_sid
                    if age >= PERMISSION_WAIT_SECS and not self._permission_alerted and not is_voice_session:
                        self._permission_alerted = True
                        play_sound(SOUND_START)
                        self._overlay.show_permission_alert(
                            sig.get("tool", "tool"),
                            sig.get("preview", ""),
                            session_title=sig.get("session_title", ""),
                            tty=sig.get("tty", ""),
                        )
                elif self._permission_alerted:
                    # Signal cleared (tool completed or action taken) — dismiss the alert
                    self._permission_alerted = False
                    self._perm_signal_mtime = 0.0
                    self._overlay.clear_permission_alert()
            except Exception:
                pass

    # ── Clipboard image paste ────────────────────────────────────────────────

    def _next_image_path(self) -> Path:
        d = current_images_dir()
        d.mkdir(parents=True, exist_ok=True)
        existing = list(d.glob("image_*.png"))
        nums = []
        for p in existing:
            try:
                nums.append(int(p.stem.split("_")[1]))
            except (IndexError, ValueError):
                pass
        n = (max(nums) + 1) if nums else 1
        return d / f"image_{n:03d}.png"

    def _clipboard_image(self):
        pb = NSPasteboard.generalPasteboard()
        for fmt, ext in _IMG_TYPES:
            data = pb.dataForType_(fmt)
            if data:
                return bytes(data), ext
        return None, None

    def _paste_clipboard_image(self):
        # Capture frontmost app before anything shifts focus
        result = subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to name of first process whose frontmost is true'],
            capture_output=True, text=True,
        )
        active_app = result.stdout.strip()

        data, fmt = self._clipboard_image()
        if not data:
            self.status_item.title = "Status: No image in clipboard"
            threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()
            return

        out = self._next_image_path()
        if fmt == "tiff":
            with tempfile.NamedTemporaryFile(suffix=".tiff", delete=False) as f:
                f.write(data)
                tmp = Path(f.name)
            subprocess.run(
                ["sips", "-s", "format", "png", str(tmp), "--out", str(out)],
                capture_output=True,
            )
            tmp.unlink(missing_ok=True)
        else:
            out.write_bytes(data)

        if not out.exists() or out.stat().st_size == 0:
            self.status_item.title = "Status: Image save failed"
            threading.Timer(2.0, lambda: self._reset_idle("Ready")).start()
            return

        ref = f"@{out}"
        subprocess.run(["pbcopy"], input=ref.encode(), check=True)
        play_sound(SOUND_IMAGE)
        self.status_item.title = f"Status: {out.name} → pasting…"

        if active_app:
            subprocess.run(
                ["osascript", "-e", f'tell application "System Events" to set frontmost of first process whose name is "{active_app}" to true'],
                capture_output=True,
            )
            time.sleep(0.15)
        subprocess.run(
            ["osascript", "-e",
             'tell application "System Events" to keystroke "v" using command down'],
            capture_output=True,
        )
        self._reset_idle("Ready")

    def _reset_idle(self, status: str):
        # Restore Pomodoro countdown in icon if a timer is still running
        if self._pomo_end > time.time():
            remaining = self._pomo_end - time.time()
            self.title = f"🍅 {int(remaining // 60)}m"
        else:
            self.title = ICON_IDLE
        self.status_item.title = f"Status: {status}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=DEFAULT_MODEL, choices=MODELS)
    args = parser.parse_args()
    VoiceApp(args.model).run()


if __name__ == "__main__":
    main()
