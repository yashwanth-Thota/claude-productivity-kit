#!/usr/bin/env python3
"""
Daily brief — runs at login/9am, writes a signal file the voice-menubar
overlay picks up and displays automatically.

Collects:
  - Open PRs across configured repos (gh CLI)
  - Yesterday's session count + pending items from last replay
  - Any weekly retro saved today (Mondays)

Writes: ~/.claude/daily-brief-signal.json
The voice-menubar _signal_poller reads this and shows it in the overlay.
"""
from claude_home import CLAUDE_HOME
import json, os, subprocess, sys
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional

REPOS_FILE   = CLAUDE_HOME / "daily-brief-repos.json"
REPLAYS_DIR  = CLAUDE_HOME / "session-replays"
SIGNAL_FILE  = CLAUDE_HOME / "daily-brief-signal.json"

# Default repo dirs to scan — override by creating daily-brief-repos.json
DEFAULT_REPO_DIRS = [
    str(Path.home() / "Projects" / "backend"),
    str(Path.home() / "Projects" / "frontend"),
    str(Path.home() / "Projects" / "admin-tools"),
]


def _expand(repo: str) -> str:
    """Resolve CLAUDE_HOME/~/env placeholders to a real path."""
    repo = repo.replace("CLAUDE_HOME", str(Path.home()))
    return os.path.expanduser(os.path.expandvars(repo))


def load_repos() -> list[str]:
    if REPOS_FILE.exists():
        try:
            repos = json.loads(REPOS_FILE.read_text()).get("repos", DEFAULT_REPO_DIRS)
            return [_expand(r) for r in repos]
        except Exception:
            pass
    return DEFAULT_REPO_DIRS


def get_remote_slug(repo_dir: str) -> Optional[str]:
    r = subprocess.run(
        ["git", "-C", repo_dir, "remote", "get-url", "origin"],
        capture_output=True, text=True
    )
    if r.returncode != 0:
        return None
    url = r.stdout.strip()
    # git@github.com:org/repo.git  or  https://github.com/org/repo.git
    slug = url.replace("git@github.com:", "").replace("https://github.com/", "").removesuffix(".git")
    return slug


PR_JSON_FIELDS = "number,title,isDraft,reviewDecision,url,author"


def _gh_pr_list(slug: str, extra_args: list[str]) -> list[dict]:
    r = subprocess.run(
        ["gh", "pr", "list", "--repo", slug, "--limit", "20",
         "--json", PR_JSON_FIELDS] + extra_args,
        capture_output=True, text=True
    )
    if r.returncode != 0:
        return []
    try:
        return json.loads(r.stdout)
    except Exception:
        return []


def fetch_authored_prs(repo_dir: str) -> list[dict]:
    slug = get_remote_slug(repo_dir)
    if not slug:
        return []
    return _gh_pr_list(slug, ["--author", "@me", "--state", "open"])


def fetch_review_requested_prs(repo_dir: str) -> list[dict]:
    slug = get_remote_slug(repo_dir)
    if not slug:
        return []
    return _gh_pr_list(slug, ["--search", "review-requested:@me state:open"])


def format_pr(pr: dict, repo_name: str, show_author: bool = False) -> str:
    status = ""
    if pr.get("isDraft"):
        status = "draft"
    elif pr.get("reviewDecision") == "APPROVED":
        status = "✓ approved"
    elif pr.get("reviewDecision") == "CHANGES_REQUESTED":
        status = "✗ changes requested"
    elif pr.get("reviewDecision") == "REVIEW_REQUIRED":
        status = "⏳ review needed"
    title = pr["title"][:60] + ("…" if len(pr["title"]) > 60 else "")
    who = ""
    if show_author:
        author = (pr.get("author") or {}).get("login", "")
        if author:
            who = f" by @{author}"
    status_part = f" [{status}]" if status else ""
    return f"  #{pr['number']} {title}{status_part}{who} ({repo_name})"


def get_yesterday_sessions() -> tuple[int, list[str]]:
    """Count yesterday's sessions and extract pending items from the last one."""
    yesterday = datetime.now() - timedelta(days=1)
    count = 0
    pending = []
    last_replay = None

    if not REPLAYS_DIR.exists():
        return 0, []

    for f in sorted(REPLAYS_DIR.glob("*.md"), reverse=True):
        if "_weekly" in f.name or "_ondemand" in f.name:
            continue
        try:
            date_str = f.stem[:16]
            file_dt  = datetime.strptime(date_str, "%Y-%m-%d_%H-%M")
            if file_dt.date() == yesterday.date():
                count += 1
                if last_replay is None:
                    last_replay = f
        except Exception:
            continue

    if last_replay:
        text = last_replay.read_text()
        # Extract "Pending / Next Steps" section
        in_section = False
        for line in text.splitlines():
            if "pending" in line.lower() or "next step" in line.lower() or "remaining" in line.lower():
                in_section = True
                continue
            if in_section:
                if line.startswith("#"):
                    break
                if line.strip().startswith("-") or line.strip().startswith("*"):
                    item = line.strip().lstrip("-*").strip()
                    if item and "none" not in item.lower() and "fully achieved" not in item.lower():
                        pending.append(item[:80])
                if len(pending) >= 4:
                    break

    return count, pending


def build_brief() -> str:
    today = datetime.now()
    lines = [f"**Good morning — {today.strftime('%A, %b %d')}**\n"]

    # PRs — yours + ones awaiting your review
    repos = load_repos()
    my_prs = []
    review_prs = []
    for repo_dir in repos:
        if not Path(repo_dir).exists():
            continue
        repo_name = Path(repo_dir).name
        for pr in fetch_authored_prs(repo_dir):
            my_prs.append((pr, repo_name))
        for pr in fetch_review_requested_prs(repo_dir):
            if pr.get("isDraft"):
                continue
            review_prs.append((pr, repo_name))

    if my_prs:
        lines.append(f"**Your {len(my_prs)} open PR(s):**")
        for pr, repo_name in my_prs:
            lines.append(format_pr(pr, repo_name))
    else:
        lines.append("No open PRs of yours.")
    lines.append("")

    if review_prs:
        lines.append(f"**{len(review_prs)} PR(s) awaiting your review:**")
        for pr, repo_name in review_prs:
            lines.append(format_pr(pr, repo_name, show_author=True))
    else:
        lines.append("Nothing awaiting your review.")
    lines.append("")

    # Yesterday's sessions
    session_count, pending = get_yesterday_sessions()
    if session_count > 0:
        lines.append(f"**Yesterday:** {session_count} session(s)")
        if pending:
            lines.append("Carried over:")
            for item in pending:
                lines.append(f"  • {item}")
    else:
        lines.append("No sessions yesterday.")
    lines.append("")

    # Monday: nudge for weekly retro
    if today.weekday() == 0:
        lines.append("_It's Monday — run `/weekly` to see last week's retro._")

    return "\n".join(lines)


def main():
    dry_run = "--dry-run" in sys.argv

    brief = build_brief()

    if dry_run:
        print(brief)
        return

    SIGNAL_FILE.write_text(json.dumps({
        "type":    "daily_brief",
        "content": brief,
        "ts":      datetime.now().isoformat(),
    }))
    print(f"Daily brief written to {SIGNAL_FILE}")


if __name__ == "__main__":
    main()
