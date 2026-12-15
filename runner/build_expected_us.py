"""Build/refresh the US company master and expected filing list from SEC bulk submissions.zip.

Every filing of an in-scope company in the window gets one row: pulled classes with pull=1,
everything else with pull=0 and a 'not pulled' reason (D-004). Idempotent: re-running adds new filings only.
Usage: python -I build_expected_us.py <submissions.zip> <pull.sqlite> [as_of=YYYY-MM-DD] [--ciks 320193,789019|ALL]
"""
import sys, os, json, zipfile, datetime, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
from us_rules import ANNUAL, ABS_FORMS, ABS_SIC, WINDOW_YEARS, classify_filing

only = set()
if "--ciks" in sys.argv:
    i = sys.argv.index("--ciks"); v = sys.argv[i + 1].strip(); del sys.argv[i:i + 2]
    only = set() if v == "ALL" else {int(x) for x in v.split(",") if x.strip()}
    if not only and v != "ALL": raise SystemExit("--ciks is empty; give CIKs or ALL")
zpath, dbpath = sys.argv[1], sys.argv[2]
as_of = datetime.date.fromisoformat(sys.argv[3]) if len(sys.argv) > 3 else datetime.date.today()
SINCE = as_of.replace(year=as_of.year - WINDOW_YEARS).isoformat()
COLS = ["accessionNumber", "filingDate", "reportDate", "form", "items", "size", "isXBRL", "primaryDocument", "primaryDocDescription"]

con = db.connect(dbpath)
run_id = db.start_run(con, "build_expected_us", os.environ.get("RUNNER", "local"))
z = zipfile.ZipFile(zpath); names = set(z.namelist())
ct = collections.Counter()

def rows_of(b):
    n = len(b.get("accessionNumber", []))
    return [{c: (b[c][i] if c in b else None) for c in COLS} for i in range(n)]

ts = db.now()
missing = [c for c in only if f"CIK{c:010d}.json" not in names]
if missing: raise SystemExit(f"not in submissions.zip: {missing}")
for nm in sorted(x for x in names if x.startswith("CIK") and "-submissions-" not in x):
    if only and int(nm[3:13]) not in only: continue
    s = json.loads(z.read(nm))
    rec = rows_of(s["filings"]["recent"])
    for f in s["filings"].get("files", []):
        if f.get("filingTo", "") >= SINCE and f["name"] in names:
            rec += rows_of(json.loads(z.read(f["name"])))
    rec = [r for r in rec if (r["filingDate"] or "") >= SINCE]
    if not any(r["form"] in ANNUAL for r in rec):
        continue
    is_abs = str(s.get("sic")) in ABS_SIC or any(r["form"] in ABS_FORMS for r in rec)
    scope = (0, "asset-backed issuer (SEC SIC 6189 or 10-D/ABS-EE filer)") if is_abs else \
            (1, f"filed 10-K/20-F/40-F between {SINCE} and {as_of}")
    cik = int(s["cik"])
    con.execute("""INSERT INTO company(cik,name,entity_type,sic,sic_desc,state_inc,fiscal_year_end,tickers,exchanges,
                   former_names,website,ein,in_scope,scope_reason,source,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(cik) DO UPDATE SET name=excluded.name, entity_type=excluded.entity_type, sic=excluded.sic,
                   sic_desc=excluded.sic_desc, state_inc=excluded.state_inc, fiscal_year_end=excluded.fiscal_year_end,
                   tickers=excluded.tickers, exchanges=excluded.exchanges, former_names=excluded.former_names,
                   website=excluded.website, ein=excluded.ein, in_scope=excluded.in_scope, scope_reason=excluded.scope_reason,
                   updated_at=excluded.updated_at""",
                (cik, s.get("name"), s.get("entityType"), s.get("sic"), s.get("sicDescription"), s.get("stateOfIncorporation"),
                 s.get("fiscalYearEnd"), json.dumps(s.get("tickers") or []), json.dumps(s.get("exchanges") or []),
                 json.dumps(s.get("formerNames") or []), s.get("website") or None, s.get("ein"), scope[0], scope[1],
                 "SEC submissions.zip", ts))
    ct["companies_in_scope" if scope[0] else "companies_abs_excluded"] += 1
    if not scope[0]:
        continue
    for r in rec:
        cls, pull, why = classify_filing(r["form"], r["items"])
        cur = con.execute("""INSERT OR IGNORE INTO filing(source,cik,accession,form,items,filing_date,report_date,primary_doc,
                   primary_desc,sec_size,is_xbrl,learn_class,pull,not_pulled_reason,updated_at) VALUES('SEC',?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (cik, r["accessionNumber"], r["form"], r["items"] or None, r["filingDate"], r["reportDate"] or None,
                     r["primaryDocument"] or None, r["primaryDocDescription"] or None, r["size"], r["isXBRL"], cls, pull, why, ts))
        ct["filings_new" if cur.rowcount else "filings_already_listed"] += 1
        if cur.rowcount:
            ct["filings_new_pull" if pull else "filings_new_not_pulled"] += 1
        fid = con.execute("SELECT id FROM filing WHERE source='SEC' AND accession=?", (r["accessionNumber"],)).fetchone()[0]
        con.execute("INSERT OR IGNORE INTO filing_company(filing_id, cik) VALUES(?,?)", (fid, cik))
con.commit()
db.end_run(con, run_id, "ok", dict(ct), f"window {SINCE}..{as_of}")
print(json.dumps(dict(ct), indent=1))
