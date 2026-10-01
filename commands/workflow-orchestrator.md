---
allowed-tools: Read, Write, Edit, Bash
argument-hint: [workflow-name] | create | run | schedule | monitor
description: Orchestrate complex automation workflows with task dependencies, scheduling, and cross-platform execution
model: sonnet
---

# Workflow Orchestrator

Orchestrate automation workflows: $ARGUMENTS

## Current Workflow State

- Existing workflows: !`find . -name "*.workflow.json" -o -name "workflow.yml" -o -name "Taskfile.yml" | head -5`
- Cron jobs: !`crontab -l 2>/dev/null || echo "No crontab found"`
- System capabilities: !`which docker node python3 | head -3`
- Configuration: @.workflow-config.json or @workflows/ (if exists)

## Task

Parse `$ARGUMENTS` to determine the subcommand, then execute it:

### `create [name]`

Ask the user what the workflow should do (trigger, steps, failure behavior), then write a `<name>.workflow.json` file using this schema:

```json
{
  "name": "deployment-workflow",
  "description": "What this workflow does",
  "trigger": { "type": "manual|schedule|webhook|file_change", "config": { "schedule": "0 2 * * *" } },
  "environment": { "NODE_ENV": "production" },
  "tasks": [
    {
      "id": "build",
      "name": "Build application",
      "type": "shell",
      "command": "npm run build",
      "depends_on": ["pre-build"],
      "timeout": 600,
      "retry": { "attempts": 3, "delay": 5000 },
      "condition": "${env.SKIP_TESTS} != 'true'",
      "on_success": ["notify-success"],
      "on_failure": ["rollback", "notify-failure"]
    }
  ],
  "notifications": { "channels": ["slack"], "on_completion": true, "on_failure": true }
}
```

Supported task shapes beyond `shell`:
- **parallel**: `{ "type": "parallel", "tasks": [...], "wait_for": "all|any|first" }`
- **loop**: `{ "type": "loop", "items": [...], "task": {...}, "stop_on_failure": true }`
- **conditional**: `{ "type": "conditional", "condition": "...", "then": {...}, "else": {...} }`

Keep workflows minimal — only the tasks and options the user actually asked for.

### `run <file>`

1. Read and validate the workflow JSON (unique task ids, `depends_on` references exist, no dependency cycles).
2. Build the dependency order; execute tasks whose dependencies have completed. Run `parallel` groups with backgrounded Bash commands.
3. Respect `timeout`, `retry`, and `condition` per task. On failure, run the task's `on_failure` tasks, then stop dependent tasks.
4. Report a run summary: each task's status, duration, and output tail; overall pass/fail.

### `schedule <file> [cron-expr]`

Add a crontab entry (or a launchd plist on macOS if the user prefers) that runs the workflow. Show the exact entry and confirm with the user before installing it.

```bash
# example crontab entry
0 2 * * * cd /path/to/project && claude -p "/workflow-orchestrator run backup.workflow.json"
```

### `monitor`

Summarize the state of known workflows: last run result (check any log files or output artifacts the workflows produce), scheduled entries in crontab/launchd, and any currently running processes. Flag failures and stale schedules.

## Guidelines

- Prefer existing project runners (Taskfile, npm scripts, Makefile) over inventing a new engine — a workflow file should orchestrate them, not replace them.
- Do not write a custom workflow-engine implementation unless the user explicitly asks for one.
- Confirm before installing anything system-level (crontab, launchd).
- Notifications: use the Slack webhook in `~/.claude/.env` if configured; otherwise just report to the user.
