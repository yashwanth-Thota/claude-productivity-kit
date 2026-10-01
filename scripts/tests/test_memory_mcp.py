#!/usr/bin/env python3
"""Hermetic test for memory_mcp._knowledge_line — insight rows render as lessons,
web facts keep their source annotation.

Run: python3 scripts/tests/test_memory_mcp.py
"""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
mm = importlib.import_module("memory_mcp")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


check("insight row rendered as a lesson",
      mm._knowledge_line({"fact": "drop stale goals", "source_type": "insight", "source_url": ""})
      == "💡 lesson: drop stale goals")
check("web fact keeps its source",
      mm._knowledge_line({"fact": "AgentFS is copy-on-write", "source_type": "web", "source_url": "https://turso"})
      == "AgentFS is copy-on-write  (https://turso)")
check("web fact without a source is bare",
      mm._knowledge_line({"fact": "a bare fact", "source_type": "web", "source_url": ""})
      == "a bare fact")
_src = (Path(__file__).resolve().parent.parent / "memory_mcp.py").read_text()
check("recall_knowledge advertises lessons in its description",
      "durable lessons learned in past sessions" in _src)
check("recall_knowledge queries source_type so it can distinguish lessons",
      '"source_type"' in _src and 'KNOWLEDGE_DB, "knowledge"' in _src)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
