---
name: sprint-update
description: Bi-weekly sprint performance update. On a sprint-end Friday, aggregates the user's Jira, GitHub, and Slack activity from the last sprint, filters to high-impact work, maps it to their performance goals, and DMs a bullet summary to them on Slack. Use when asked to run/generate a sprint performance update, sprint status summary, or perf-doc update. All identity, goal-doc, and sprint-cadence details are read from config — never hardcode them.
---

# Sprint Performance Update

Produces a bi-weekly, goal-mapped performance summary of the configured user's
own work and DMs it to them on Slack. Every user-specific detail (name, email,
GitHub login, org, goals-doc file id, sprint cadence) lives in
`~/.claude/sprint-update.config.json` — this skill reads it, so the same skill
works for anyone who fills in the config. **Do not hardcode a name, email, or
file id in this file or in tool calls.**

## Configuration

Read from `~/.claude/sprint-update.config.json` (copy `sprint-update.config.example.json`
and fill in real values on first setup). Keys: `user.{name,email,github_login,slack_dm_greeting}`,
`github_org`, `goals_doc_file_id`, `sprint.{anchor_end_friday,cadence_days,lookback_days}`.
STEP 0 hands you all of these in one call, so you never read the file directly.

## STEP 0 — Gate on the sprint cadence (mandatory; do this first)

Run the gate script — it does the date math and returns everything else the
skill needs:

```bash
python3 ~/.claude/scripts/sprint_gate.py
```

It prints one JSON object, e.g.
`{"is_sprint_end": true, "window_start": "2026-06-20", "window_end": "2026-07-04",
"user": {...}, "github_org": "...", "goals_doc_file_id": "..."}`.

- **If `is_sprint_end` is `false` (or the object has an `error`): STOP immediately and do nothing.** Do not gather data, do not message anyone. This is the common case on a non-sprint-end day — a silent no-op is the correct outcome.
- **If `is_sprint_end` is `true`:** carry `window_start`, `window_end`, and the `user` / `github_org` / `goals_doc_file_id` fields forward — every later step draws its parameters from here.

(For a manual dry-run on a non-cadence day, pass `--date YYYY-MM-DD` to preview the window; still respect the real gate before actually sending.)

## STEP 1 — Read the performance goals

Fetch the goals doc from Google Drive using `goals_doc_file_id`, via the Google
Drive connector's read tool (current name: `mcp__claude_ai_Google_Drive__read_file_content`;
fall back to `download_file_content`, or whatever the connected Drive tool is named).
Extract the key goals/themes — these become the **organizing buckets** for the summary.
If the doc can't be fetched, say so and stop rather than inventing goals.

## STEP 2 — Gather this sprint's work (`window_start` → `window_end`) for the user

Gather in parallel where possible; scope everything to the configured user and window.

- **Jira** — `mcp__claude_ai_Atlassian__searchJiraIssuesUsingJql`:
  `assignee = currentUser() AND (statusCategory = Done OR status changed to Done) AND updated >= -{lookback_days}d ORDER BY updated DESC`
  (Use `currentUser()` when the connector is authenticated as the user; otherwise `assignee = "{user.email}"`.)
- **GitHub** — merged PRs authored or reviewed by `user.github_login` in `github_org` over the window. Prefer the `gh` CLI via Bash if authenticated:
  `gh search prs --author {user.github_login} --merged --owner {github_org} "merged:>={window_start}"` and, for reviews, `--reviewed-by {user.github_login}`. Use a GitHub MCP tool instead if one is connected. If neither is available, note GitHub was unavailable and continue.
- **Slack** — `mcp__claude_ai_Slack__slack_search_public_and_private` for messages from the user over the window: key decisions, cross-team threads, things they shipped or unblocked.

## STEP 3 — Filter to high-impact only

Keep only items with clear, demonstrable impact against the goals from STEP 1:
- features/changes that shipped with business or user impact,
- work that unblocked others or had cross-team significance,
- decisions or contributions notable against the goals,
- work showing technical leadership or depth.

Discard routine/maintenance work — small bug fixes, chores, boilerplate PRs, low-signal Slack. **If an item is forgettable in a performance-review context, leave it out.**

## STEP 4 — Format the summary

Organize under 2–4 area headings derived from the goal themes. Lead each bullet
with the **outcome/impact**, not the activity. One crisp sentence per bullet.
**Aim for 5–8 strong bullets total** — fewer, stronger beats a long low-signal list.

```
*Sprint Performance Update — {window_start} → {window_end}*

*{Area 1 — e.g. Delivery}*
• …
• …

*{Area 2 — e.g. Code Quality & Reviews}*
• …

*{Area 3 — e.g. Collaboration & Cross-team}*
• …
```

## STEP 5 — DM it on Slack

1. `mcp__claude_ai_Slack__slack_search_users` with `user.email` to resolve the Slack user id.
2. `mcp__claude_ai_Slack__slack_send_message` to that user (DM), with the body =
   `user.slack_dm_greeting` + a blank line + the STEP 4 summary.

If the user can't be resolved or the send fails, report the drafted summary back
in the conversation so it isn't lost.

## Scheduling (optional)

To run autonomously, schedule an invocation every Friday (launchd/cron). STEP 0
makes off-sprint Fridays a no-op, so a weekly trigger is safe — no need to encode
the cadence in the scheduler.
