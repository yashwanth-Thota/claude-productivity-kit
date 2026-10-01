#!/usr/bin/env python3
"""Hermetic tests for code_index pure helpers — line-window chunking (overlap,
boundaries) and FTS query sanitization.

Run: python3 scripts/tests/test_code_index.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import code_index as ci  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


# --- _iter_chunks ---
def chunks(n):
    return list(ci._iter_chunks([f"line{i}\n" for i in range(n)]))

check("empty file -> no chunks", chunks(0) == [])
one = chunks(30)
check("small file -> single chunk covering all", len(one) == 1 and one[0][0] == 1 and one[0][1] == 30)

big = chunks(100)
check("large file -> multiple chunks", len(big) >= 2)
check("first chunk starts at line 1", big[0][0] == 1)
check("first chunk is CHUNK_LINES long", big[0][1] == ci.CHUNK_LINES)
check("second chunk overlaps by OVERLAP", big[1][0] == ci.CHUNK_LINES - ci.OVERLAP + 1)
check("last chunk ends at n", big[-1][1] == 100)
check("chunk text matches line span", big[0][2].splitlines()[0] == "line0")

# --- _fts_terms ---
check("splits into OR terms", ci._fts_terms("login token handler") == "login OR token OR handler")
check("strips punctuation to words", ci._fts_terms("foo.bar(baz)") == "foo OR bar OR baz")
check("drops words <=2 chars", ci._fts_terms("a to be done") == "done")
check("empty query -> empty terms", ci._fts_terms("!! ?? a") == "")
check("caps 8 terms", ci._fts_terms(" ".join(f"word{i}" for i in range(20))).count(" OR ") == 7)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
