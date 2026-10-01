# claude-productivity-kit

Personal AI infrastructure built on top of Claude Code CLI — voice control, session intelligence, computer use, and a portable setup you can take to any org.

> Built in 1 day. Costs ~$0.10–0.50/day in Haiku background calls.

---

## What's Inside

### 1. Voice Menubar (`scripts/voice-menubar.py`)
A macOS menu bar app that gives Claude a physical presence on your machine.

| Hotkey | Action |
|--------|--------|
| Double-tap **Ctrl** | Record voice → Whisper transcription → paste into active window |
| Double-tap **Cmd** | Record voice → send directly to Claude, stream response in overlay |
| **Option+Ctrl** | Region screenshot → save to session folder → paste `@path` |
| Double **Ctrl+V** | Save clipboard image → paste `@path` into active window |
| Say **"Hey Claude"** | Hands-free recording trigger (wake word, toggleable) |

**Features:**
- Live transcription overlay (WKWebView, renders markdown/tables/images)
- Computer use agent mode — speak a goal, Claude controls your screen
  - Browser tasks → Playwright MCP (no coordinate calibration)
  - Native UI tasks → cursor calibration loop (move → screenshot → verify → click)
- Pomodoro timer — auto-starts from session effort level, countdown in menu bar
- Voice session continuity via `--resume` across turns
- Whisper model switcher (tiny → large) from menu
- Permission alerts — overlay bubble + sound with Allow/Deny when Claude needs approval; toggle off via **Settings → Permission alerts**
- Silence threshold, overlay position, Pomodoro presets, permission alerts — all configurable

**Manage it** (`scripts/voice-menubar.sh`):
```bash
scripts/voice-menubar.sh start      # start (idempotent)
scripts/voice-menubar.sh restart    # restart, or start if not running — use after editing the code
scripts/voice-menubar.sh stop       # unload the LaunchAgent
scripts/voice-menubar.sh status     # loaded? pid / last exit code
scripts/voice-menubar.sh logs 80    # tail /tmp/voice-menubar.log (default 40 lines)
```
No argument defaults to `restart`. Requires the plist installed at `~/Library/LaunchAgents/` (see Install → LaunchAgents).

### 2. Session Intelligence Pipeline

Every Claude Code session runs through this pipeline automatically:

```
Session start
    └── session-contract.py    extract Product/Process/Performance goals via Haiku
                               re-inject as system context each turn, detect drift

Each response
    └── discernment-scorer.py  score 1–10 across P/P/P using session contract
                               block + retry nudge if below threshold (default 6.5)
                               retry_insight.py: a recovered retry → a durable lesson

Session end
    ├── session-replay.py      structured handoff doc → ~/.claude/session-replays/
    ├── extract_insights.py    distil generalizable, cross-project lessons →
    │                          knowledge.db (source_type='insight'), injected + recallable
    └── cleanup hooks          delete paste-images, clear active-session-id
```

The **session contract** is a *goal checklist*, not a single frozen goal: when the
work genuinely shifts (task-intent + high keyword drift) a new goal is appended
and the prior one retired to `done`, and the scorer always grades against the
current (active) goal. **Insights** are durable lessons — tooling gotchas, patterns,
mistakes-not-to-repeat — captured two ways (session-end distillation and recovered
retries), stored in the central `knowledge.db`, injected each turn as
`💡 Lesson from past work`, and queryable via `recall_knowledge`.

