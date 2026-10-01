#!/usr/bin/env python3
"""
Claude Code Context Monitor
Real-time context usage monitoring with visual indicators and session analytics
"""
from claude_home import CLAUDE_HOME

import json
import subprocess
import sys
import os
import re
import time
from pathlib import Path

POMODORO_SIGNAL = CLAUDE_HOME / "pomodoro-signal.json"
POMODORO_STATE  = CLAUDE_HOME / "pomodoro-state.json"
CONTEXT_CACHE   = CLAUDE_HOME / "model-context-cache.json"

DEFAULT_CONTEXT_WINDOW = 200_000
FETCH_RETRY_SECONDS = 6 * 3600

# Known context windows for every current Claude model, keyed by id substring
# (checked longest-first so e.g. "opus-4-8" doesn't match under "opus-4"). Acts
# as a fast local fallback so the window is right even without an
# ANTHROPIC_API_KEY for the background Models API fetch below.
MODEL_CONTEXT_WINDOWS = {
    "fable-5": 1_000_000,
    "mythos-5": 1_000_000,
    "mythos-preview": 1_000_000,
    "opus-5": 1_000_000,
    "opus-4-8": 1_000_000,
    "opus-4-7": 1_000_000,
    "opus-4-6": 1_000_000,
    "opus-4-5": 200_000,
    "opus-4-1": 200_000,
    "opus-4-0": 200_000,
    "sonnet-5": 1_000_000,
    "sonnet-4-6": 1_000_000,
    "sonnet-4-5": 200_000,
    "sonnet-4-0": 200_000,
    "haiku-4-5": 200_000,
    "haiku-3": 200_000,
}


def _read_context_cache() -> dict:
    try:
        return json.loads(CONTEXT_CACHE.read_text())
    except Exception:
        return {}


def context_window_for(model_name: str, model_id: str = "") -> int:
    """Infer the model's context window. The id/display name usually carries a
    size hint (e.g. 'claude-fable-5[1m]'); otherwise fall back to a cached
    Models API lookup (fetched in the background — never blocks a render).
    A wrong (too-small) window over-reports usage, so the default is conservative."""
    m = f"{model_id} {model_name or ''}".lower()
    if "1m" in m or "1000k" in m:
        return 1_000_000
    if "500k" in m:
        return 500_000
    if "200k" in m:
        return 200_000

    for key in sorted(MODEL_CONTEXT_WINDOWS, key=len, reverse=True):
        if key in m:
            return MODEL_CONTEXT_WINDOWS[key]

    entry = _read_context_cache().get(model_id, {})
    if entry.get("max_input_tokens"):
        return entry["max_input_tokens"]

    # Cache miss — trigger one background fetch (throttled), use default now.
    if time.time() - entry.get("failed_at", 0) > FETCH_RETRY_SECONDS and model_id:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--fetch-window", model_id],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    return DEFAULT_CONTEXT_WINDOW


def fetch_window_to_cache(model_id: str) -> None:
    """Background mode: query the Models API for max_input_tokens and persist it.
    On failure, record a timestamp so renders don't respawn fetches for 6h."""
    import urllib.request

    api_id = re.sub(r"\[.*?\]$", "", model_id)  # claude-fable-5[1m] -> claude-fable-5
    entry = {"failed_at": time.time()}
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if api_key:
        try:
            req = urllib.request.Request(
                f"https://api.anthropic.com/v1/models/{api_id}",
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read())
            if data.get("max_input_tokens"):
                entry = {"max_input_tokens": data["max_input_tokens"], "fetched_at": time.time()}
        except Exception:
            pass
    cache = _read_context_cache()
    cache[model_id] = entry
    CONTEXT_CACHE.write_text(json.dumps(cache, indent=2))

