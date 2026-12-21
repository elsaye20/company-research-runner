"""US document fetcher: filing index -> document rows -> download -> verify -> store.

Storage backends: 'local:<dir>' (tests) or 'drive' (OAuth drive.file; see drive_store.py).
A document reaches 'stored' only when the stored copy's checksum equals the downloaded bytes' MD5.
Usage: python -I fetch_us.py <pull.sqlite> <store> --ciks 320193,789019|ALL [--limit N] [--minutes M]
"""
import sys, os, re, json, time, hashlib, argparse, datetime, http.client, collections, concurrent.futures, urllib.request, urllib.error
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
from sec_ua import sec_user_agent, assert_sec_host
from us_rules import keep_document, primary_name, IMAGE_LATER, apply_d037, EIGHTK_ALWAYS, NO_EX99
from verify import verify_document
from pack_images import build_zip, check_zip, archive_name   # D-041: one ZIP per filing for the images pass (proved by IMG-ARCHIVE-PILOT)

ap = argparse.ArgumentParser()
ap.add_argument("dbpath"); ap.add_argument("store")
ap.add_argument("--ciks", required=True); ap.add_argument("--retry-now", action="store_true")             # retry failed documents before their retry date
ap.add_argument("--images", action="store_true")                # second pass; without it documents only
ap.add_argument("--limit", type=int, default=0)
ap.add_argument("--minutes", type=float, default=330)
ap.add_argument("--forms", default="")                         # tests only: restrict to these forms
ap.add_argument("--max-items", type=int, default=4_500_000)     # D-027: pause for the owner before Drive's reported ~5 M item cap
ap.add_argument("--items-baseline", type=int, default=0)        # items in the account that this pull did not create
ap.add_argument("--min-free-gb", type=float, default=100)       # keep room for database copies and other jobs
ap.add_argument("--fake-stop-after", type=int, default=0)       # tests only: the Nth upload raises DriveStop
a = ap.parse_args()

from drive_store import DriveStop
if a.store.startswith("local:"):
    from local_store import LocalStore as Store; store = Store(a.store[6:])
else:
    from drive_store import DriveStore as Store; store = Store()
if a.fake_stop_after:                                            # tests: simulate Drive refusing for quota
    _real_put, _n = store.put, [0]
    def _fake_put(rel, body):
        _n[0] += 1
        if _n[0] >= a.fake_stop_after: raise DriveStop("Drive refused: storageQuotaExceeded (HTTP 403) [simulated]")
        return _real_put(rel, body)
    store.put = _fake_put

con = db.connect(a.dbpath)
run_id = db.start_run(con, "fetch_us", os.environ.get("RUNNER", "local"))
if a.images:                                                     # second pass: take back the deferred images
    con.execute("UPDATE filing SET status='indexed' WHERE status='done' AND id IN (SELECT filing_id FROM document WHERE not_pulled_reason=?)", (IMAGE_LATER,))
    con.execute("UPDATE document SET pull=1, status='expected', not_pulled_reason=NULL WHERE not_pulled_reason=?", (IMAGE_LATER,))
else:                                                            # rows listed by an earlier run with images on
    con.execute("UPDATE document SET pull=0, status='not pulled', not_pulled_reason=? WHERE pull=1 AND status!='stored' AND upper(doc_type)='GRAPHIC'", (IMAGE_LATER,))
print("D-037 8-Ks taken back (filings, documents):", apply_d037(con, db.now()))
# US-13D: earlier runs did not match an XML-form primary (xsl.../name) and left it unpulled; take those rows back (idempotent)
for did, fid, fn, primary in con.execute("""SELECT d.id, f.id, d.filename, f.primary_doc FROM document d JOIN filing f ON f.id=d.filing_id
        WHERE f.pull=1 AND f.primary_doc LIKE 'xsl%/%' AND d.pull=0""").fetchall():
    if fn != primary_name(primary): continue
    con.execute("UPDATE document SET pull=1, status='expected', not_pulled_reason=NULL, updated_at=? WHERE id=?", (db.now(), did))
    con.execute("UPDATE filing SET status='indexed', updated_at=? WHERE id=? AND status='done'", (db.now(), fid))
