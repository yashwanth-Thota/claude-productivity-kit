#!/usr/bin/env python3
"""Hermetic test for db.vector_search — native Turso vector ranking over a TEXT
embedding column (with pure-Python cosine fallback). Builds a throwaway sqlite
db so it runs whether or not pyturso is installed.

Run: python3 scripts/tests/test_vector_search.py
"""
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db as dbmod  # noqa: E402

passed = failed = 0


def check(name, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name}")


tmp = Path(tempfile.mkdtemp()) / "vs.db"
con = sqlite3.connect(str(tmp))
con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, title TEXT, embedding TEXT)")
con.executemany(
    "INSERT INTO t (title, embedding) VALUES (?, ?)",
    [
        ("east", json.dumps([1.0, 0.0, 0.0])),
        ("north", json.dumps([0.0, 1.0, 0.0])),
        ("east-ish", json.dumps([0.9, 0.1, 0.0])),
        ("no-vec", None),
    ],
)
con.commit()
con.close()

res = dbmod.vector_search(tmp, "t", [1.0, 0.0, 0.0], k=2, cols=("title",))

check("returns k results", len(res) == 2)
check("result shape is (distance, dict)",
      isinstance(res[0], tuple) and isinstance(res[0][1], dict))
check("nearest is the identical vector ('east')", res[0][1]["title"] == "east")
check("nearest distance ~0", res[0][0] < 1e-4)
check("second nearest is 'east-ish'", res[1][1]["title"] == "east-ish")
check("ordering is nearest-first", res[0][0] <= res[1][0])
check("NULL-embedding row excluded", all(r[1]["title"] != "no-vec" for r in res))

# distances agree with the reference pure-Python cosine
ref = dbmod.cosine_distance([1.0, 0.0, 0.0], json.dumps([0.9, 0.1, 0.0]))
check("distance matches reference cosine", abs(res[1][0] - ref) < 1e-4)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
