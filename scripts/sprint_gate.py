#!/usr/bin/env python3
"""Sprint-cadence gate for the `sprint-update` skill.

Reads sprint-update.config.json and answers, with pure date math, whether
`today` falls on a sprint-end Friday of the configured cadence — plus the
sprint window dates and the user/org details the skill needs downstream. The
skill runs this ONCE in STEP 0 and stops immediately unless `is_sprint_end`
is true, so an autonomous run can never DM a half-formed update on a wrong day.

Output: a single JSON object on stdout. Flags: --config PATH, --date YYYY-MM-DD
(the date override is for tests/dry-runs).
"""
from claude_home import CLAUDE_HOME
import json
import sys
from datetime import date, timedelta
from pathlib import Path

CONFIG = CLAUDE_HOME / "sprint-update.config.json"


def evaluate(cfg: dict, today: date) -> dict:
    s = cfg["sprint"]
    anchor = date.fromisoformat(s["anchor_end_friday"])
    cadence = int(s.get("cadence_days", 14))
    lookback = int(s.get("lookback_days", 14))
    delta = (today - anchor).days
    # On-cadence iff today is the anchor or an exact multiple of `cadence` days
    # after it. With a Friday anchor and a 7-multiple cadence, every hit is a
    # Friday — no separate weekday check needed.
    is_end = today >= anchor and delta % cadence == 0
    return {
        "is_sprint_end": is_end,
        "today": today.isoformat(),
        "window_start": (today - timedelta(days=lookback)).isoformat(),
        "window_end": today.isoformat(),
        "cadence_days": cadence,
        "lookback_days": lookback,
        "user": cfg.get("user", {}),
        "github_org": cfg.get("github_org", ""),
        "goals_doc_file_id": cfg.get("goals_doc_file_id", ""),
    }


def load_config(path=None) -> dict:
    return json.loads((Path(path) if path else CONFIG).read_text())


def main(argv) -> int:
    cfg_path = argv[argv.index("--config") + 1] if "--config" in argv else None
    today = date.fromisoformat(argv[argv.index("--date") + 1]) if "--date" in argv else date.today()
    try:
        cfg = load_config(cfg_path)
    except Exception as e:
        print(json.dumps({"is_sprint_end": False, "error": f"config: {e}"}))
        return 2
    print(json.dumps(evaluate(cfg, today)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
