"""The one database. Every job writes only here (D-010). No log files.

Status ladder for documents: expected -> attempted -> downloaded -> verified -> stored.
Failures: status 'failed' with reason_code and retry_after. Nothing is 'stored' without Drive's checksum matching.
"""
import sqlite3, json, datetime

SCHEMA = """
PRAGMA journal_mode=DELETE;
CREATE TABLE IF NOT EXISTS company (
  cik INTEGER PRIMARY KEY, name TEXT, entity_type TEXT, sic TEXT, sic_desc TEXT,
  state_inc TEXT, fiscal_year_end TEXT, tickers TEXT, exchanges TEXT, former_names TEXT,
  website TEXT, ein TEXT, in_scope INTEGER, scope_reason TEXT,
  universe_ci INTEGER, universe_match TEXT, source TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS filing (           -- the expected list, one row per filing
  id INTEGER PRIMARY KEY, source TEXT, cik INTEGER, accession TEXT, form TEXT, items TEXT,  -- cik = first company listed under; all links in filing_company
  filing_date TEXT, report_date TEXT, primary_doc TEXT, primary_desc TEXT, sec_size INTEGER, is_xbrl INTEGER,
  learn_class TEXT, pull INTEGER, not_pulled_reason TEXT,
  status TEXT DEFAULT 'expected',              -- expected | indexed | done | failed
  reason_code TEXT, retry_after TEXT, updated_at TEXT,
  UNIQUE(source, accession));
CREATE TABLE IF NOT EXISTS filing_company (  -- a filing can belong to several companies (co-registrants, 13D filer and subject)
  filing_id INTEGER REFERENCES filing(id), cik INTEGER, PRIMARY KEY(filing_id, cik));
CREATE TABLE IF NOT EXISTS document (         -- one row per file inside a filing (from the filing index)
  id INTEGER PRIMARY KEY, filing_id INTEGER REFERENCES filing(id), seq INTEGER, doc_type TEXT,
  filename TEXT, description TEXT, index_size INTEGER, url TEXT, pull INTEGER, not_pulled_reason TEXT,
  status TEXT DEFAULT 'expected', http_status INTEGER, bytes INTEGER, md5 TEXT, sha256 TEXT,
  received_bytes INTEGER, received_md5 TEXT, transform TEXT,   -- what the server sent, and any CDN injection removed
  content_type TEXT, verify_result TEXT, drive_id TEXT, drive_md5 TEXT, path TEXT,
  reason_code TEXT, retry_after TEXT, fetched_at TEXT, run_id INTEGER, updated_at TEXT,
  UNIQUE(filing_id, filename));
CREATE TABLE IF NOT EXISTS run (
  id INTEGER PRIMARY KEY, kind TEXT, started_at TEXT, ended_at TEXT, runner TEXT,
  counts TEXT, outcome TEXT, notes TEXT);
CREATE INDEX IF NOT EXISTS filing_status ON filing(pull, status);
CREATE INDEX IF NOT EXISTS filing_cik ON filing(cik);
CREATE INDEX IF NOT EXISTS doc_status ON document(pull, status);
"""


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Columns added after a table first existed: (table, column, type). Applied on connect, never dropped.
MIGRATIONS = [("document", "received_bytes", "INTEGER"), ("document", "received_md5", "TEXT"), ("document", "transform", "TEXT"),
              ("document", "archive_member", "TEXT")]   # D-041: set when the image sits inside the filing's _images__<accession>.zip (drive_id/drive_md5/path then name the archive)


def connect(path):
    con = sqlite3.connect(path)
    con.executescript(SCHEMA)
    for table, col, typ in MIGRATIONS:
        if col not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    con.commit()
    return con


def start_run(con, kind, runner):
    cur = con.execute("INSERT INTO run(kind, started_at, runner, outcome) VALUES(?,?,?,'running')", (kind, now(), runner))
    con.commit()
    return cur.lastrowid


def end_run(con, run_id, outcome, counts, notes=""):
    con.execute("UPDATE run SET ended_at=?, outcome=?, counts=?, notes=? WHERE id=?",
                (now(), outcome, json.dumps(counts, sort_keys=True), notes, run_id))
    con.commit()