con.commit()
UA = {"User-Agent": sec_user_agent(), "Accept-Encoding": "identity"}
MIN_GAP = 0.125                                                  # <= 8 requests per second (SEC limit 10)
_last = [0.0]
ct = {}
def bump(k): ct[k] = ct.get(k, 0) + 1

def sec_get(url):
    assert_sec_host(url)
    w = MIN_GAP - (time.time() - _last[0])
    if w > 0: time.sleep(w)
    _last[0] = time.time()
    req = urllib.request.Request(url, headers=UA)
    for i in range(4):                                           # network errors: retry, then report as HTTP 599
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, r.headers.get("Content-Type", ""), r.headers.get("Content-Length"), r.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < 3:    # SEC's servers fail briefly now and then (pilot: 99 of 36,500 requests)
                time.sleep(5 * (i + 1)); _last[0] = time.time(); continue
            return e.code, e.headers.get("Content-Type", "") if e.headers else "", None, b""
        except (OSError, http.client.HTTPException):
            time.sleep(5 * (i + 1)); _last[0] = time.time()
    return 599, "", None, b""

# SEC's CDN appends one bot-management <script> tag to every HTML response (observed 29 Nov 2026: 110 bytes,
# src is a random path). The archived original is the response minus exactly that one tag; the result must then
# equal SEC's own index size, which verify_document checks. Nothing else is ever changed.
INJECT = re.compile(rb'<script type="text/javascript"  src="/[A-Za-z0-9_/\-]+"></script>')

def strip_cdn_injection(raw):
    hits = INJECT.findall(raw)
    if len(hits) != 1:
        return raw, None
    return raw.replace(hits[0], b"", 1), f"CDN script tag removed ({len(hits[0])} bytes)"

def retry_date(days):
    return (datetime.date.today() + datetime.timedelta(days=days)).isoformat()

HDR_DOC = re.compile(r"<DOCUMENT>\s*<TYPE>([^\n<]+)\s*<SEQUENCE>([^\n<]+)\s*<FILENAME>([^\n<]+)(?:\s*<DESCRIPTION>([^\n<]+))?", re.I)

