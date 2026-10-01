---
name: agent-setup
description: Scaffold a project-local agent team (dev/reviewer/testing/architect/data-expert, as warranted) grounded in whatever repo the skill is invoked from. Use when asked to "set up agents for this repo", "scaffold agents here", "create a dev/reviewer/testing agent for this project", or "/agent-setup". Always writes to the calling project's own `.claude/agents/`, never to `~/.claude/agents` — so repo- or company-specific agents never leak into the shared personal kit.
---

# Agent Setup

Generates a small set of specialized subagents for **the repo this skill is
invoked from**, and writes them to that repo's own `<project-root>/.claude/agents/`.
Nothing is ever written to `~/.claude/agents` by this skill — that directory is
the shared personal kit, and agent files describing a specific employer's
internal services, repo names, or absolute personal paths do not belong there.
If a place to centrally generate many of these is wanted, run this skill once
per project, from inside each project — not from the kit directory on another
project's behalf.

## STEP 0 — Ground the target (mandatory first step)

Resolve the project root for *this* invocation:

```bash
git rev-parse --show-toplevel 2>/dev/null || pwd
```

Everything below is scoped under `<project-root>/.claude/agents/`. Do not
substitute any other path, and do not special-case a path remembered from a
previous invocation or another project — re-resolve it every time.

If `<project-root>/.claude/agents/` already has files matching `<slug>-*.md`
(see STEP 2 for `slug`), list them and ask whether to refresh/add to the set
or leave it alone, rather than silently overwriting.

## STEP 1 — Investigate the repo

Before designing any agent, understand what it's actually for:

- Language/stack and build tool (`package.json`, `build.gradle`/`pom.xml`,
  `pyproject.toml`, `go.mod`, `Cargo.toml`, …)
- Test framework and convention (what `/write-tests` or the CI config already use)
- Existing `CLAUDE.md` / `AGENTS.md` / `docs/` — read it, don't duplicate it
- Whether the repo owns a database/migrations (Flyway, Alembic, Prisma, raw SQL dirs)
- Whether it's a single service or a monorepo with multiple distinct apps/packages
- If `graphify-out/graph.json` exists, prefer `graphify query`/`explain` over
  raw exploration for architecture questions

Keep this investigation proportional — a few targeted reads and greps, not a
full-repo audit.

## STEP 2 — Decide the role set

Derive `slug` from the repo's own directory/package name (kebab-case). It
should be the repo's real name — that's correct and expected, since the
generated files live inside that repo's own `.claude/`, not in the shared kit.

Default to the **minimum that earns its place**:

- `<slug>-dev` — implements features/fixes. Always include.
- `<slug>-reviewer` — reviews staged/uncommitted diffs before commit, read-only
  (Read/Grep/Glob/Bash, no Write/Edit). Always include.

Add only when the repo's own signals justify it — don't generate a role nobody
will use:

- `<slug>-architect` — when the repo is non-trivial enough that design/schema/API
  decisions benefit from a plan-before-code pass. Produces a plan only; never edits.
- `<slug>-testing` — when there's an established test framework/convention worth
  a dedicated agent (vs. the dev agent just writing its own tests inline).
- `<slug>-data-expert` — when the repo owns a database and migrations/backfills
  are a recurring concern.
- `<slug>-debugger` — for a production service where incident/root-cause work
  is distinct from feature work.
- `<slug>-overload` — a broad-read, small-edit generalist, only for a large or
  ambiguous monorepo where requests won't cleanly fit the other roles.

A small single-purpose repo often just needs `<slug>-dev` + `<slug>-reviewer`.
State which roles were chosen and why, one line each, before writing files.

## STEP 3 — Write the agents

One file per role: `<project-root>/.claude/agents/<slug>-<role>.md`. Follow
this kit's existing frontmatter convention (see `agents/backend-architect.md`
or `agents/code-reviewer.md` for the shape):

```markdown
---
name: <slug>-<role>
description: <what it's for + concrete trigger phrases, so it gets picked proactively>
tools: <minimum needed — e.g. Read, Grep, Glob, Bash for read-only roles; add Write, Edit for dev/testing>
model: sonnet
---

You are <role description> for <repo's real name> — <one line on what the
repo actually is, from STEP 1>. Always operate in `<resolved-project-root>` —
`cd` there first if invoked elsewhere.

<Role-specific operating instructions grounded in what STEP 1 actually found:
real package/module boundaries, the real test command, the real migration
convention — not generic boilerplate.>
```

Guardrails while writing:

- Use the project root resolved in STEP 0 for *this* invocation — never a
  path from memory, another project, or an example in this skill file.
- Ground instructions in what STEP 1 actually found (real commands, real
  directory names) — a generic agent that could describe any repo is a sign
  STEP 1 was skipped.
- Keep each agent single-purpose. If a description needs "and" to explain its
  job, split it into two agents instead.

## STEP 4 — Report back

List the agents created (path + one-line role), and the roles deliberately
skipped with why. Remind the user these files are local to this repo only —
whether to commit them is that repo's own decision, same as any other source
file there. Do not stage, commit, or push them yourself.

## Re-running

Re-running later (after the repo has grown, or conventions changed) should
refresh existing agents against STEP 1's current findings rather than leaving
them stale — ask before overwriting if the existing file has been hand-edited
since generation (no longer matches what this skill would currently produce).