**On-demand commands:**
- `/summarize` — inline mid-session summary (What's Done / Key Decisions / Current State / Next Steps)
- `/weekly` — roll up last 7 days of replays into a personal retro
- `/search-sessions <query>` — search replays by keyword (FTS5), date, or semantic vector search (local, no API)
- `/standup` — generate daily standup from replays, optionally post to Slack
- `/health` — verify all kit dependencies, credentials, LaunchAgents, and scripts are working

### 3. Context Map & Project Mental Model

Every session is embedded locally using `all-MiniLM-L6-v2` (CPU-only, ~80MB) and stored in a `pyturso` SQLite database with FTS5 + vector search.

**Personal knowledge graph** (`~/.claude/sessions.db`):
- Session replays indexed with full-text + 384-dim vector embeddings
- Related sessions auto-linked as Obsidian `[[wikilinks]]` (sim ≥ 0.75)
- Open `~/.claude/session-replays/` as an Obsidian vault → graph view shows sessions as nodes, wikilinks as edges

**Project mental model** (`<project-root>/.claude/mental-model.db`):
- Auto-updated at session end with what changed in this project
- Auto-queried at session start — top-5 relevant past sessions injected into system context
- Per-project, gitignored, built up over sessions

> **Interpreter:** embedding runs under `$CLAUDE_KIT_PYTHON` (default `/opt/homebrew/bin/python3`) — the interpreter that has `sentence-transformers`. The memory hooks read this env var so they never fall back to a system Python that lacks the ML deps. `session-replay.py` generates its summary via `claude -p` (model `$CLAUDE_REPLAY_MODEL`, default `haiku`), so it works on plain Anthropic login without AWS/Bedrock. Indexing is automatic on the Stop hook — no manual backfill step.

### 4. Ambient Awareness

- **Daily brief** (`scripts/daily_brief.py`) — fires at 9am Mon–Fri via LaunchAgent; shows open PRs across all your repos + yesterday's session count + carried-over pending items in the voice overlay. Configure repos in `daily-brief-repos.json`. Monday brief includes a `/weekly` nudge.
- **Context monitor** (`scripts/context-monitor.py`) — status line showing context window % + active Pomodoro countdown

### 5. Live Store Monitor (`scripts/monitor_server.py`)

An always-on backend (stdlib `http.server`, `127.0.0.1:8787`) that streams every
write to the kit's persistent stores to a live dashboard over Server-Sent Events
— no refresh. Styled after the analytics dashboard (Poppins, Chart.js):

- **Glance cards** — today's sessions, current streak, discernment avg (last 30)
- **Session Activity heatmap** — 52-week GitHub-style contribution grid from `sessions.db`
- **Discernment Trend** line chart + **Records per Store** bar chart (both live)
- **Live Writes** feed — per-store-filterable, flashes on each new write
- **Session replay** — click any session write to open its `session-replays/*.md` in a modal (`/api/replay`, path-safe)
- **Search / Ask toggle** — Search queries every store's full contents (`/api/search`);
  Ask (`POST /api/ask`) answers questions grounded in matching store records via
  `claude_cli` (headless `claude -p`, recursion-guarded) with short chat memory

Watches:

- **Agent Scratchpad** (`agent-scratch.db`), **Knowledge** (`knowledge.db`),
  **Sessions** (`sessions.db`), **Mental Model** (auto-discovered per-project
  `mental-model.db` files), **Context / Contracts** (`session-contracts/*.json`),
  **Discernment** (`discernment-log.jsonl`)

**Manage it** (`scripts/monitor.sh`):
```bash
scripts/monitor.sh start      # start (LaunchAgent)
scripts/monitor.sh restart    # restart — use after editing the code
scripts/monitor.sh stop
scripts/monitor.sh status     # loaded? pid / port
scripts/monitor.sh open       # open http://127.0.0.1:8787 in the browser
scripts/monitor.sh logs 80    # tail /tmp/claude-monitor.log
```

Optional `~/.claude/monitor-config.json`:
```json
{"port": 8787,
 "project_roots": ["~/Desktop", "~/code"],
 "mental_model_dbs": ["/extra/project/.claude/mental-model.db"]}
```
Project mental models are **auto-discovered**: `project_roots` (default: `~` and
common dev dirs) are scanned for `<project>/.claude/mental-model.db` (skipping the
kit's own tree and git worktrees). Set `project_roots: []` to disable discovery, or
`mental_model_dbs` to add explicit paths. Bound to localhost only.

### 4. Slash Commands & Agents
- **36 slash commands** in `commands/` — `/prime`, `/code-review`, `/pr-review`, `/architecture-review`, `/ultra-think`, `/auto-pr`, `/create-jira-task`, `/sprint-planning`, and more
- **12 sub-agents** in `agents/` — frontend-developer, backend-architect, debugger, code-reviewer, documentation-expert, and more
- **10 skills** in `skills/` — `sprint-update` (bi-weekly perf summary → Slack DM), `agent-setup` (scaffold a project-local dev/reviewer/testing agent team, grounded in whatever repo it's run from), plus packs: canvas-design, algorithmic-art, slack-gif-creator, pdf-processing-pro, webapp-testing, and more

### 5. MCP Servers
Kit-authored (setup in Install §3b–3f):
- `kit-memory` — pull-query sessions / project mental model / knowledge + 💡 lessons
- `code-search` — hybrid semantic + keyword code search
- `agent-scratch` — cross-agent shared scratchpad

Third-party (`~/.mcp.json`):
- `memory` — knowledge-graph store; set `MEMORY_FILE_PATH=~/.claude/memory-graph.json`
  so the daily graph dump (§3f) populates it and the monitor can visualise it
- `chrome-devtools` — Chrome DevTools Protocol control (performance traces, network/DOM/console inspection, live-page debugging) via `npx -y chrome-devtools-mcp@latest`; needs Node ≥ 22
- Plugins: Playwright, Atlassian, Datadog, Figma, dx

---

## Install

### 1. Clone & configure
```bash
git clone https://github.com/yashwanth-thota-007/claude-productivity-kit.git ~/.claude
cd ~/.claude
cp settings.example.json settings.json
# Defaults to plain Anthropic login (run `claude` once to sign in).
# For Bedrock/Vertex instead, see "Provider selection" below.
bash setup.sh
```

### 2. Python dependencies
```bash
/opt/homebrew/bin/python3 -m pip install \
  openai-whisper sounddevice numpy pyperclip rumps pynput mistune \
  pyobjc-framework-Cocoa pyobjc-framework-Quartz \
  pyobjc-framework-WebKit pyobjc-framework-Speech pyobjc-framework-AVFoundation \
  webrtcvad boto3 pyturso sentence-transformers mcp --break-system-packages
```

### 3b. kit-memory MCP server (agent-queryable memory)

Registers a user-scoped MCP server so Claude can **pull-query its own memory on
demand** (not just the passive top-5 injected at session start):

```bash
claude mcp add --scope user kit-memory -- \
  /opt/homebrew/bin/python3 ~/.claude/scripts/memory_mcp.py
```

Exposes three tools — `recall_sessions`, `recall_project`, `recall_knowledge` —
each embedding the query locally and ranking with the Turso engine's native
`vector_distance_cos` (`db.vector_search`), falling back to Python cosine if
`pyturso` is absent. Read-only. Tools appear on the next session start.
`recall_knowledge` returns both web-derived facts **and** durable cross-project
lessons (`source_type='insight'`, rendered `💡 lesson:`). These recall tools are
also advertised in `CLAUDE.md` (§ Kit Memory & Recall) so the agent reaches for
them proactively, not just via the passive per-turn injection.

### 3c. code-search MCP server (semantic code search)

Index a repo's source for hybrid **keyword + semantic** code search — FTS5/BM25
(stdlib sqlite3) fused with native-Turso vector search via Reciprocal Rank
Fusion. Incremental by file hash.

**Automatic indexing — wired in `settings.example.json`:**

| Hook | Script | What it does |
|---|---|---|
| `SessionStart` | `session_start_index.py` | Background process indexes the project on every session open. Creates the DB on first use; incremental on repeat. Non-blocking — main agent is ready immediately. Logs to `<repo>/.claude/code-index-log.txt`. |
| `PostToolUse: Edit\|Write\|MultiEdit` | `auto_index.py` | Re-indexes the edited file after every write. Silent unless chunks changed. No-op if no DB yet (first-session indexing handles creation). |

`session-contract.py` injects a hint into `additionalContext` when
`<repo>/.claude/code-index.db` exists, steering Claude toward
`mcp__code-search__search_code` and explicitly prohibiting a redundant grep
after a code-search call.

**MCP server** — pre-configured in `settings.example.json`:

```json
"mcpServers": {
  "code-search": {
    "type": "stdio",
    "command": "${CLAUDE_KIT_PYTHON:-/opt/homebrew/bin/python3}",
    "args": ["~/.claude/scripts/code_search_mcp.py"]
  }
}
```

**Manual index / forced reindex:**
```bash
python3 ~/.claude/scripts/code_index.py index /path/to/repo           # incremental
python3 ~/.claude/scripts/code_index.py index /path/to/repo --reindex # force full
```

**What's indexed:** `.py .js .ts .tsx .jsx .java .kt .go .rs .rb .php .c .h .cpp .cs .scala .swift .sql .sh .vue`. Skip list (`node_modules`, `dist`, `build`, `.venv`, etc.) and extensions are configurable via `CODE_EXTS` / `SKIP_DIRS` in `code_index.py`.

Tools: `search_code` (natural language or identifier → ranked file:line + snippet)
and `index_repo` (on-demand reindex from within a session).
Index lives at `<repo>/.claude/code-index.db` (gitignored).

### 3d. Secrets vault (encrypted)

Store credentials in a Turso database encrypted at rest (whole-db AES-256-GCM).
The model references secrets by **name** and injects them into subprocesses —
it never sees the value. Every access is audited.

```bash
export CLAUDE_VAULT_KEY=$(openssl rand -hex 32)   # keep this safe (shell profile / keychain)
python3 ~/.claude/scripts/secrets_vault.py set SLACK_WEBHOOK https://hooks.slack.com/... --provider slack
python3 ~/.claude/scripts/secrets_vault.py list                       # names only, never values
python3 ~/.claude/scripts/secrets_vault.py exec SLACK_WEBHOOK -- curl -d @msg "$SLACK_WEBHOOK"
```

DB: `~/.claude/secrets.db` (gitignored). Wrong/absent key → unreadable. Requires
`pyturso`. Retires plaintext values from `.env`.

### 3e. Agent scratchpad (multi-agent coordination)

Shared local DB where parallel agents / subagents / worktrees post findings and
semantically query each other's — the "hub-and-spoke / shared knowledge base"
pattern from Turso's agent-databases guide, exposed via MCP.

```bash
claude mcp add --scope user agent-scratch -- \
  /opt/homebrew/bin/python3 ~/.claude/scripts/agent_scratch_mcp.py
```

Tools: `post_note(topic, note, agent)` and `read_notes(query, topic)`
(vector-ranked). DB: `~/.claude/agent-scratch.db` (gitignored). Cross-machine
**cloud sync** (embedded replicas) is a future add-on — it needs a Turso Cloud
account + the `libsql` client; the local `pyturso` engine ships the coordination
layer only.

**Auto-coordination (optional, seamless) via sub-agent hooks.** Instead of relying
on agents to call the tools, two hooks make it automatic — and they sidestep the
per-agent `tools:` allowlist entirely (hooks are scripts, not agent tools):

- `agent_scratch_write.py` on **`SubagentStop`** → records each finished sub-agent's
  `last_assistant_message` to the shared store (scoped to the run's `session_id`).
- `agent_scratch_read.py` on **`SubagentStart`** → injects recent run/project notes
  into each spawning sub-agent via `hookSpecificOutput.additionalContext`.

Enable by adding to `settings.json` `"hooks"`:
```json
"SubagentStart": [{"matcher": "", "hooks": [{"type": "command",
  "command": "${CLAUDE_KIT_PYTHON:-/opt/homebrew/bin/python3} ~/.claude/scripts/agent_scratch_read.py"}]}],
"SubagentStop":  [{"matcher": "", "hooks": [{"type": "command",
  "command": "${CLAUDE_KIT_PYTHON:-/opt/homebrew/bin/python3} ~/.claude/scripts/agent_scratch_write.py"}]}]
```
(Verified `SubagentStart`/`SubagentStop` fire on Claude Code 2.1.185. Both hooks
skip kit-internal `claude -p` children.)

### 3f. Memory graph (visual knowledge graph)

`memory_graph_dump.py` projects the kit's memory into a knowledge graph in the
`@modelcontextprotocol/server-memory` JSONL format at `~/.claude/memory-graph.json`
— one file that (a) the third-party `memory` MCP serves so Claude can query the
graph, and (b) the kit monitor can visualise Obsidian-style (planned). Nodes:
`kit:session`, `kit:topic`, `kit:insight`, `kit:project`; edges: `about`,
`produced`, `in_project`, `related_to` (the last reuses the `[[wikilinks]]` that
`index_session.py` already writes). Runs daily at 6 AM via
`com.claude.memory-graph` (see LaunchAgents).

**Merge, not clobber:** kit-owned nodes/edges (tagged `kit:`) are rebuilt each
run; anything hand-added via the memory MCP tools is preserved. Point the memory
server at the file so both consumers share it:

```json
// ~/.mcp.json
"memory": {
  "command": "npx", "args": ["-y", "@modelcontextprotocol/server-memory"],
  "env": { "MEMORY_FILE_PATH": "/Users/<you>/.claude/memory-graph.json" }
}
```

```bash
# rebuild now (otherwise daily at 6am)
$CLAUDE_KIT_PYTHON ~/.claude/scripts/memory_graph_dump.py
```

### 3. LaunchAgents
```bash
cp com.claude.voice-menubar.plist ~/Library/LaunchAgents/
scripts/voice-menubar.sh start   # start | stop | restart | status | logs

# Live store-write monitor (localhost:8787)
cp com.claude.monitor.plist ~/Library/LaunchAgents/
scripts/monitor.sh start         # start | stop | restart | status | logs | open

# Daily brief (9am Mon-Fri → voice overlay)
cp com.claude.daily-brief.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.claude.daily-brief.plist

# Daily memory-graph dump (6am → memory-graph.json for the memory MCP + monitor viz)
cp com.claude.memory-graph.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.claude.memory-graph.plist

# Optional: daily standup to Slack
# Set SLACK_STANDUP_WEBHOOK in settings.json env block, then:
cp com.claude.standup.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.claude.standup.plist
```

### 4. macOS permissions
System Settings → Privacy & Security:
- **Accessibility** → grant `/opt/homebrew/bin/python3`
- **Screen Recording** → grant `/opt/homebrew/bin/python3`
- **Microphone** → grant on first use

### 5. Verify
```bash
python3 ~/.claude/scripts/health_check.py
```

---

## Provider selection

`settings.json` is the single source of truth for which provider the kit (and the
voice menubar's spawned `claude`) talks to. It is resilient by construction: if you
don't opt into Bedrock/Vertex, any stale AWS/Bedrock env inherited from a launchd
plist or shell is stripped before `claude` is spawned, so switching providers never
leaves the tool half-configured.

- **Plain Anthropic (default)** — no provider env needed. Run `claude` once to sign
  in. Pick the model with the top-level `"model"` key (e.g. `"sonnet"`, `"opus"`).
- **Bedrock** — add to `settings.json` `"env"`:
  ```json
  "CLAUDE_CODE_USE_BEDROCK": "1",
  "AWS_PROFILE": "your-profile",
  "AWS_REGION": "us-east-1",
  "ANTHROPIC_MODEL": "your-bedrock-sonnet-id",
  "ANTHROPIC_SMALL_FAST_MODEL": "your-bedrock-haiku-id"
  ```
- **Vertex** — add `"CLAUDE_CODE_USE_VERTEX": "1"` plus `ANTHROPIC_VERTEX_PROJECT_ID`
  and `CLOUD_ML_REGION`.

`python3 ~/.claude/scripts/health_check.py` reports the active provider and only
checks AWS credentials when Bedrock is selected.

All background intelligence (session-contract, discernment-scorer, session-replay)
runs its model calls through `claude -p` via `scripts/claude_cli.py` — so it uses
whatever provider you select here. No boto3/Bedrock or separate API key is
required; switching providers never takes the kit's background tasks offline.

### Other env vars

Set in `settings.json` under `"env"`:

| Variable | Purpose |
|----------|---------|
| `SLACK_STANDUP_WEBHOOK` | Slack incoming webhook URL for `/standup` |
| `ENABLE_PROMPT_CACHING_1H` | Enable 1h prompt cache |
| `ENABLE_EXPERIMENTAL_MCP_CLI` | Enable experimental MCP CLI |
| `CLAUDE_KIT_PYTHON` | Python interpreter the memory hooks run (needs `sentence-transformers` etc). Defaults to `/opt/homebrew/bin/python3`. Set this if your ML-deps Python lives elsewhere (pyenv, venv, Linux). |
| `CLAUDE_KIT_MODEL` | Default model for all kit background `claude -p` calls (contract extraction, discernment scoring, replay summaries). Defaults to `haiku`. |
| `CLAUDE_REPLAY_MODEL` | Override just the `session-replay.py` summary model. Falls back to `CLAUDE_KIT_MODEL`. |

---

## File Structure

```
~/.claude/
├── scripts/            Core automation scripts
│   ├── voice-menubar.py          Menu bar app + computer use agent
│   ├── voice-menubar.sh          start/stop/restart/status/logs for the menu bar LaunchAgent
│   ├── monitor_server.py         Live store-write monitor — HTTP + SSE backend (localhost:8787)
│   ├── monitor_stores.py         Read layer for the monitor (cursor tailing + snapshots)
│   ├── monitor.sh                start/stop/restart/status/logs/open for the monitor LaunchAgent
│   ├── session-contract.py       Session goal extraction (UserPromptSubmit hook)
│   ├── discernment-scorer.py     Response quality scoring (Stop hook)
│   ├── session-replay.py         End-of-session handoff doc (Stop hook)
│   ├── summarize.py              On-demand mid-session summary
│   ├── weekly.py                 Weekly retro from session replays
│   ├── search_sessions.py        Search replays (FTS5 + local vector, no API)
│   ├── standup.py                Daily standup generator
│   ├── daily_brief.py            Morning brief (PRs + sessions → overlay)
│   ├── health_check.py           Dependency + config checker
│   ├── auto-pr.py                PR description from replay + diff
│   ├── context-monitor.py        Status line (context % + Pomodoro)
│   ├── sprint_gate.py            Sprint-cadence gate for the sprint-update skill
│   ├── smart-compact.py          PreCompact hook
│   ├── db.py                     Shared pyturso schema (sessions.db + mental-model.db)
│   ├── embed.py                  Lazy all-MiniLM-L6-v2 wrapper (384-dim, CPU)
│   ├── index_session.py          Embed replay → sessions.db → inject [[wikilinks]]
│   ├── project_mental_model.py   Per-project knowledge base (--update / --query)
│   ├── knowledge.py              Central knowledge/insights store (facts + 💡 lessons)
│   ├── extract_insights.py       Session end → distil durable cross-project lessons
│   ├── retry_insight.py          Recovered retry → durable lesson
│   ├── memory_graph_dump.py      Kit stores → memory-graph.json knowledge graph (daily 6am)
│   ├── memory_mcp.py             kit-memory MCP (recall_sessions / _project / _knowledge)
│   ├── code_search_mcp.py        code-search MCP (search_code / index_repo)
│   └── agent_scratch_mcp.py      agent-scratch MCP (post_note / read_notes)
├── commands/           Slash commands (36 total)
├── agents/             Sub-agent definitions (12 total)
├── skills/             Skills (10 total)
├── session-replays/    Auto-generated session summaries (gitignored)
├── daily-brief-repos.json  Repos to scan for open PRs
├── settings.example.json
├── mcp.json
├── setup.sh
├── com.claude.voice-menubar.plist
├── com.claude.monitor.plist
├── com.claude.standup.plist
├── com.claude.daily-brief.plist
└── com.claude.memory-graph.plist
```

---

## Portability

No org-specific values in this repo. LaunchAgent plists use `CLAUDE_HOME` placeholders replaced by `setup.sh`. Live config (`settings.json`, `.env`) is gitignored.

To onboard at a new org: clone → copy `settings.example.json` → fill in values → `bash setup.sh`.
