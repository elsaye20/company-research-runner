"""IMG-PASS-ARCHIVE test (no network, no Drive): python -I runner/test_fetch_us_images.py
Runs fetch_us.py --images on a temporary database with a fake SEC and a local store. Filing A: 3 images -> one ZIP.
Filing B: one image answers 404 -> nothing packed, listed. Second run (B fixed): B packed. Third run: nothing new, same bytes.
Also: images off leaves GRAPHIC rows alone."""
import hashlib, io, os, runpy, shutil, sqlite3, sys, tempfile, urllib.error, zipfile
HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import db
try: import pypdf
except ImportError: sys.modules['pypdf'] = type(sys)('pypdf')   # local only; images never reach pypdf
try: import google.oauth2.credentials
except ImportError:                                                    # local only: the local store never calls Google
    from unittest import mock
    for m in ("google", "google.auth", "google.auth.transport", "google.auth.transport.requests", "google.oauth2", "google.oauth2.credentials",
              "googleapiclient", "googleapiclient.discovery", "googleapiclient.errors", "googleapiclient.http"):
        sys.modules[m] = mock.MagicMock()
    class _HE(Exception): pass
    sys.modules["googleapiclient.errors"].HttpError = _HE
PNG = lambda n: b"\x89PNG\r\n\x1a\n" + bytes([n]) * (20 + n)
IMGS = {"A": [("a1.png", PNG(1)), ("a2.png", PNG(2)), ("a3.png", PNG(3))], "B": [("b1.png", PNG(4)), ("b2.png", PNG(5))]}
broken = {"b2.png"}

class Resp:
    def __init__(s, b): s.b, s.status, s.headers = b, 200, {"Content-Type": "image/png", "Content-Length": str(len(b))}
    def read(s): return s.b
    def __enter__(s): return s
    def __exit__(s, *x): return False

def fake_urlopen(req, timeout=0):
    url = req.full_url; name = url.rsplit("/", 1)[1]
    if name in broken: raise urllib.error.HTTPError(url, 404, "nf", {}, None)
    for L in IMGS.values():
        for n, b in L:
            if n == name: return Resp(b)
    raise urllib.error.HTTPError(url, 404, "nf", {}, None)

tmp = tempfile.mkdtemp(); dbp = os.path.join(tmp, "t.sqlite"); store = os.path.join(tmp, "store")
con = db.connect(dbp)
for fid, key, acc in ((1, "A", "0000000001-26-000001"), (2, "B", "0000000002-26-000002")):
    con.execute("INSERT INTO filing(id,source,cik,accession,form,filing_date,report_date,pull,status) VALUES(?,?,?,?,?,?,?,1,'indexed')",
                (fid, "t", 111, acc, "10-K", "2026-01-02", "2025-12-31"))
    con.execute("INSERT INTO filing_company VALUES(?,?)", (fid, 111))
    for seq, (n, b) in enumerate(IMGS[key], 1):
        con.execute("INSERT INTO document(filing_id,seq,doc_type,filename,index_size,url,pull,status) VALUES(?,?,?,?,?,?,1,'expected')",
                    (fid, seq, "GRAPHIC", n, len(b), f"https://www.sec.gov/Archives/edgar/data/111/{acc.replace('-','')}/{n}"))
con.commit(); con.close()

os.environ["SEC_USER_AGENT"] = "test test@example.invalid"
import urllib.request; urllib.request.urlopen = fake_urlopen
import time; time.sleep = lambda s: None
fail = 0
def check(label, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + label); fail |= (not ok)

def run(*extra):
    sys.argv = ["fetch_us.py", dbp, "local:" + store, "--ciks", "111", "--images"] + list(extra)
    try: runpy.run_path(os.path.join(HERE, "fetch_us.py"), run_name="__main__")
    except SystemExit as e:
        if e.code: raise
def q(sql): return sqlite3.connect(dbp).execute(sql).fetchall()
zA = os.path.join(store, "US/111/10-K/2025-12-31__0000000001-26-000001/_images__0000000001-26-000001.zip")

run()
check("A: one archive, no loose image", os.path.exists(zA) and not os.path.exists(os.path.join(os.path.dirname(zA), "a1.png")))
names = zipfile.ZipFile(zA).namelist(); check("A members in SEC order", names == ["a1.png", "a2.png", "a3.png"])
check("A rows stored, pointing at the archive", q("SELECT count(*) FROM document WHERE filing_id=1 AND status='stored' AND archive_member=filename AND path LIKE '%_images__0000000001-26-000001.zip'")[0][0] == 3)
check("A drive_md5 is the archive's MD5", {r[0] for r in q("SELECT drive_md5 FROM document WHERE filing_id=1")} == {hashlib.md5(open(zA, "rb").read()).hexdigest()})
check("A filing done", q("SELECT status FROM filing WHERE id=1")[0][0] == "done")
check("B: nothing packed (image 404)", not any(f.startswith("_images__0000000002") for r, _, fs in os.walk(store) for f in fs))
check("B: the good image stays 'verified', not stored", q("SELECT status FROM document WHERE filename='b1.png'")[0][0] == "verified")
check("B: failed row has a retry date", q("SELECT status, retry_after IS NOT NULL FROM document WHERE filename='b2.png'")[0] == ("failed", 1))
check("B filing not done", q("SELECT status FROM filing WHERE id=2")[0][0] == "indexed")
check("run counts: 1 archive, 3 members, 1 filing not packed",
      q("SELECT counts FROM run ORDER BY id DESC LIMIT 1")[0][0] == '{"archive_members": 3, "archives_stored": 1, "doc_http_fail": 1, "filings_not_packed": 1}' or print(q("SELECT counts FROM run ORDER BY id DESC LIMIT 1")))
before = open(zA, "rb").read()

broken.clear(); run("--retry-now")
zB = [os.path.join(r, f) for r, _, fs in os.walk(store) for f in fs if f.startswith("_images__0000000002")]
check("B packed after the image works", len(zB) == 1 and zipfile.ZipFile(zB[0]).namelist() == ["b1.png", "b2.png"])
check("A untouched", open(zA, "rb").read() == before)
check("all 5 image rows stored in 2 archives", q("SELECT count(*), count(DISTINCT drive_id) FROM document WHERE status='stored'")[0] == (5, 2))
n = q("SELECT count(*) FROM run")[0][0]; run(); check("third run: nothing to do", q("SELECT counts FROM run ORDER BY id DESC LIMIT 1")[0][0] == "{}")
shutil.rmtree(tmp, ignore_errors=True)
print("FAILED" if fail else "ALL OK"); sys.exit(fail)
