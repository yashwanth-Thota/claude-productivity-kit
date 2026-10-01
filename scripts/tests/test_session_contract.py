#!/usr/bin/env python3
"""Hermetic tests for session-contract: a conversational session that later turns
into real work UPGRADES its skipped contract instead of staying "general
conversation / unspecified" forever.

No network — extract_contract and the context fetchers are stubbed.
Run: python3 scripts/tests/test_session_contract.py
"""
import importlib, io, json, os, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sc = importlib.import_module("session-contract")

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1; print(f"  ✓ {name}")
    else:
        failed += 1; print(f"  ✗ {name}")


def run_main(payload):
    os.environ.pop("CLAUDE_KIT_CHILD", None)
    old_in, old_out = sys.stdin, sys.stdout
    sys.stdin = io.StringIO(json.dumps(payload))
    out = io.StringIO(); sys.stdout = out
    try:
        sc.main()
    except SystemExit:
        pass
    finally:
        sys.stdin, sys.stdout = old_in, old_out
    return out.getvalue()


def _boom(_):
    raise AssertionError("extract_contract should not be called here")


with tempfile.TemporaryDirectory() as d:
    sc.CONTRACTS_DIR = Path(d)
    # neutralise the network/subprocess context fetchers
    sc.get_mental_model_context = lambda p, cwd: ""
    sc.get_knowledge_context = lambda p: ""
    sc.get_session_memory_context = lambda p: ""

    # 1) conversational opener → skipped contract
    SID = "S1"
    run_main({"session_id": SID, "prompt": "what is the difference between TCP and UDP exactly?"})
    c = json.loads((Path(d) / f"{SID}.json").read_text())
    check("conversational opener saved as skipped/general",
          c.get("_skipped") is True and c.get("product") == "unspecified")

    # 2) later task-intent message → upgrade to a real contract + inject it
    sc.extract_contract = lambda prompt: {
        "product": "add retry with exponential backoff", "process": "TDD",
        "performance": "concise", "effort": "normal",
        "domain_keywords": ["retry", "backoff", "api"], "session_title": "Retry backoff"}
    out = run_main({"session_id": SID,
                    "prompt": "implement a retry with exponential backoff for the API client"})
    c2 = json.loads((Path(d) / f"{SID}.json").read_text())
    check("skipped contract upgraded on task-intent message",
          not c2.get("_skipped") and c2.get("product") == "add retry with exponential backoff")
    check("upgrade injects the new contract as additionalContext",
          "add retry with exponential backoff" in out and "additionalContext" in out)
    check("upgraded contract initialises a one-item active goal checklist",
          len(c2.get("goals", [])) == 1 and c2["goals"][0]["status"] == "active"
          and c2["goals"][0]["product"] == "add retry with exponential backoff")

    # 3) conversational follow-up on a skipped session does NOT upgrade
    SID2 = "S2"
    run_main({"session_id": SID2, "prompt": "can you explain how vector search works under the hood?"})
    sc.extract_contract = _boom  # must not be called
    out2 = run_main({"session_id": SID2, "prompt": "and what about approximate nearest neighbor indexes?"})
    c3 = json.loads((Path(d) / f"{SID2}.json").read_text())
    check("conversational follow-up stays skipped (no extraction, no output)",
          c3.get("_skipped") is True and out2.strip() == "")

    # 4) task-intent but the extractor still yields unspecified product → no upgrade
    SID3 = "S3"
    run_main({"session_id": SID3, "prompt": "what's the best way to structure this codebase overall?"})
    sc.extract_contract = lambda prompt: {"product": "unspecified", "process": "unspecified",
                                          "performance": "unspecified", "effort": "normal",
                                          "domain_keywords": [], "session_title": "x"}
    run_main({"session_id": SID3, "prompt": "refactor the whole thing to be more modular please now"})
    c4 = json.loads((Path(d) / f"{SID3}.json").read_text())
    check("no upgrade when extracted product is still unspecified", c4.get("_skipped") is True)

    # 5) conversational opener on a repo WITH an index → hint emitted despite _skipped
    import unittest.mock as _mock2, subprocess as _sp
    SID4 = "S4"
    completed4 = _mock4 = _mock2.MagicMock()
    completed4.returncode = 0
    completed4.stdout = "/fake/root\n"
    # create a fake code-index.db so _code_index_hint returns a hint
    (Path(d) / "code-index.db").touch()  # reuse temp dir as fake root
    original_hint = sc._code_index_hint
    sc._code_index_hint = lambda cwd: "## Code Search Available\nPrefer `mcp__code-search__search_code` over grep"
    out4 = run_main({"session_id": SID4, "prompt": "where in code is languageMismatch used and what does it do?", "cwd": d})
    sc._code_index_hint = original_hint
    check("conversational opener with index → hint injected even on _skipped session",
          "mcp__code-search__search_code" in out4 and "additionalContext" in out4)

    # 6) high drift + task intent → re-extracts and updates contract (not just warns)
    SID5 = "S5"
    # Restore extract_contract (earlier tests patched it to _boom or unspecified stub)
    sc.extract_contract = __import__("session-contract", fromlist=["extract_contract"]).extract_contract if False else \
        (lambda p: {"product": "implement retry with exponential backoff for payment API client",
                    "process": "unspecified", "performance": "unspecified", "effort": "normal",
                    "domain_keywords": ["payment", "api", "retry", "exponential", "backoff", "client", "resilience"],
                    "session_title": "Retry backoff for payment API"})
    # Seed with a real contract (keywords must have ≥3 to trigger drift path)
    run_main({"session_id": SID5, "prompt": "implement retry with exponential backoff for the payment API client now"})
    c5_orig = json.loads((Path(d) / f"{SID5}.json").read_text())
    # Patch extract_contract to return a clearly different new contract
    sc.extract_contract = lambda p: {
        "product": "fix transcription hotkey accessibility", "process": "debug",
        "performance": "concise", "effort": "normal",
        "domain_keywords": ["hotkey", "accessibility", "transcribe", "whisper", "python"],
        "session_title": "Fix transcription hotkey"}
    # Send a high-drift task-intent prompt
    out5 = run_main({"session_id": SID5,
                     "prompt": "fix the transcription hotkey in voice-menubar it stopped working after python upgrade"})
    c5_new = json.loads((Path(d) / f"{SID5}.json").read_text())
    check("high-drift task-intent re-points the active goal",
          c5_new.get("product") == "fix transcription hotkey accessibility")
    check("re-extracted contract injected as additionalContext",
          "fix transcription hotkey accessibility" in out5 and "additionalContext" in out5)
    check("old contract product is gone from the injected context",
          "retry with exponential backoff" not in out5)
    check("drift APPENDS to the checklist (2 goals, not a replacement)",
          len(c5_new.get("goals", [])) == 2)
    check("prior goal retired to done, new goal active",
          c5_new["goals"][0]["status"] == "done"
          and c5_new["goals"][-1]["status"] == "active"
          and c5_new["goals"][-1]["product"] == "fix transcription hotkey accessibility")
    check("done goal keeps its history in the checklist",
          "retry" in (c5_new["goals"][0]["product"] or "").lower())

    # 7) code-index hint injected when code-index.db present, absent when missing
    import tempfile as _tmp
    with _tmp.TemporaryDirectory() as td:
        td_path = Path(td)
        # no DB → no hint
        hint_none = sc._code_index_hint(str(td_path))
        check("no hint when code-index.db absent", hint_none == "")
        # create the DB → hint present
        (td_path / ".claude").mkdir()
        (td_path / ".claude" / "code-index.db").touch()
        # patch _git_root equivalent: _code_index_hint runs git, mock it
        import unittest.mock as _mock
        completed = _mock.MagicMock()
        completed.returncode = 0
        completed.stdout = str(td_path) + "\n"
        with _mock.patch("subprocess.run", return_value=completed):
            hint_present = sc._code_index_hint(str(td_path))
        check("hint injected when code-index.db exists",
              "mcp__code-search__search_code" in hint_present)
        check("hint tells Claude not to follow search with broad grep",
              "grep" in hint_present and "Do NOT" in hint_present and "authoritative" in hint_present)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
