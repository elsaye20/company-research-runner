"""python -I runner/test_prune_db.py : prune_db.plan on made-up listings (no network)."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from prune_db import plan

bad = 0
def check(what, cond):
    global bad
    print(("ok   " if cond else "FAIL ") + what); bad |= not cond
def f(n, size=1): return {"id": "i" + n, "name": f"pull_{n}.sqlite", "size": str(size)}

L = [f("20261210_010000"), f("20261210_230000"), f("20261211_050000"), f("20261212_050000"), f("20261213_050000"),
     f("20261214_010000"), f("20261214_020000"), f("20261214_030000"), f("20261214_040000"),
     {"id": "e", "name": "pull_20261201_000000.sqlite", "size": "0"}, {"id": "x", "name": "notes.txt", "size": "5"}]
k, p = plan(L)
kn, pn = [x["name"][5:20] for x in k], [x["name"][5:20] for x in p]
check("newest 3 kept", kn[:3] == ["20261214_040000", "20261214_030000", "20261214_020000"])
check("one per older day: 14th (0100), 13th, 12th, 11th, 10th (2300)", kn[3:] == ["20261214_010000", "20261213_050000", "20261212_050000", "20261211_050000", "20261210_230000"])
check("only the older copy of 10th is pruned", pn == ["20261210_010000"])
check("empty reserve and foreign name are neither kept nor pruned", all(x["id"] not in ("e", "x") for x in k + p))
check("fewer than 3 copies: nothing pruned", plan(L[:2])[1] == [])
check("empty listing", plan([]) == ([], []))
sys.exit(bad)
