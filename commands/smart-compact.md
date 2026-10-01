---
allowed-tools: Bash
description: Preview what smart-compact will preserve across the next context compaction
model: haiku
---

# /smart-compact — Preserved-state preview

`smart-compact` captures your in-progress work every turn (current task, files changed,
recent commands, open todos, recent messages) and re-injects it after a context
compaction so nothing is lost. This shows what it would preserve **right now**.

## Instructions

Run this and show the output verbatim in a code block:

```bash
python3 ~/.claude/scripts/smart-compact.py --preview
```

Then add one line: this is the exact snapshot that will be re-injected after the next
compaction or resume — it refreshes automatically on every turn, so no action is needed.
