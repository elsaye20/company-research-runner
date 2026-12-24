"""filings.xbrl.org fetcher (card EU-PULL): yearly index files -> expected list -> report package -> verify -> store.

Rules: header D-042, sent to filings.xbrl.org only; one request at a time, starts at least 2 s apart (robots Crawl-delay 2);
HTTP 401/403/429 stops the run (a refusal is not worked around). A package reaches 'stored' only when its SHA-256 equals the
index's own, it opens, and Drive's MD5 equals the downloaded bytes'. The log is public: it prints counts, never companies.
Companies come from the environment variable EU_LEIS (base64 of gzip of TSV: lei, country, exchange, ticker, name).
Order: by SHA-256 of the filing id, so the first N of the list are also a random sample of it.
Rows go to a database of their own with the same schema (merge_eu.py puts them into the one database when no US run is on).
Usage: python -I fetch_eu.py <eu.sqlite> <drive:|local:dir> <eu_run.cfg>
eu_run.cfg (JSON): {"max_total": 50, "minutes": 25, "owner_ok": ""}; more than 50 needs owner_ok = the decision that allows it."""
import sys, os, re, io, json, time, gzip, base64, csv, zlib, zipfile, hashlib, datetime, http.client, urllib.request, urllib.error, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
from drive_store import DriveStop

HOST = "filings.xbrl.org"
UA = "company-research-runner (+https://github.com/elsaye20/company-research-runner)"
GAP = 2.0
SINCE, YEARS = "2021-12-21", range(2021, 2027)
SOURCE = "filings.xbrl.org"
MEASURE_MAX = 50
MAX_UNPACKED = 3_000_000_000
EXTRA = """
CREATE TABLE IF NOT EXISTS entity_lei (lei TEXT PRIMARY KEY, name TEXT, country TEXT, exchange TEXT, ticker TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS filing_lei (filing_id INTEGER PRIMARY KEY REFERENCES filing(id), lei TEXT, country TEXT,
  date_added TEXT, index_sha256 TEXT, index_errors INTEGER, report_url TEXT, fetch_secs REAL, store_secs REAL, languages TEXT);
"""


def ensure(con):
    """The EU tables; a copy made before the languages column gets it."""
    con.executescript(EXTRA)
    if "languages" not in [r[1] for r in con.execute("PRAGMA table_info(filing_lei)")]: con.execute("ALTER TABLE filing_lei ADD COLUMN languages TEXT")
    con.commit()


class Refused(Exception):
    """The site refused us: stop, do not work around."""


class SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or u.hostname != HOST:
            raise urllib.error.HTTPError(req.full_url, code, "redirect to another host refused", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_open = urllib.request.build_opener(SameHost).open
_last, requests = [0.0], [0]


def get(path):
    """(status, content-length header, body). Retries server and network errors; never a refusal."""
    url = f"https://{HOST}" + urllib.parse.quote(path, safe="/%")
    for i in range(4):
        w = GAP - (time.monotonic() - _last[0])
        if w > 0: time.sleep(w)
        _last[0] = time.monotonic(); requests[0] += 1
        try:
            with _open(urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Encoding": "identity"}), timeout=120) as r:
                return r.status, r.headers.get("Content-Length"), r.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 429): raise Refused(f"HTTP {e.code}")
            if e.code < 500 or i == 3: return e.code, None, b""
        except (OSError, http.client.HTTPException):
            if i == 3: return 599, None, b""
        time.sleep(10 * (i + 1))


def companies():
    raw = gzip.decompress(base64.b64decode(os.environ["EU_LEIS"])).decode("utf-8")
    return {r[0]: r for r in csv.reader(io.StringIO(raw), delimiter="\t")}


def build_expected(con, comp, get=get):
    """The expected list from the site's own yearly index files. Additive and idempotent."""
    n = 0
    for lei, r in comp.items():
        con.execute("INSERT OR REPLACE INTO entity_lei VALUES(?,?,?,?,?,?)", (lei, r[4], r[1], r[2], r[3], db.now()))
    for y in YEARS:
        st, clen, body = get(f"/indexes/filings-{y}.json")
        if st != 200 or (clen and int(clen) != len(body)): raise RuntimeError(f"index {y}: HTTP {st}, {len(body)} of {clen} bytes")
        for d in json.loads(body)["data"]:
            a = d["attributes"]; fxo, pe = a["fxo_id"], a.get("period_end") or ""
            if pe < SINCE or a["country"] == "UA" or fxo[:20] not in comp: continue
            n += 1; url = a.get("package_url")
            con.execute("""INSERT OR IGNORE INTO filing(source,accession,form,report_date,primary_doc,is_xbrl,pull,not_pulled_reason,status,updated_at)
                VALUES(?,?,?,?,?,1,?,?,'expected',?)""", (SOURCE, fxo, fxo.split("-")[-3], pe, (a.get("report_url") or "").rsplit("/", 1)[-1] or None,
                1 if url else 0, None if url else "no package in the index", db.now()))
            fid = con.execute("SELECT id FROM filing WHERE source=? AND accession=?", (SOURCE, fxo)).fetchone()[0]
            con.execute("INSERT OR IGNORE INTO filing_lei(filing_id,lei,country,date_added,index_sha256,index_errors,report_url) VALUES(?,?,?,?,?,?,?)",
                        (fid, fxo[:20], a["country"], a.get("date_added"), a.get("sha256"), a.get("error_count"), a.get("report_url")))
            if url:
                con.execute("""INSERT OR IGNORE INTO document(filing_id,seq,doc_type,filename,description,url,pull,status,updated_at)
                    VALUES(?,1,'ESEF-PACKAGE',?,'report package',?,1,'expected',?)""", (fid, url.rsplit("/", 1)[-1], url, db.now()))
    con.commit()
    return n


IDENT = re.compile(rb"<(?:[\w.-]+:)?identifier\b[^>]*>\s*([^<\s]+)\s*</")


def verify_package(body, clen, want_sha, lei):
    """(ok, what was proven)."""
    if not body: return False, "empty"
    if clen and int(clen) != len(body): return False, f"truncated: {len(body)} of Content-Length {clen}"
    got = hashlib.sha256(body).hexdigest()
    if not want_sha: return False, "index gives no sha256"
    if got != want_sha.lower(): return False, "sha256 differs from the index"
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED: return False, "unpacked size over the limit"
            bad = z.testzip()
            if bad: return False, "damaged member in the package"
            reports = [i for i in z.infolist() if i.filename.lower().endswith((".xhtml", ".html", ".htm", ".xbrl")) and i.file_size]
            if not reports: return False, "no report file in the package"
            ids = set()
            for i in reports: ids |= set(IDENT.findall(z.read(i)))
    except (zipfile.BadZipFile, zlib.error, NotImplementedError, RuntimeError, EOFError) as e:
        return False, f"does not open: {type(e).__name__}"
    size = "size=Content-Length" if clen else "size: no Content-Length sent"
    base = f"{size}; sha256=index; opens, {len(reports)} report file(s), all CRCs good; "
    if lei.encode() in ids: return True, base + "LEI in the report = record"
    if not ids: return True, base + "no entity identifier found in the report: identity rests on the index path and sha256"
    return False, base + "LEI in the report differs from the record"


def languages(body):
    """The language tags on the root element of the report files themselves (D-002: English or not is recorded, never guessed), or 'not stated'."""
    tags = set()
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        for i in z.infolist():
            if i.filename.lower().endswith((".xhtml", ".html", ".htm")) and i.file_size:
                with z.open(i) as f: m = re.search(rb"<(?:\w+:)?html\b[^>]*>", f.read(200_000))
                m = m and re.search(rb"""\s(?:xml:)?lang\s*=\s*["']([^"']+)["']""", m.group(0))
                if m: tags.add(m.group(1).decode("ascii", "replace").strip().lower())
    return ";".join(sorted(tags)) or "not stated"


def read_back(store, sid):
    if hasattr(store, "svc"): return store.svc.files().get_media(fileId=sid).execute(num_retries=5)
    with open(sid, "rb") as f: return f.read()


def fill_languages(con, store, read=read_back):
    """Filings stored before the language was recorded: read back from the store, MD5 checked, tag recorded."""
    n = 0
    for fid, sid, md5 in con.execute("""SELECT f.id, d.drive_id, d.md5 FROM filing f JOIN document d ON d.filing_id=f.id JOIN filing_lei l ON l.filing_id=f.id
        WHERE f.source=? AND d.status='stored' AND l.languages IS NULL""", (SOURCE,)).fetchall():
        body = read(store, sid)
        if hashlib.md5(body).hexdigest() != md5: raise RuntimeError("a stored package read back differs from its MD5")
        con.execute("UPDATE filing_lei SET languages=? WHERE filing_id=?", (languages(body), fid)); con.commit(); n += 1
    return n


def path_for(lei, form, period, fxo, fn):
    s = lambda x: re.sub(r"[^A-Za-z0-9._-]+", "_", x)
    return f"EU/{s(lei)}/{s(form)}/{period}__{s(fxo)}/{s(fn)}"


def retry_date(days): return (datetime.date.today() + datetime.timedelta(days=days)).isoformat()


def order(fxo): return hashlib.sha256(fxo.encode()).hexdigest()


def fetch_all(con, store, max_total, minutes, get=get):
    """Work through the first max_total filings of the fixed order. Returns (outcome, counts)."""
    ct, t0, today = {}, time.monotonic(), datetime.date.today().isoformat()
    bump = lambda k: ct.__setitem__(k, ct.get(k, 0) + 1)
    run_id = db.start_run(con, "fetch_eu", os.environ.get("RUNNER", "local")); outcome = "ok"
    todo = sorted(con.execute("""SELECT f.accession, f.id, f.form, f.report_date, l.lei, l.index_sha256, d.id, d.filename, d.url, d.status, d.retry_after
        FROM filing f JOIN filing_lei l ON l.filing_id=f.id JOIN document d ON d.filing_id=f.id WHERE f.source=? AND f.pull=1 AND d.pull=1""",
        (SOURCE,)).fetchall(), key=lambda r: order(r[0]))
    if max_total: todo = todo[:max_total]
    try:
        for fxo, fid, form, period, lei, sha, did, fn, url, status, retry in todo:
            if status == "stored" or (status == "failed" and (retry or "") > today): continue
            if time.monotonic() - t0 > minutes * 60: outcome = "time limit (will resume)"; break
            def fail(reason, days, kind):
                con.execute("UPDATE document SET status='failed', reason_code=?, retry_after=?, updated_at=? WHERE id=?", (reason, retry_date(days), db.now(), did))
                con.execute("UPDATE filing SET status='failed', reason_code=?, retry_after=?, updated_at=? WHERE id=?", (reason, retry_date(days), db.now(), fid))
                con.commit(); bump(kind)
            con.execute("UPDATE document SET status='attempted', run_id=?, updated_at=? WHERE id=?", (run_id, db.now(), did)); con.commit()
            t = time.monotonic(); st, clen, body = get(url); secs = time.monotonic() - t
            con.execute("UPDATE document SET http_status=?, received_bytes=? WHERE id=?", (st, len(body), did))
            if st != 200: fail(f"HTTP {st}", 1 if st >= 500 else 30, "http_fail"); continue
            md5 = hashlib.md5(body).hexdigest()
            con.execute("""UPDATE document SET status='downloaded', bytes=?, md5=?, sha256=?, received_md5=?, fetched_at=? WHERE id=?""",
                        (len(body), md5, hashlib.sha256(body).hexdigest(), md5, db.now(), did))
            ok, result = verify_package(body, clen, sha, lei)
            con.execute("UPDATE document SET verify_result=? WHERE id=?", (result, did))
            if not ok: fail("verify: " + result[-80:], 7, "verify_fail"); continue
            con.execute("UPDATE document SET status='verified' WHERE id=?", (did,)); con.commit()
            p = path_for(lei, form, period, fxo, fn); t = time.monotonic()
            try: sid, smd5 = store.put(p, body)
            except DriveStop: raise
            except Exception as e:
                fail(f"store: {type(e).__name__}", 1, "store_fail")
                if ct["store_fail"] >= 5: raise RuntimeError("5 store errors, stopping") from None
                continue
            if smd5 != md5: fail("store checksum mismatch", 1, "store_fail"); continue
            con.execute("UPDATE document SET status='stored', drive_id=?, drive_md5=?, path=?, reason_code=NULL, retry_after=NULL, updated_at=? WHERE id=?",
                        (sid, smd5, p, db.now(), did))
            con.execute("UPDATE filing SET status='done', reason_code=NULL, retry_after=NULL, updated_at=? WHERE id=?", (db.now(), fid))
            con.execute("UPDATE filing_lei SET fetch_secs=?, store_secs=?, languages=? WHERE filing_id=?", (round(secs, 2), round(time.monotonic() - t, 2), languages(body), fid))
            con.commit(); bump("stored")
    except Refused as e: outcome = f"STOP: the site refused ({e})"
    except DriveStop as e: outcome = f"STOP: {e}"
    except Exception as e:
        outcome = f"error: {type(e).__name__}"; raise
    finally: db.end_run(con, run_id, outcome, ct)
    return outcome, ct


def facts(con, max_total, wall):
    q = lambda s, *p: con.execute(s, p).fetchone()
    exp = q("SELECT count(*) FROM filing WHERE source=?", SOURCE)[0]
    by = dict(con.execute("SELECT d.status, count(*) FROM document d JOIN filing f ON f.id=d.filing_id WHERE f.source=? GROUP BY 1", (SOURCE,)))
    sizes = sorted(r[0] for r in con.execute("SELECT bytes FROM document WHERE status='stored'"))
    fs, ss = q("SELECT coalesce(sum(fetch_secs),0), coalesce(sum(store_secs),0) FROM filing_lei")
    line = dict(expected=exp, max_total=max_total, by_status=by, stored_bytes=sum(sizes), sizes=sizes, fetch_secs=round(fs, 1), store_secs=round(ss, 1),
                languages=dict(con.execute("SELECT languages, count(*) FROM filing_lei WHERE languages IS NOT NULL GROUP BY 1")),
                requests=requests[0], wall_secs=round(wall, 1), verify=dict(con.execute("SELECT verify_result, count(*) FROM document WHERE verify_result IS NOT NULL GROUP BY 1")),
                failed=dict(con.execute("SELECT reason_code, count(*) FROM document WHERE status='failed' GROUP BY 1")))
    print("FACTS", json.dumps(line)); return line


def read_plan(path):
    p = json.load(open(path)); n = int(p["max_total"])
    if (n <= 0 or n > MEASURE_MAX) and not re.fullmatch(r"D-\d{3}", p.get("owner_ok", "")):
        raise SystemExit(f"refused: more than {MEASURE_MAX} filings needs the owner's decision number in owner_ok")
    return max(n, 0), float(p["minutes"])


def main(argv):
    t0 = time.monotonic(); max_total, minutes = read_plan(argv[3])
    if argv[2].startswith("local:"):
        from local_store import LocalStore; store = LocalStore(argv[2][6:])
    else:
        from drive_store import DriveStore; store = DriveStore()
    con = db.connect(argv[1]); ensure(con)
    comp = companies()
    try: n = build_expected(con, comp)
    except Refused as e: print("STOP: the site refused", e); sys.exit(3)
    print(f"companies {len(comp)}; filings in the window {n}", flush=True)
    print("languages filled in for earlier filings:", fill_languages(con, store), flush=True)
    outcome, ct = fetch_all(con, store, max_total, minutes)
    print(outcome, json.dumps(ct)); facts(con, max_total, time.monotonic() - t0)
    if outcome.startswith("STOP"): sys.exit(3)


if __name__ == "__main__": main(sys.argv)
