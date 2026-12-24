"""Put the EU pull's rows into the one database. Additive and idempotent; only rows of source filings.xbrl.org are written.
Run it only on the newest copy and only when no pull-us run is in progress. Usage: python -I merge_eu.py <pull.sqlite> <eu.sqlite>"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
from fetch_eu import SOURCE, ensure


def cols(con, table): return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]


def upsert(con, table, row, key):
    """Insert the row, or bring an existing one (same key) up to date. Returns its id when the table has one."""
    k = [c for c in key]; names = list(row)
    con.execute(f"INSERT INTO {table}({','.join(names)}) VALUES({','.join('?' * len(names))}) ON CONFLICT({','.join(k)}) DO UPDATE SET "
                + ",".join(f"{c}=excluded.{c}" for c in names if c not in k), list(row.values()))


def merge(dst, src):
    ensure(dst); ensure(src); n = {"filing": 0, "document": 0, "entity_lei": 0}
    with dst:
        runs = {}
        for r in src.execute("SELECT id,kind,started_at,ended_at,runner,counts,outcome,notes FROM run WHERE kind='fetch_eu'").fetchall():
            hit = dst.execute("SELECT id FROM run WHERE kind=? AND started_at=?", r[1:3]).fetchone()
            runs[r[0]] = hit[0] if hit else dst.execute("INSERT INTO run(kind,started_at,ended_at,runner,counts,outcome,notes) VALUES(?,?,?,?,?,?,?)", r[1:]).lastrowid
        c = cols(src, "entity_lei")
        for r in src.execute(f"SELECT {','.join(c)} FROM entity_lei").fetchall(): upsert(dst, "entity_lei", dict(zip(c, r)), ["lei"]); n["entity_lei"] += 1
        fc, lc, dc = ([x for x in cols(src, t) if x != "id"] for t in ("filing", "filing_lei", "document"))
        for r in src.execute(f"SELECT id,{','.join(fc)} FROM filing WHERE source=?", (SOURCE,)).fetchall():
            upsert(dst, "filing", dict(zip(fc, r[1:])), ["source", "accession"]); n["filing"] += 1
            fid = dst.execute("SELECT id FROM filing WHERE source=? AND accession=?", (SOURCE, r[1 + fc.index("accession")])).fetchone()[0]
            for l in src.execute(f"SELECT {','.join(lc)} FROM filing_lei WHERE filing_id=?", (r[0],)).fetchall():
                upsert(dst, "filing_lei", {**dict(zip(lc, l)), "filing_id": fid}, ["filing_id"])
            for d in src.execute(f"SELECT {','.join(dc)} FROM document WHERE filing_id=?", (r[0],)).fetchall():
                row = dict(zip(dc, d)); row["filing_id"] = fid; row["run_id"] = runs.get(row["run_id"])
                upsert(dst, "document", row, ["filing_id", "filename"]); n["document"] += 1
    return n


if __name__ == "__main__":
    if not all(map(os.path.isfile, sys.argv[1:3])): raise SystemExit("both databases must exist")
    print("merged", merge(db.connect(sys.argv[1]), db.connect(sys.argv[2])))