def index_filing(f):
    """Create document rows from SEC's own header listing (document TYPE per file) and directory sizes."""
    fid, cik, acc, form, items, primary = f
    nodash = acc.replace("-", "")
    base = f"https://www.sec.gov/Archives/edgar/data/{cik}/{nodash}/"
    st, _, _, hb = sec_get(base + f"{acc}-index-headers.html")
    st2, _, _, jb = sec_get(base + "index.json")
    if st != 200 or st2 != 200:
        con.execute("UPDATE filing SET status='failed', reason_code=?, retry_after=?, updated_at=? WHERE id=?",
                    (f"index HTTP {st}/{st2}", retry_date(1), db.now(), fid)); bump("index_failed"); return False
    sizes = {i["name"]: int(i.get("size") or 0) for i in json.loads(jb)["directory"]["item"] if str(i.get("size", "")).isdigit()}
    hdr = hb.decode("latin-1").replace("&lt;", "<").replace("&gt;", ">")
    docs = HDR_DOC.findall(hdr)
    has_ex99 = any(t.strip().upper().startswith("EX-99") for t, _, _, _ in docs)
    for typ, seq, fn, desc in docs:
        typ, fn = typ.strip(), fn.strip()
        is_primary = (fn == primary_name(primary))
        keep, why = keep_document(None, form, items, typ, is_primary, a.images)
        if keep and form in ("8-K", "8-K/A") and not has_ex99 and \
           not ({x.strip() for x in (items or "").split(",")} & EIGHTK_ALWAYS):
            keep, why = False, NO_EX99
        con.execute("""INSERT OR IGNORE INTO document(filing_id,seq,doc_type,filename,description,index_size,url,pull,
                       not_pulled_reason,status,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                    (fid, int(seq) if seq.strip().isdigit() else None, typ, fn, (desc or "").strip() or None,
                     sizes.get(fn), base + fn, 1 if keep else 0, why, "expected" if keep else "not pulled", db.now()))
    con.execute("UPDATE filing SET status='indexed', reason_code=NULL, retry_after=NULL, updated_at=? WHERE id=?", (db.now(), fid))
    bump("filings_indexed"); return True

def path_for(cik, form, period, acc, seq, fn):
    """One folder per filing; SEC's original file names inside, so pages find their images (D-019)."""
    safe_form = re.sub(r"[^A-Za-z0-9-]+", "_", form)
    safe_fn = re.sub(r"[^A-Za-z0-9._-]+", "_", fn)
    return f"US/{cik}/{safe_form}/{period}__{acc}/{safe_fn}"

def fetch_document(d):
    did, url, fn, seq, isz, typ, cik, form, period, acc, filed, fid = d
    con.execute("UPDATE document SET status='attempted', run_id=?, updated_at=? WHERE id=?", (run_id, db.now(), did))
    st, ctype, clen, raw = sec_get(url)
    if st == 200 and clen and str(clen).isdigit() and int(clen) != len(raw):
        con.execute("UPDATE document SET status='failed', http_status=?, received_bytes=?, reason_code=?, retry_after=? WHERE id=?",
                    (st, len(raw), f"truncated: {len(raw)} of Content-Length {clen}", retry_date(1), did)); bump("doc_truncated"); return
    body, transform = strip_cdn_injection(raw)
    md5, sha = hashlib.md5(body).hexdigest(), hashlib.sha256(body).hexdigest()
    con.execute("""UPDATE document SET http_status=?, bytes=?, md5=?, sha256=?, received_bytes=?, received_md5=?, transform=?,
                   content_type=?, fetched_at=?, updated_at=? WHERE id=?""",
                (st, len(body), md5, sha, len(raw), hashlib.md5(raw).hexdigest(), transform, ctype, db.now(), db.now(), did))
    if st != 200:
        con.execute("UPDATE document SET status='failed', reason_code=?, retry_after=? WHERE id=?",
                    (f"HTTP {st}", retry_date(1 if st in (429, 500, 502, 503, 504, 599) else 30), did)); bump("doc_http_fail"); return
    con.execute("UPDATE document SET status='downloaded' WHERE id=?", (did,))
    ok, result = verify_document(body, fn, typ, None, isz, cik, period)
    if transform: result = transform + "; " + result
    con.execute("UPDATE document SET verify_result=? WHERE id=?", (result, did))
    if not ok:
        con.execute("UPDATE document SET status='failed', reason_code=?, retry_after=? WHERE id=?",
                    ("verify: " + result[:80], retry_date(7), did)); bump("doc_verify_fail"); return
    con.execute("UPDATE document SET status='verified' WHERE id=?", (did,))
    p = path_for(cik, form, period or filed, acc, seq or 0, fn)
    if a.images and (typ or "").upper() == "GRAPHIC":                # D-041: held until every image of the filing is verified, then one ZIP
        held.setdefault(fid, {})[did] = (fn, body, md5, p.rsplit("/", 1)[0]); return
    pending.append((pool.submit(store.put, p, body), did, p, md5))
    while len(pending) >= MAX_PENDING: finish_upload()

def pack_filing(fid, acc):
    """D-041: build, re-read and queue the one ZIP of a filing's images, only when every image of it was fetched and verified in this run."""
    h = held.pop(fid, {})
    if not h: return
    target = con.execute("""SELECT id, filename, md5, bytes FROM document WHERE filing_id=? AND pull=1 AND upper(doc_type)='GRAPHIC'
                            AND status!='stored' ORDER BY coalesce(seq,0), id""", (fid,)).fetchall()
    if any(t[0] not in h for t in target):                           # an image failed: list the filing, pack nothing (rows retry later)
        bump("filings_not_packed"); not_packed.append(acc); return
    members = [(t[1], h[t[0]][1]) for t in target]
    data = build_zip(members)
    ok, miss, extra, order, meth = check_zip(data, [(t[1], t[2], t[3]) for t in target])
    if ok != len(target) or miss or extra or not order or not meth:
        bump("archive_reread_failed"); not_packed.append(acc); return
    p = h[target[0][0]][3] + "/" + archive_name(acc)
    pending.append((pool.submit(store.put, p, data), [(t[0], t[1]) for t in target], p, hashlib.md5(data).hexdigest()))
    while len(pending) >= MAX_PENDING: finish_upload()

def finish_upload():
    """Record the oldest upload. Only the main thread writes to the database."""
    fut, did, p, md5 = pending.popleft()
    if isinstance(did, list):                                        # an images archive: every member row points at it
        try:
            sid, smd5 = fut.result()
        except DriveStop as e:
            stop[0] = stop[0] or str(e); bump("archive_store_stopped"); return
        except Exception as e:
            for m in did:
                con.execute("UPDATE document SET status='failed', reason_code=?, retry_after=? WHERE id=?",
                            (f"store: {type(e).__name__}: {str(e)[:150]}", retry_date(1), m[0]))
            bump("archive_store_error")
            if ct["archive_store_error"] >= 20: raise RuntimeError("20 archive store errors, stopping") from e
            return
        if smd5 != md5:
            for m in did:
                con.execute("UPDATE document SET status='failed', reason_code='archive checksum mismatch', retry_after=?, drive_id=?, drive_md5=? WHERE id=?",
                            (retry_date(1), sid, smd5, m[0]))
            bump("archive_store_mismatch"); return
        for m in did:
            con.execute("UPDATE document SET status='stored', drive_id=?, drive_md5=?, path=?, archive_member=?, reason_code=NULL, retry_after=NULL, updated_at=? WHERE id=?",
                        (sid, smd5, p, m[1], db.now(), m[0]))
        bump("archives_stored"); ct["archive_members"] = ct.get("archive_members", 0) + len(did); return
    try:
        sid, smd5 = fut.result()
    except DriveStop as e:                                       # document stays 'verified': the next run stores it
        stop[0] = stop[0] or str(e); bump("doc_store_stopped"); return
    except Exception as e:
        con.execute("UPDATE document SET status='failed', reason_code=?, retry_after=? WHERE id=?",
                    (f"store: {type(e).__name__}: {str(e)[:150]}", retry_date(1), did)); bump("doc_store_error")
        if ct["doc_store_error"] >= 20: raise RuntimeError("20 store errors, stopping") from e
        return
    if smd5 != md5:
        con.execute("UPDATE document SET status='failed', reason_code='store checksum mismatch', retry_after=?, drive_id=?, drive_md5=? WHERE id=?",
                    (retry_date(1), sid, smd5, did)); bump("doc_store_mismatch"); return
    con.execute("UPDATE document SET status='stored', drive_id=?, drive_md5=?, path=?, reason_code=NULL, retry_after=NULL, updated_at=? WHERE id=?",
                (sid, smd5, p, db.now(), did)); bump("doc_stored")

def items_pulled():
    """Drive items this pull created: stored files (one item per image archive, not per image) + one folder per filing, per (company, form), per company, + database copies."""
    f, ff, fc, c = con.execute("""SELECT count(DISTINCT d.drive_id), count(DISTINCT d.filing_id), count(DISTINCT f.cik||'/'||f.form), count(DISTINCT f.cik)
                                  FROM document d JOIN filing f ON f.id=d.filing_id WHERE d.status='stored'""").fetchone()
    dbc = con.execute("SELECT count(*) FROM run WHERE kind='fetch_us'").fetchone()[0]
    return f, ff + fc + c + 2 + dbc

def facts(why):
    """One line for the owner: what is on Drive now and how fast it grows."""
    files, folders = items_pulled()
    b = con.execute("SELECT coalesce(sum(bytes),0) FROM document WHERE status='stored'").fetchone()[0]
    runs = con.execute("SELECT count(*) FROM run WHERE kind='fetch_us' AND outcome NOT IN ('running')").fetchone()[0] or 1
    left = con.execute("SELECT count(*) FROM filing WHERE pull=1 AND status!='done'").fetchone()[0]
    q = {}
    try: q = store.quota() if hasattr(store, "quota") else {}
    except Exception as e: q = {"error": type(e).__name__}
    members = con.execute("SELECT count(*) FROM document WHERE status='stored' AND archive_member IS NOT NULL").fetchone()[0]
    line = dict(why=why, files=files, archive_members=members, not_packed=len(not_packed), not_packed_list=not_packed[:20], folders=folders, items_pulled=files + folders, items_baseline=a.items_baseline,
                bytes=b, files_per_run=round(files / runs), filings_left=left, drive=q)
    print("FACTS", json.dumps(line)); return line

stop = [None]; held = {}; not_packed = []
def guard():
    """Stop before the limits rather than at them (D-027)."""
    files, folders = items_pulled()
    if files + folders + a.items_baseline >= a.max_items:
        return f"item guard: {files + folders} pulled + {a.items_baseline} baseline >= {a.max_items}"
    if hasattr(store, "quota"):
        q = store.quota()
        if q["limit"] is not None and q["limit"] - q["usage"] < a.min_free_gb * 1e9:
            return f"storage guard: {(q['limit'] - q['usage']) / 1e9:.0f} GB free < {a.min_free_gb:.0f} GB"
    return None

WORKERS, MAX_PENDING, BATCH = 6, 24, 25                          # parallel uploads; documents held in memory; filings per commit
pool = concurrent.futures.ThreadPoolExecutor(WORKERS); pending = collections.deque(); batch = []

def finish_batch():
    while pending: finish_upload()
    for fid in batch:
        if not con.execute("SELECT count(*) FROM document WHERE filing_id=? AND pull=1 AND status!='stored'", (fid,)).fetchone()[0]:
            con.execute("UPDATE filing SET status='done', updated_at=? WHERE id=?", (db.now(), fid))
    batch.clear(); con.commit()
    if not stop[0]: stop[0] = guard()

deadline = time.time() + a.minutes * 60
today = "9999-12-31" if a.retry_now else datetime.date.today().isoformat()
cik_filter = [] if a.ciks.strip() == "ALL" else [int(x) for x in a.ciks.split(",") if x.strip()]
if not cik_filter and a.ciks.strip() != "ALL": raise SystemExit("--ciks is empty; give CIKs or ALL")
forms = [x.strip() for x in a.forms.split(",") if x.strip()]
where_form = f" AND form IN ({','.join('?'*len(forms))})" if forms else ""
where_cik = f" AND id IN (SELECT filing_id FROM filing_company WHERE cik IN ({','.join('?'*len(cik_filter))}))" if cik_filter else ""
q = f"""SELECT id, cik, accession, form, items, primary_doc, status FROM filing
        WHERE pull=1 AND (status='expected' OR (status='failed' AND retry_after<=?)
              OR (status='indexed' AND EXISTS (SELECT 1 FROM document d WHERE d.filing_id=filing.id AND d.pull=1
                  AND (d.status IN ('expected','attempted','downloaded','verified') OR (d.status='failed' AND d.retry_after<=?)))))
              {where_cik}{where_form} ORDER BY filing_date DESC"""
if a.limit: q += f" LIMIT {a.limit}"
outcome = "ok"
stop[0] = guard()
try:
    for f in ([] if stop[0] else con.execute(q, [today, today] + cik_filter + forms).fetchall()):
        if stop[0]: break
        if time.time() > deadline: outcome = "time limit (will resume)"; break
        if f[6] != "indexed" and not index_filing(f[:6]): continue
        docs = con.execute("""SELECT d.id, d.url, d.filename, d.seq, d.index_size, d.doc_type, f.cik, f.form, f.report_date, f.accession, f.filing_date, f.id
                              FROM document d JOIN filing f ON f.id=d.filing_id
                              WHERE d.filing_id=? AND d.pull=1 AND (d.status IN ('expected','attempted','downloaded','verified')
                                    OR (d.status='failed' AND d.retry_after<=?))""", (f[0], today)).fetchall()
        for d in docs: fetch_document(d)
        if a.images: pack_filing(f[0], f[2])
        batch.append(f[0])
        if len(batch) >= BATCH: finish_batch()
    finish_batch()
    if stop[0]: outcome = "STOP: " + stop[0]
except Exception as e:
    outcome = f"error: {type(e).__name__}: {str(e)[:200]}"; raise
finally:
    con.commit(); db.end_run(con, run_id, outcome, ct); print(outcome, json.dumps(ct))
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as gh:
            gh.write(f"outcome={'stop' if outcome.startswith('STOP') else 'resume' if outcome.startswith('time limit') else outcome.split(':')[0]}\n")
            gh.write(f"stored={ct.get('doc_stored', 0)}\n")
facts(outcome)                                                   # every run: the growth numbers the owner asked for
pool.shutdown(wait=True)
if outcome.startswith("STOP"): sys.exit(3)
