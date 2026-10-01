# /start-work — Smart Worktree Session Starter

When invoked, follow this exact flow:

## 1. Read context

- Check if currently inside a git repo: `git rev-parse --show-toplevel`
- Get current branch: `git rev-parse --abbrev-ref HEAD`
- List active sessions on this repo: `python3 ~/.claude/scripts/session-manager.py list --repo <repo_root>`

## 2. Assess if a worktree is needed

Ask yourself:
- Is this read-only / exploratory work (questions, debugging, code review)? → **Skip worktree, just say so.**
- Is this a real task (implement, add, fix, refactor, build, migrate, etc.)? → **Create worktree.**
- Is the session already inside a worktree (cwd is under `.claude/worktrees/`)? → **Already isolated, say so and stop.**

If the intent is ambiguous, ask the user: *"Is this exploratory or are you starting development work?"*

## 3. Determine branch name

Branch format: `<ticket/fix/feat>-<description>` — **no `claude/` or `worktree` prefix.**

- If the user passed a name (e.g., `/start-work fix-payment-timeout`), use it as-is.
- Otherwise infer the prefix from context:
  - A ticket/issue key is mentioned (e.g. `CATLG-1234`) → `CATLG-1234-<description>` (keep the key's original case)
  - Bug/defect work → `fix-<description>`
  - Anything else (new feature, enhancement, refactor) → `feat-<description>`
- The `<description>` is short, lowercase, hyphenated (e.g. `feat-dark-mode`, `fix-payment-timeout`, `CATLG-1234-supplier-sync`).
- If you can't infer a sensible name, ask.

## 4. Check for conflicts

Look at active sessions from the registry. If another session is already on the same branch name, suggest an alternative (append `-2` or a short suffix).

## 5. Create the worktree

Create the branch and worktree with raw git so the branch name is exactly `<ticket/fix/feat>-<description>` with no prefix, then enter it by path:

```bash
git worktree add -b <branch> .claude/worktrees/<branch>
```

```
EnterWorktree(path: ".claude/worktrees/<branch>")
```

`<branch>` is the name from step 3 (e.g. `feat-dark-mode`). Do **not** use `EnterWorktree(name: ...)` — that path prefixes the branch with `claude/`. Entering by `path` keeps the branch clean and switches the session into the worktree.

## 6. Register the session

After the worktree is created, register it:

```bash
python3 ~/.claude/scripts/session-manager.py register \
  --repo <repo_root> \
  --branch <branch> \
  --worktree <worktree_path> \
  --task "<task description>"
```

## 7. Confirm to user

Print a clear summary:
```
✓ Worktree created
  Branch:   <branch>
  Path:     <worktree_path>
  Task:     <task>
  Sessions: <N> active on this repo

You're now isolated. Other sessions on this repo won't conflict.
Run /end-work when done to clean up and open a PR.
Merged worktrees are auto-removed on session start (branch kept).
```

## 8. Prime the new context

Run `/prime` to load project context into the new worktree session.

---

## Skip conditions (do not create worktree if):
- Already inside a worktree (cwd under `.claude/worktrees/`)
- Not in a git repo
- User explicitly says "no worktree" or "just exploring"
- Task is clearly read-only (explain, review, search, list, show, what, why, how)
