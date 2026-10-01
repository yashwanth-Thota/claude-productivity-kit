#!/bin/bash
# Run once after cloning to personalise plists with your $HOME path.
# Copy settings.example.json → settings.json and fill in your values first.
set -e

CLAUDE_DIR="$(cd "$(dirname "$0")" && pwd)"

for plist in "$CLAUDE_DIR"/com.claude.*.plist; do
    sed -i '' "s|CLAUDE_HOME|$HOME|g" "$plist"
    echo "Patched: $plist"
done

chmod +x "$CLAUDE_DIR"/scripts/*.sh 2>/dev/null || true

echo ""
echo "Next steps:"
echo "  1. cp $CLAUDE_DIR/settings.example.json $CLAUDE_DIR/settings.json"
echo "  2. Edit settings.json — fill in AWS_PROFILE, AWS_REGION, model IDs"
echo "  3. cp $CLAUDE_DIR/com.claude.voice-menubar.plist ~/Library/LaunchAgents/"
echo "     $CLAUDE_DIR/scripts/voice-menubar.sh start   # start/restart/stop/status/logs"
echo "  4. cp $CLAUDE_DIR/com.claude.monitor.plist ~/Library/LaunchAgents/"
echo "     $CLAUDE_DIR/scripts/monitor.sh start          # live store-write monitor → http://127.0.0.1:8787"
echo "  5. launchctl load ~/Library/LaunchAgents/com.claude.standup.plist"
echo "  6. cp $CLAUDE_DIR/com.claude.memory-graph.plist ~/Library/LaunchAgents/"
echo "     launchctl load ~/Library/LaunchAgents/com.claude.memory-graph.plist   # daily 6am memory-graph dump"
echo "  7. In ~/.mcp.json, set the memory server's env MEMORY_FILE_PATH=$HOME/.claude/memory-graph.json"
echo "     so the memory MCP serves the same graph the daily dump builds (and the monitor visualises)."