def parse_context_from_transcript(transcript_path, context_window=DEFAULT_CONTEXT_WINDOW):
    """Parse context usage from transcript file."""
    if not transcript_path or not os.path.exists(transcript_path):
        return None
    
    try:
        with open(transcript_path, 'r') as f:
            lines = f.readlines()
        
        # Check last 15 lines for context information
        recent_lines = lines[-15:] if len(lines) > 15 else lines
        
        for line in reversed(recent_lines):
            try:
                data = json.loads(line.strip())
                
                # Method 1: Parse usage tokens from assistant messages
                if data.get('type') == 'assistant':
                    message = data.get('message', {})
                    usage = message.get('usage', {})
                    
                    if usage:
                        input_tokens = usage.get('input_tokens', 0)
                        cache_read = usage.get('cache_read_input_tokens', 0)
                        cache_creation = usage.get('cache_creation_input_tokens', 0)
                        
                        # Context window usage = current request prompt size
                        # (uncached input + cached prefix), against the model's window.
                        total_tokens = input_tokens + cache_read + cache_creation
                        if total_tokens > 0:
                            percent_used = min(100, (total_tokens / context_window) * 100)
                            return {
                                'percent': percent_used,
                                'tokens': total_tokens,
                                'method': 'usage'
                            }
                
                # Method 2: Parse system context warnings
                elif data.get('type') == 'system_message':
                    content = data.get('content', '')
                    
                    # "Context left until auto-compact: X%"
                    match = re.search(r'Context left until auto-compact: (\d+)%', content)
                    if match:
                        percent_left = int(match.group(1))
                        return {
                            'percent': 100 - percent_left,
                            'warning': 'auto-compact',
                            'method': 'system'
                        }
                    
                    # "Context low (X% remaining)"
                    match = re.search(r'Context low \((\d+)% remaining\)', content)
                    if match:
                        percent_left = int(match.group(1))
                        return {
                            'percent': 100 - percent_left,
                            'warning': 'low',
                            'method': 'system'
                        }
            
            except (json.JSONDecodeError, KeyError, ValueError):
                continue
        
        return None
        
    except (FileNotFoundError, PermissionError):
        return None

def get_context_display(context_info):
    """Generate context display with visual indicators."""
    if not context_info:
        return "🔵 ???"
    
    percent = context_info.get('percent', 0)
    warning = context_info.get('warning')
    
    # Color and icon based on usage level
    if percent >= 95:
        icon, color = "🚨", "\033[31;1m"  # Blinking red
        alert = "CRIT"
    elif percent >= 90:
        icon, color = "🔴", "\033[31m"    # Red
        alert = "HIGH"
    elif percent >= 75:
        icon, color = "🟠", "\033[91m"   # Light red
        alert = ""
    elif percent >= 50:
        icon, color = "🟡", "\033[33m"   # Yellow
        alert = ""
    else:
        icon, color = "🟢", "\033[32m"   # Green
        alert = ""
    
    # Create progress bar
    segments = 8
    filled = int((percent / 100) * segments)
    bar = "█" * filled + "▁" * (segments - filled)
    
    # Special warnings
    if warning == 'auto-compact':
        alert = "AUTO-COMPACT!"
    elif warning == 'low':
        alert = "LOW!"
    
    reset = "\033[0m"
    alert_str = f" {alert}" if alert else ""
    
    return f"{icon}{color}{bar}{reset} {percent:.0f}%{alert_str}"

def get_directory_display(workspace_data):
    """Get directory display name."""
    current_dir = workspace_data.get('current_dir', '')
    project_dir = workspace_data.get('project_dir', '')
    
    if current_dir and project_dir:
        if current_dir.startswith(project_dir):
            rel_path = current_dir[len(project_dir):].lstrip('/')
            return rel_path or os.path.basename(project_dir)
        else:
            return os.path.basename(current_dir)
    elif project_dir:
        return os.path.basename(project_dir)
    elif current_dir:
        return os.path.basename(current_dir)
    else:
        return "unknown"

