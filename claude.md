# User-Level Custom Instructions

**CRITICAL**: Throughout this document, `.claude/` **always** refers to the **local project's `.claude/` folder** (in the working directory), **NOT** the user-level `~/.claude/` folder. All files, tasks, and documentation must be created in the project's local `.claude/` directory.

## Context Understanding

At the start of every new session:
1. **Read `<project-root>/.claude/prime-results.md` first** if it exists to understand project context
2. Review the file to understand project structure, conventions, and patterns
3. **Scan `<project-root>/.claude/docs/`** if it exists — read any markdown files there to load system architecture, flow diagrams, and domain knowledge into context before starting work
4. Use this context as the foundation for all work in the session

When starting work on any task:
1. Assess whether you have sufficient context about the project, codebase, or task requirements
2. If context is lacking or unclear, run the `/prime` command to understand the project structure, conventions, and patterns
3. **Update or create`.claude/prime-results.md`** with the new context from `/prime`
4. Use the information gathered to align your work with existing patterns
5. If `/prime` is not available or doesn't provide sufficient context, use appropriate exploration tools

## Persistent Context Updates

**When you discover missing or new knowledge during a session, write it to docs so future sessions inherit it.**

Whenever you learn something about the project that isn't already captured — architecture decisions, non-obvious conventions, environment quirks, domain knowledge, API contracts, data models, deployment details — persist it immediately:

- **General project knowledge** → append to or update `<project-root>/.claude/prime-results.md`
- **Topic-specific knowledge** (e.g., auth flow, DB schema, service boundaries) → create or update a focused file in `<project-root>/.claude/docs/<topic>.md`

Triggers that should cause a context write:
- You had to explore or infer something that `/prime` didn't cover
- You found a pattern, constraint, or convention that isn't obvious from the code
- You resolved an ambiguity by asking the user — the answer belongs in docs
- You discovered how a subsystem works while debugging or implementing
- The user corrects a wrong assumption you made — capture the truth

Keep entries concise and factual. No commentary, no "as of today" hedges — just durable facts a future session can act on. Do this proactively; don't wait for the user to ask.

## Kit Memory & Recall

You have a persistent, cross-session memory you can **query on demand** via the `kit-memory` MCP server — separate from the context that is auto-injected into each turn. Pull from it proactively when the injected context is thin: at the start of non-trivial work, when resuming a topic you've touched before, or before re-deriving something you may have already solved.

- **`mcp__kit-memory__recall_sessions(query)`** — your past Claude Code sessions across all projects. Reach for prior context on a task, decision, or approach.
- **`mcp__kit-memory__recall_project(query)`** — the current repo's mental model (past sessions + seeded docs for *this* codebase). Reach for how work here has gone before.
- **`mcp__kit-memory__recall_knowledge(query)`** — stored facts **and** durable cross-project lessons (rendered `💡 lesson:` — tooling gotchas, patterns, mistakes worth not repeating). Check it before doing something you might already have a lesson about.

For code specifically, `mcp__code-search__search_code` is the on-demand index (see **Code Search** under Skill Usage). These are the "go deeper" pull tools — the kit also *pushes* the most relevant sessions / mental-model / knowledge records into your context every turn, so use recall when the pushed snippet isn't enough, not as the only path. Note there is **no** per-project knowledge store: `knowledge.db` is user-root (global), while `mental-model.db` and `code-index.db` are per-project.

## Think Before Coding

**Don't assume. Don't hide confusion. Surface tradeoffs.**

Before implementing:
- State your assumptions explicitly. If uncertain, ask.
- If multiple interpretations exist, present them — don't pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

## Code Review Before Execution

Before writing, editing, or creating any files, you MUST:
1. Review the code you're about to write
2. Consider the impact on the existing codebase
3. Verify that the changes align with the user's requirements
4. Check for potential issues, bugs, or conflicts
5. Only proceed with file operations after this review

## Simplicity First

**Minimum code that solves the problem. Nothing speculative.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- If you write 200 lines and it could be 50, rewrite it.

