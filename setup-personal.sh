#!/bin/bash
# Create an isolated personal Claude profile that runs this kit against a custom
# backend (e.g. OpenRouter) without touching the default ~/.claude work profile.
#
# The kit's scripts honor CLAUDE_CONFIG_DIR (see scripts/claude_home.py), so a
# profile launched with CLAUDE_CONFIG_DIR=<dir> keeps its own stores — sessions.db,
# knowledge.db, spend, projects, session-replays — separate from work.
#
# Usage:
#   bash setup-personal.sh [PROFILE_DIR]     # default: ~/.claude-personal
#   CCP_MODEL=deepseek/deepseek-v4-flash-0731 bash setup-personal.sh
#
# After it runs, add the ccp() launcher it prints to your shell rc, and put your
# backend env (ANTHROPIC_BASE_URL / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_API_KEY="")
# in the file ccp sources (default ~/.setup_open_llm).
set -euo pipefail

KIT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROFILE_DIR="${1:-$HOME/.claude-personal}"
MODEL="${CCP_MODEL:-deepseek/deepseek-v4-flash-0731}"
BACKEND_ENV="${CCP_BACKEND_ENV:-$HOME/.setup_open_llm}"
PYTHON="${CLAUDE_KIT_PYTHON:-/opt/homebrew/bin/python3}"

if [ "$PROFILE_DIR" = "$HOME/.claude" ]; then
    echo "refusing to target the work profile ~/.claude" >&2; exit 1
fi
mkdir -p "$PROFILE_DIR"

echo "Copying kit code + static assets into $PROFILE_DIR ..."
for item in scripts skills commands agents plugins; do
    [ -e "$KIT_DIR/$item" ] && cp -R "$KIT_DIR/$item" "$PROFILE_DIR/"
done
for f in setup.sh .gitignore dashboard.html claude.md; do
    [ -e "$KIT_DIR/$f" ] && cp "$KIT_DIR/$f" "$PROFILE_DIR/"
done
cp "$KIT_DIR"/*.example.json "$PROFILE_DIR/" 2>/dev/null || true
cp "$KIT_DIR"/*.plist "$PROFILE_DIR/" 2>/dev/null || true

# Never carry stores / caches / secrets into the fresh profile.
find "$PROFILE_DIR" \( -name '*.db' -o -name '*.db-shm' -o -name '*.db-wal' \
    -o -name '__pycache__' -o -name '.DS_Store' \) -prune -exec rm -rf {} + 2>/dev/null || true

if [ -e "$PROFILE_DIR/settings.json" ]; then
    echo "settings.json already exists — leaving it untouched."
else
    echo "Writing $PROFILE_DIR/settings.json ..."
    cat > "$PROFILE_DIR/settings.json" <<JSON
{
    "env": {
        "ENABLE_EXPERIMENTAL_MCP_CLI": "true",
        "CLAUDE_KIT_PYTHON": "$PYTHON",
        "CLAUDE_KIT_MODEL": "$MODEL",
        "CLAUDE_KIT_JUDGE_INHERIT_ENV": "1"
    },
    "statusLine": {
        "type": "command",
        "command": "python3 $PROFILE_DIR/scripts/context-monitor.py"
    },
    "hooks": {
        "PreCompact": [{"matcher": "", "hooks": [{"type": "command", "command": "python3 $PROFILE_DIR/scripts/smart-compact.py"}]}],
        "UserPromptSubmit": [{"matcher": "", "hooks": [
            {"type": "command", "command": "python3 $PROFILE_DIR/scripts/start-work-advisor.py"},
            {"type": "command", "command": "\${CLAUDE_KIT_PYTHON:-$PYTHON} $PROFILE_DIR/scripts/session-contract.py"}
        ]}],
        "PostToolUse": [
            {"matcher": "fetch|WebFetch|WebSearch|mcp__fetch__fetch", "hooks": [
                {"type": "command", "command": "\${CLAUDE_KIT_PYTHON:-$PYTHON} $PROFILE_DIR/scripts/knowledge_indexer.py", "timeout": 65}
            ]},
            {"matcher": "Edit|Write|MultiEdit", "hooks": [
                {"type": "command", "command": "\${CLAUDE_KIT_PYTHON:-$PYTHON} $PROFILE_DIR/scripts/auto_index.py", "timeout": 30}
            ]}
        ],
        "PreToolUse": [{"matcher": "Bash", "hooks": [
            {"type": "command", "command": "python3 $PROFILE_DIR/scripts/pre_commit_gate.py", "timeout": 10}
        ]}],
        "SessionStart": [
            {"matcher": "", "hooks": [
                {"type": "command", "command": "jq -r '.session_id' | tee $PROFILE_DIR/active-session-id"},
                {"type": "command", "command": "\${CLAUDE_KIT_PYTHON:-$PYTHON} $PROFILE_DIR/scripts/init_project_context.py", "timeout": 30},
                {"type": "command", "command": "python3 $PROFILE_DIR/scripts/worktree-autoclean.py", "timeout": 20},
                {"type": "command", "command": "\${CLAUDE_KIT_PYTHON:-$PYTHON} $PROFILE_DIR/scripts/session_start_index.py", "timeout": 10}
            ]},
            {"matcher": "compact|resume", "hooks": [
                {"type": "command", "command": "python3 $PROFILE_DIR/scripts/smart-compact.py"}
            ]}
        ],
        "Stop": [
            {"matcher": "", "hooks": [
                {"type": "command", "command": "python3 $PROFILE_DIR/scripts/discernment-scorer.py", "timeout": 45},
                {"type": "command", "command": "\${CLAUDE_KIT_PYTHON:-$PYTHON} $PROFILE_DIR/scripts/session-replay.py", "timeout": 120},
                {"type": "command", "command": "python3 $PROFILE_DIR/scripts/smart-compact.py", "timeout": 15}
            ]}
        ]
    },
    "mcpServers": {
        "code-search": {
            "type": "stdio",
            "command": "$PYTHON",
            "args": ["$PROFILE_DIR/scripts/code_search_mcp.py"],
            "env": {}
        }
    },
    "alwaysThinkingEnabled": true,
    "effortLevel": "high",
    "enableAllProjectMcpServers": false
}
JSON
fi

chmod +x "$PROFILE_DIR"/scripts/*.sh 2>/dev/null || true

cat <<EOF

Personal profile ready at: $PROFILE_DIR

1. Backend env — put your OpenRouter (or other) settings in $BACKEND_ENV:
     export ANTHROPIC_BASE_URL="https://openrouter.ai/api"
     export OPENROUTER_API_KEY="sk-or-..."
     export ANTHROPIC_AUTH_TOKEN="\$OPENROUTER_API_KEY"
     export ANTHROPIC_API_KEY=""            # must be explicitly empty
     export ANTHROPIC_MODEL="$MODEL"
     export ANTHROPIC_SMALL_FAST_MODEL="$MODEL"
   Then: chmod 600 $BACKEND_ENV

2. Add this launcher to your shell rc (subshell keeps creds out of the work \`claude\`):
     ccp() { ( export CLAUDE_CONFIG_DIR="$PROFILE_DIR"; source "$BACKEND_ENV"; claude "\$@" ); }

3. Run \`ccp\`. First launch = onboarding; do NOT log in with an Anthropic account
   (cached login would override the backend env). Kit judge hooks run on the backend
   model via CLAUDE_KIT_JUDGE_INHERIT_ENV=1.

Note: LaunchAgent daemons (com.claude.*) are NOT installed — their labels collide
with the work profile's. Install manually only if you stop the work ones.
EOF