def get_session_metrics(cost_data):
    """Get session metrics display."""
    if not cost_data:
        return ""
    
    metrics = []
    
    # Cost
    cost_usd = cost_data.get('total_cost_usd', 0)
    if cost_usd > 0:
        if cost_usd >= 0.10:
            cost_color = "\033[31m"  # Red for expensive
        elif cost_usd >= 0.05:
            cost_color = "\033[33m"  # Yellow for moderate
        else:
            cost_color = "\033[32m"  # Green for cheap
        
        cost_str = f"{cost_usd*100:.0f}¢" if cost_usd < 0.01 else f"${cost_usd:.3f}"
        metrics.append(f"{cost_color}💰 {cost_str}\033[0m")
    
    # Duration — roll minutes into h/d so long resumed sessions stay legible.
    # Claude Code's total_duration_ms accumulates across every --resume, so raw
    # "3766m" is both unreadable and hides that the session is enormous.
    duration_ms = cost_data.get('total_duration_ms', 0)
    if duration_ms > 0:
        minutes = duration_ms / 60000
        if minutes >= 480:       # >= 8h — flag an unusually long-lived session
            duration_color = "\033[31m"  # Red
        elif minutes >= 30:
            duration_color = "\033[33m"  # Yellow
        else:
            duration_color = "\033[32m"  # Green

        total_min = int(minutes)
        if minutes < 1:
            duration_str = f"{int(duration_ms // 1000)}s"
        elif total_min < 60:
            duration_str = f"{total_min}m"
        elif total_min < 1440:
            h, m = divmod(total_min, 60)
            duration_str = f"{h}h{m}m" if m else f"{h}h"
        else:
            d, h = divmod(total_min // 60, 24)
            duration_str = f"{d}d{h}h" if h else f"{d}d"

        metrics.append(f"{duration_color}⏱ {duration_str}\033[0m")
    
    # Lines changed
    lines_added = cost_data.get('total_lines_added', 0)
    lines_removed = cost_data.get('total_lines_removed', 0)
    if lines_added > 0 or lines_removed > 0:
        net_lines = lines_added - lines_removed
        
        if net_lines > 0:
            lines_color = "\033[32m"  # Green for additions
        elif net_lines < 0:
            lines_color = "\033[31m"  # Red for deletions
        else:
            lines_color = "\033[33m"  # Yellow for neutral
        
        sign = "+" if net_lines >= 0 else ""
        metrics.append(f"{lines_color}📝 {sign}{net_lines}\033[0m")
    
    return f" \033[90m|\033[0m {' '.join(metrics)}" if metrics else ""

def get_pomodoro_display(session_id: str) -> str:
    """Return a live 🍅 countdown from pomodoro-state.json written by the menu bar app."""
    try:
        if not POMODORO_STATE.exists():
            return ""
        state = json.loads(POMODORO_STATE.read_text())
        if state.get("session_id") != session_id:
            return ""
        remaining = float(state["end_ts"]) - time.time()
        if remaining <= 0:
            return " \033[90m|\033[0m \033[31m🍅 Done!\033[0m"
        mins = int(remaining // 60)
        secs = int(remaining % 60)
        if remaining <= 5 * 60:
            color = "\033[31m"
        elif remaining <= 15 * 60:
            color = "\033[33m"
        else:
            color = "\033[32m"
        return f" \033[90m|\033[0m {color}🍅 {mins}:{secs:02d}\033[0m"
    except Exception:
        return ""


def main():
    try:
        # Read JSON input from Claude Code
        data = json.load(sys.stdin)
        
        # Extract information
        model_name = data.get('model', {}).get('display_name', 'Claude')
        workspace = data.get('workspace', {})
        transcript_path = data.get('transcript_path', '')
        cost_data = data.get('cost', {})
        
        # Parse context usage against the model's actual context window.
        # The window hint may be in the id ("claude-fable-5[1m]") rather than
        # the display name ("Fable 5"), so check both.
        model_id = data.get('model', {}).get('id', '')
        context_window = context_window_for(model_name, model_id)
        context_info = parse_context_from_transcript(transcript_path, context_window)

        # Build status components
        context_display = get_context_display(context_info)
        directory = get_directory_display(workspace)
        session_metrics = get_session_metrics(cost_data)
        session_id = data.get('session_id', '')
        pomodoro_display = get_pomodoro_display(session_id)
        
        # Model display with context-aware coloring
        if context_info:
            percent = context_info.get('percent', 0)
            if percent >= 90:
                model_color = "\033[31m"  # Red
            elif percent >= 75:
                model_color = "\033[33m"  # Yellow
            else:
                model_color = "\033[32m"  # Green
            
            model_display = f"{model_color}[{model_name}]\033[0m"
        else:
            model_display = f"\033[94m[{model_name}]\033[0m"
        
        # Combine all components
        status_line = f"{model_display} \033[93m📁 {directory}\033[0m 🧠 {context_display}{session_metrics}{pomodoro_display}"
        
        print(status_line)
        
    except Exception as e:
        # Fallback display on any error
        print(f"\033[94m[Claude]\033[0m \033[93m📁 {os.path.basename(os.getcwd())}\033[0m 🧠 \033[31m[Error: {str(e)[:20]}]\033[0m")

if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--fetch-window":
        fetch_window_to_cache(sys.argv[2])
    else:
        main()