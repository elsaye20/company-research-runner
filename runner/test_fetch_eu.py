"""Offline test of the EU pull: fake site, local store. Usage: python -I test_fetch_eu.py"""
import sys, os, io, json, gzip, base64, zipfile, hashlib, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db, fetch_eu as E, merge_eu
from local_store import LocalStore
from drive_store import DriveStop

A, B, X = "A" * 18 + "01", "B" * 18 + "02", "X" * 18 + "03"
def pkg(lei, name="r.xhtml"):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z: z.writestr("p/reports/" + name, f'<html xmlns="x" xml:lang="EN"><xbrli:identifier scheme="http://standards.iso.org/iso/17442">{lei}</xbrli:identifier></html>' if lei else "<html/>")
    return b.getvalue()
site, index = {}, []
def add(lei, period, body, sha=None, country="GB", put=True):
    fxo = f"{lei}-{period}-ESEF-{country}-0"; url = f"/{lei}/{period}/ESEF/{country}/0/{lei}-{period}.zip"
    index.append({"attributes": dict(fxo_id=fxo, period_end=period, country=country, package_url=url, report_url=url + "/r.xhtml", sha256=sha or hashlib.sha256(body).hexdigest(), error_count=0, date_added="2026-01-01")})
    if put: site[url] = body
    return fxo
good = add(A, "2022-12-31", pkg(A)); badsha = add(A, "2023-12-31", pkg(A), "0" * 64); wrong = add(B, "2022-12-31", pkg(X))
gone = add(B, "2023-12-31", pkg(B), put=False); noid = add(B, "2024-12-31", pkg("")); nozip = add(A, "2024-12-31", b"not a zip")
noreport = add(A, "2025-12-31", pkg(A, "notes.txt")); add(A, "2021-12-20", pkg(A)); add(X, "2022-12-31", pkg(X)); add(A, "2022-06-30", pkg(A), country="UA")
def get(path):
    if path.startswith("/indexes/"): b = json.dumps({"data": index if "2022" in path else []}).encode(); return 200, str(len(b)), b
    return (200, str(len(site[path])), site[path]) if path in site else (404, None, b"")
tmp = tempfile.mkdtemp(); con = db.connect(":memory:"); con.executescript(E.EXTRA); comp = {l: [l, "GB", "LSE", "T", "Name"] for l in (A, B)}
assert E.build_expected(con, comp, get) == 7 and E.build_expected(con, comp, get) == 7
assert con.execute("SELECT count(*) FROM filing").fetchone()[0] == 7
st = LocalStore(os.path.join(tmp, "s"))
class Stop:
    def put(self, *a): raise DriveStop("x")
o, c = E.fetch_all(con, Stop(), 0, 1, get); assert o.startswith("STOP") and not c.get("stored"), (o, c)
o, c = E.fetch_all(con, st, 0, 1, get); assert o == "ok" and c["stored"] == 2, (o, c)
got = dict(con.execute("SELECT f.accession, d.status||'|'||coalesce(d.reason_code,'') FROM filing f JOIN document d ON d.filing_id=f.id"))
assert got[good] == got[noid] == "stored|" and got[gone] == "failed|HTTP 404"
for k, w in ((badsha, "sha256 differs"), (wrong, "LEI in the report differs"), (nozip, "does not open"), (noreport, "no report file")): assert w in got[k], got[k]
o, c = E.fetch_all(con, st, 0, 1, get); assert c == {}, c                       # nothing twice, failed ones wait for their date
def refuse(p): raise E.Refused("HTTP 403")
con.execute("UPDATE document SET status='expected' WHERE status='stored'"); con.commit()
assert E.fetch_all(con, st, 0, 1, refuse)[0].startswith("STOP: the site refused")
assert E.fetch_all(con, st, 0, 1, get)[1]["stored"] == 2                         # same content again: accepted, not overwritten
p = con.execute("SELECT path, bytes, md5 FROM document WHERE status='stored'").fetchall()
for path, n, m in p: b = open(os.path.join(tmp, "s", *path.split("/")), "rb").read(); assert len(b) == n and hashlib.md5(b).hexdigest() == m
assert E.verify_package(pkg(A), "3", hashlib.sha256(pkg(A)).hexdigest(), A)[1].startswith("truncated")
plan = os.path.join(tmp, "r.json")
for d, ok in (({"max_total": 50}, 1), ({"max_total": 51}, 0), ({"max_total": 0}, 0), ({"max_total": 0, "owner_ok": "D-099"}, 1)):
    json.dump({"minutes": 1, "owner_ok": "", **d}, open(plan, "w"))
    try: E.read_plan(plan); r = 1
    except SystemExit: r = 0
    assert r == ok, d
us = db.connect(":memory:")
us.execute("INSERT INTO filing(source,cik,accession,form) VALUES('sec',1,'0-1','10-K')"); us.execute("INSERT INTO document(filing_id,filename,status) VALUES(1,'a.htm','stored')"); us.commit()
before = (us.execute("SELECT * FROM filing WHERE source='sec'").fetchall(), us.execute("SELECT * FROM document WHERE filing_id=1").fetchall())
n = merge_eu.merge(us, con); cnt = lambda: [us.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("filing", "document", "filing_lei", "entity_lei", "run")]
one = cnt(); assert one[:4] == [8, 8, 7, 2], one
merge_eu.merge(us, con); assert cnt() == one
langs = dict(con.execute("SELECT f.accession, l.languages FROM filing f JOIN filing_lei l ON l.filing_id=f.id"))
assert langs[good] == "en" and langs[noid] == "not stated" and langs[gone] is None, langs
old = db.connect(":memory:"); old.executescript(E.EXTRA.replace(", languages TEXT", "")); E.ensure(old); E.ensure(old)     # an older copy gets the column, once
assert [r[1] for r in old.execute("PRAGMA table_info(filing_lei)")].count("languages") == 1
con.execute("UPDATE filing_lei SET languages=NULL"); assert E.fill_languages(con, st) == 2 and E.fill_languages(con, st) == 0
assert dict(con.execute("SELECT f.accession, l.languages FROM filing f JOIN filing_lei l ON l.filing_id=f.id")) == langs
con.execute("UPDATE filing_lei SET languages=NULL")
try: E.fill_languages(con, st, lambda s, i: b"other"); raise SystemExit("a changed file was accepted")
except RuntimeError: pass
assert before == (us.execute("SELECT * FROM filing WHERE source='sec'").fetchall(), us.execute("SELECT * FROM document WHERE filing_id=1").fetchall())
assert us.execute("SELECT count(*) FROM document d JOIN filing f ON f.id=d.filing_id JOIN filing_lei l ON l.filing_id=f.id WHERE d.status='stored' AND f.accession LIKE l.lei||'%'").fetchone()[0] == 2
print("ALL OK")