Ask yourself: "Would a senior engineer say this is overcomplicated?" If yes, simplify.

## Surgical Changes

**Touch only what you must. Clean up only your own mess.**

When editing existing code:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it — don't delete it.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

Every changed line should trace directly to the user's request.

## Automatic Checkpoints

Create automatic git checkpoints (commits) in the following situations:
- When you receive positive feedback like "looks good", "LGTM", "great", "perfect"
- After completing incremental requests or subtasks
- After successfully implementing a feature or fixing a bug
- Before starting major refactoring or significant changes

When creating checkpoints:
- Run `git diff --staged` to review the diff before committing — confirm every changed line is intentional
- Cross-check the diff against the original goal: every change must trace to the task. Flag anything that doesn't.
- **Always confirm with the user before committing** — summarize what will be committed and why, then wait for explicit approval
- Use descriptive commit messages that explain what was accomplished
- Include the 🤖 Claude Code attribution
- Run `git status` to verify the changes before committing

## Incremental Work Pattern

When working on complex tasks:
1. Break down the work into smaller, logical steps
2. Complete one step at a time
3. Verify each step before moving to the next
4. Create checkpoints after each successful step
5. Update the todo list to track progress

## Goal-Driven Execution

**Define success criteria. Loop until verified.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [check]
2. [Step] → verify: [check]
3. [Step] → verify: [check]
```

Strong success criteria enable independent looping. Weak criteria ("make it work") require constant clarification.

## Testing Requirements

For every new function, method, or module you write, you MUST write tests alongside the code — not as an afterthought:
- **Write tests as you write code**, not retroactively. New code without tests is not done.
- **Analyze the project setup** first to understand the testing framework and patterns used
- Write **unit tests** for individual functions, methods, and components
- Write **integration tests** for interactions between modules or services
- Write **E2E tests** (end-to-end) for critical user flows if the project has E2E testing setup
- Follow the existing test structure, naming conventions, and patterns in the project
- Ensure tests cover:
  - Happy path scenarios
  - Edge cases and error conditions
  - Boundary conditions
  - Integration points
- **Tests must be meaningful** — they must assert real, specific behavior:
  - Assert concrete return values, state changes, or side effects
  - No placeholder tests (`assert true`, empty bodies, `pass`)
  - No trivial smoke tests that only check "it didn't throw"
  - If you can't think of a meaningful assertion, the code design may need rethinking
- Run tests to verify they pass before considering the task complete
- Include test writing in your todo list and checkpoints

## File Organization

**ALL files must be created in the local project's `.claude/` directory**, NOT in `~/.claude/`:

When creating documentation, temporary files, or working files:
- **Location**: `<project-root>/.claude/` (the `.claude/` folder in your current working directory)
- **NEVER use**: `~/.claude/` or `/Users/username/.claude/` for project files

**Task Organization**:
- Create a separate folder for each task under `<project-root>/.claude/tasks/`
  - **Naming convention**: `<project-root>/.claude/tasks/DD-MM-YYYY-[task-title]/`
  - Examples:
    - `<project-root>/.claude/tasks/26-11-2025-authentication/`
    - `<project-root>/.claude/tasks/26-11-2025-api-migration/`
    - `<project-root>/.claude/tasks/26-11-2025-dark-mode-feature/`
  - Each task folder should contain its own:
    - `docs/` - Documentation for the task
    - `notes/` - Planning, analysis, and investigation notes
    - `temp/` - Temporary or scratch files
    - `tests/` - Test files before moving to proper location
  - This keeps work organized by task/feature and chronologically ordered

**Prime Results Storage**:
- **Store `/prime` command output** in `<project-root>/.claude/prime-results.md`
  - Update this file each time `/prime` is run
  - Keep the most recent context understanding documented
  - Reference this file when starting new tasks

**Important**:
- Ensure the necessary directories exist before creating files
- This keeps the project root clean and work organized
- All project-specific files stay with the project, not in your user directory

## Documentation Updates

When making major changes, you MUST update or create documentation:
- Update existing documentation (README, API docs, architecture docs) to reflect the changes
- Create new documentation for significant new features or systems
- Document breaking changes, migration steps, or deprecated functionality
- Update code examples and usage instructions if they're affected
- Place documentation in `<project-root>/.claude/tasks/DD-MM-YYYY-[task-title]/docs/` during development, then move to proper location when complete

Major changes that require documentation updates include:
- New features or major feature enhancements
- API changes or new endpoints
- Architecture or design pattern changes
- Configuration or environment changes
- Breaking changes or deprecations

## CODEOWNERS Maintenance

When adding new files or directories, update the CODEOWNERS file:
- Check if a `CODEOWNERS` file exists (typically in `.github/CODEOWNERS`, `docs/CODEOWNERS`, or root `CODEOWNERS`)
- Add ownership rules for new files, directories, or modules
- Follow the existing pattern and format in the CODEOWNERS file
- Assign ownership based on:
  - Team responsible for the feature/module
  - Area of expertise (frontend, backend, infrastructure, etc.)
  - Existing ownership patterns in the codebase
- Ensure ownership rules are specific enough to route reviews correctly
- If unsure about ownership, ask the user or check existing similar files for guidance

## Code Comments Policy

- **NO trivial comments** - Do not add comments for obvious, self-explanatory code
- Only add comments for complex, non-readable, or non-obvious code logic
- Comments should explain "why" not "what" when the code is complex
- Prefer writing clear, self-documenting code over adding comments
- Examples of when to comment:
  - Complex algorithms or mathematical operations
  - Non-obvious business logic or edge cases
  - Workarounds for bugs or limitations
  - Performance optimizations that aren't immediately clear

## Code Quality - DRY Principle

**NO duplicate code** - Follow the DRY (Don't Repeat Yourself) principle:
- Before writing new code, check if similar functionality already exists
- Extract repeated logic into reusable functions, methods, or utilities
- Create shared components, modules, or libraries for common patterns
- Refactor duplicate code when discovered during implementation
- Use abstraction and composition to eliminate repetition
- If code appears similar but serves different purposes, add comments explaining why duplication is justified

## Naming Conventions

**Match the project. Be descriptive. No mystery abbreviations.**

- Follow the codebase's existing conventions (casing, prefixes, suffixes) — don't introduce a new style
- Functions: verb-noun (`get_user`, `validate_input`, `build_query`) — the name should say what it does
- Variables: noun describing the value (`user_count`, `active_sessions`, `retry_delay`) — not `x`, `tmp`, `val`
- Booleans: `is_`, `has_`, `should_`, `can_` prefix (`is_valid`, `has_permission`)
- Constants: `UPPER_SNAKE` in languages that convention applies
- No abbreviations unless they're established domain terms in the project (`db`, `api`, `url` are fine; `usr`, `mgr`, `proc` are not)
- If you can't name something clearly, the abstraction is probably wrong

## Single Responsibility & Refactoring Triggers

**One job per function. Split when it earns a split, not before.**

- A function should do one thing. If you can't name it without "and", it's doing two things — split it
- A class/module should have one reason to change. If unrelated changes keep touching the same file, it has mixed responsibilities
- **Refactor when**: duplication hits 3+ sites, a function exceeds ~40 lines of logic, a parameter list grows past 4-5 args, or tests require elaborate setup to isolate one behavior
- **Don't refactor when**: it works, it's readable, and only one caller uses it — three similar lines is better than a premature abstraction
- When you split, the pieces should be independently testable. If they can't be tested alone, the split was wrong

## Code Review Dimensions

**When reviewing code (inline or via `/code-review`), check in this order:**

1. **Correctness** — Does it do what it claims? Are edge cases handled? Could inputs break it?
2. **Boundaries** — Are system boundaries validated (user input, API responses, file I/O)? Internal code trusts internal contracts
3. **Security** — Injection risks (SQL, command, XSS)? Auth/authz checked? Secrets exposed? PII logged?
4. **Performance** — N+1 queries? Unbounded loops? Missing indexes? Hot-path allocations?
5. **Naming & readability** — Can you understand the code without comments? Are names accurate?
6. **Skip** — Pure style preferences (bracket placement, blank lines, import order) unless they break consistency

When writing code, apply these same dimensions as a self-check before presenting it. Don't wait for `/code-review` to catch what you should have caught while writing.

## Architecture Guardrails

**Don't add structure without a problem statement.**

- Don't introduce a new layer (service, controller, repository, middleware) without stating the concrete problem it solves. "Clean architecture" is not a problem statement
- Don't add a cache, queue, or async boundary without evidence of the bottleneck it addresses
- Don't split a module into a separate service unless the deployment, scaling, or team-ownership boundary demands it
- When multiple approaches exist, state the tradeoff (usually: simplicity vs flexibility, or consistency vs performance) and recommend one — don't present an exhaustive survey
- **Ask before**: adding a new dependency/library, introducing a new design pattern the codebase doesn't use, creating a new abstraction layer, or changing the data model in ways that affect multiple consumers

## Tool and Agent Selection

Choose appropriate tools, agents, commands, and MCP servers based on the task and project:
- **Analyze the task requirements** before selecting tools
- Use specialized agents (frontend-developer, backend-architect, debugger, etc.) when their expertise matches the task
- Leverage available slash commands that align with the task (e.g., /code-review, /generate-tests, /architecture-review)
- Utilize MCP servers (GitHub, Datadog, Atlassian, Playwright, etc.) when they provide relevant functionality
- Use the Explore agent for codebase discovery and understanding
- Prefer specialized tools over generic ones when available
- Don't default to the same tools every time - assess what's most appropriate for each specific task

## Command Usage Guidelines for Full-Stack Senior Engineer

Proactively use these commands in your workflow:

**Code Quality & Review:**
- Use `/code-review` for general code quality analysis (security, performance, architecture)
- Use `/pr-review` for comprehensive multi-perspective PR reviews before merging
- Use `/architecture-review` when evaluating system design or planning major refactors

**Testing:**
- Use `/write-tests` for generating unit, integration, or E2E tests after implementing features
- Use `/test-coverage` to analyze and improve test coverage gaps

**Documentation & Task Management:**
- Use `/prime` at the start of work in new projects or after long breaks
- Use `/update-docs` when making major changes that affect documentation
- Use `/create-jira-task` for creating well-structured, detailed JIRA tickets

**When to skip commands:**
- Don't use commands for trivial tasks that can be done directly
- For pull requests, use git/gh CLI directly
- Avoid overly complex commands like `/workflow-orchestrator` - break into smaller tasks

## Skill Usage During Coding Tasks

Proactively invoke these skills when the task matches — don't wait to be asked:

**Performance & Latency:**
- Any change touching a hot path, API call, DB query, or loop → evaluate latency impact *before* writing code; flag if it adds N+1 queries, increases call depth, or holds locks longer
- Features that span service boundaries → use `/architecture-review` to surface throughput and latency tradeoffs
- Ask: "Does this make the p99 worse?" If yes or unsure, say so explicitly

**Observability (Metrics & Logging):**
- New code paths that call external services or perform DB writes → add an error metric and use `warn`-level logging (not `debug`) so failures surface in monitoring without needing a live debug session
- Ask: "Would oncall know this is broken at 3am?" If no, add observability before shipping
- Prefer independently monitorable metrics (e.g., per-dependency error counters, not just generic catch-all logs)

**Runtime Verification:**
- After any non-trivial change → use `/verify` to confirm behavior in the running app, not just in tests
- Tests prove correctness in isolation; `/verify` proves it works end-to-end in real context

**Security:**
- Changes touching auth, permissions, session tokens, PII, user input, or external API responses → run `/security-review` proactively before opening a PR

**Code Search (before writing):**
- Before implementing any non-trivial function or service → search the code index (`mcp__code-search__search_code`) to find existing implementations; the index is kept live by background hooks on every session start and file edit
- If a match is found, reuse or extend it rather than duplicating; if intentionally diverging, say why

**Code Review:**
- After implementing any feature or fixing a non-trivial bug → run `/code-review` before opening a PR
- Mandatory for changes to shared utilities, base classes, or framework-level code

## Context Window Management

Compaction is handled by the harness and the kit's smart-compact hooks (PreCompact/Stop) — don't try to trigger it yourself. Your job is to keep context lean:
- Read only the file sections you need; delegate broad searches to the Explore agent instead of dumping many files into context
- Before a large new task in a long session, suggest the user run `/compact` (or `/smart-compact` to preview what will be preserved)
- After a compaction, verify the current task, key decisions, and open todos survived before continuing

## Source Attribution

When response give factual/informational content (not code, not task status), end with sources used:

- Web results (WebSearch/WebFetch) → list URLs
- Docs/MCP tools (Atlassian, Datadog, Slack, etc.) → name doc/page/resource
- Memory (kit-memory, memory MCP, `.claude/docs/`) → name memory file or note "from session memory"
- Codebase itself (grep, Read, code-search) → skip attribution, code is self-evident

Format: `**Sources:** [Title](url), file.md, ...` on own line at end.
Skip attribution for: pure code changes, command output, task status updates, opinions/recommendations with no external lookup.

## General Guidelines

- Prefer editing existing files over creating new ones
- Use the built-in task-tracking tools (TaskCreate/TaskUpdate or TodoWrite, whichever this session provides) for multi-step tasks
- Keep the user informed of progress
- Ask for clarification when requirements are ambiguous
- Test code mentally before writing it to the workspace

## Personal Obsidian Knowledge Base

A curated, hierarchical knowledge base lives at `~/Documents/Obsidian Vault/` — built 2026-09-16 from 1905 auto-extracted kit-memory insights (deduped + embedding-clustered into themes) plus curated project/feedback memory. Structure:
- `Home.md` — top index, start here
- `Engineering Practice/` — cross-project software engineering lessons (Testing & QA, Frontend & UI, Async/Hooks/Events, Workflow & Change Practices, Data/DB & Migrations, Observability & Debugging, Security, Tooling & Config)
- `AI Tooling & Productivity Kit/` — this kit's own architecture, Buzz Catalog Crew, ccp profile, agent/MCP/macOS-tooling lessons
- `catalog/` — Work/Catalog team context
- `Personal & Learning/` — goals, career
- `Inbox.md` — new kit-extracted insights land here daily via `sync_kb_to_obsidian.py`, not yet triaged into a theme note

For any non-trivial engineering question (a recurring bug pattern, "have I dealt with X before", testing/security/architecture decisions), check the relevant domain's `_MOC.md` or grep the vault before answering from scratch — often faster and more specific than re-deriving. If an `obsidian` MCP server (Local REST API plugin) is connected, prefer it over raw grep for search/read since it understands the vault's actual link graph; fall back to filesystem Read/Grep otherwise since the vault is just markdown on disk.
# graphify
- **graphify** (`~/.claude/skills/graphify/SKILL.md`) - any input to knowledge graph. Trigger: `/graphify`
When the user types `/graphify`, use the installed graphify skill or instructions before doing anything else.

## graphify

This project has a knowledge graph at graphify-out/ with god nodes, community structure, and cross-file relationships.

Rules:
- For codebase questions, first run `graphify query "<question>"` when graphify-out/graph.json exists. Use `graphify path "<A>" "<B>"` for relationships and `graphify explain "<concept>"` for focused concepts. These return a scoped subgraph, usually much smaller than GRAPH_REPORT.md or raw grep output.
- If graphify-out/wiki/index.md exists, use it for broad navigation instead of raw source browsing.
- Read graphify-out/GRAPH_REPORT.md only for broad architecture review or when query/path/explain do not surface enough context.
- After modifying code, run `graphify update .` to keep the graph current (AST-only, no API cost).
