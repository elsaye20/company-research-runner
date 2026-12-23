"""US learning-value allow-list (D-004, D-015). Decisions use only SEC's own structured fields
(form type, 8-K item codes, exhibit document type). No keyword or file-name classification.
"""
WINDOW_YEARS = 5
ANNUAL = {"10-K", "10-K/A", "10-KT", "10-KT/A", "20-F", "20-F/A", "40-F", "40-F/A"}
ABS_FORMS = {"10-D", "10-D/A", "ABS-EE"}   # filed by the securitisation vehicle itself (ABS-15G is also filed by operating companies, so it is NOT used)
ABS_SIC = {"6189"}

FORM_CLASS = {
    **{f: "annual report" for f in ANNUAL},
    "10-Q": "quarterly report", "10-Q/A": "quarterly report", "10-QT": "quarterly report", "10-QT/A": "quarterly report",
    "6-K": "foreign issuer report (6-K)", "6-K/A": "foreign issuer report (6-K)",
    "ARS": "glossy annual report (ARS)",
    "DEF 14A": "proxy statement", "DEFM14A": "merger proxy",
    "S-1": "registration / prospectus", "F-1": "registration / prospectus", "424B4": "final prospectus",
    "10-12B": "spin-off registration (Form 10)", "10-12G": "spin-off registration (Form 10)",
    "S-4": "merger registration", "F-4": "merger registration",
    "CORRESP": "SEC comment letter", "UPLOAD": "SEC comment letter",
    "SC 13D": "activist / 5% owner (13D)", "SC 13D/A": "activist / 5% owner (13D)",
    "SCHEDULE 13D": "activist / 5% owner (13D)", "SCHEDULE 13D/A": "activist / 5% owner (13D)",
}
NEW_8K_ITEMS = {"4.01", "4.02", "1.03", "2.05", "2.06", "2.04"}          # added by D-037; 2.04 (loan called early) by AUDITOR-LETTERS
AMENDED_8K_ITEMS = {"2.01", "4.01", "4.02"}                       # an 8-K/A is pulled only with one of these
EIGHTK_ALWAYS = {"2.02", "1.01", "2.01", "5.02"} | NEW_8K_ITEMS
LOW_8K = "exists, not pulled: low learning value (8-K items "
LOW_8KA = "exists, not pulled: low learning value (8-K/A without "
OFF_LIST = "exhibit type not on allow-list"
NO_EX99 = "8-K 7.01/8.01 without an EX-99 exhibit"
EIGHTK_IF_EX99 = {"7.01", "8.01"}
DATA_ONLY = {"3", "3/A", "4", "4/A", "5", "5/A", "13F-HR", "13F-HR/A", "13F-NT"}   # captured from SEC bulk data sets

# exhibits kept (by SEC's own <TYPE> field); everything else in a pulled filing is listed, not downloaded
KEEP_EXHIBIT_PREFIX = ("EX-99", "EX-21", "EX-13", "EX-96", "EX-16")   # EX-16: the outgoing auditor's letter

# documents first, images in a second pass: the reason on a deferred image row, so the second pass can find it
IMAGE_LATER = "image: second pass"


def primary_name(primary_doc):
    """File name of a primary document as the filing index writes it. SEC's submissions list names an XML-form primary
    by its rendered view, e.g. xslSCHEDULE_13D_X01/primary_doc.xml; the filing index names the file primary_doc.xml."""
    p = primary_doc or ""
    folder, sep, name = p.partition("/")
    return name if sep and folder.startswith("xsl") else p


def classify_filing(form, items):
    """-> (learn_class, pull 0/1, not_pulled_reason)."""
    its = {x.strip() for x in (items or "").split(",") if x.strip()}
    if form in FORM_CLASS:
        return FORM_CLASS[form], 1, None
    if form in ("8-K", "8-K/A"):
        if form == "8-K/A" and not its & AMENDED_8K_ITEMS:
            return "current report (8-K/A)", 0, LOW_8KA + "item 2.01, 4.01 or 4.02)"
        if its & EIGHTK_ALWAYS:
            return "current report (8-K learning item)", 1, None
        if its & EIGHTK_IF_EX99:
            return "current report (8-K 7.01/8.01)", 1, None      # kept only if an EX-99 is present (decided at index time)
        return "current report (8-K other items)", 0, LOW_8K + ",".join(sorted(its)) + ")"
    if form in DATA_ONLY:
        return "data table only", 0, "captured as data table (SEC bulk data set), not as document"
    return "other", 0, "exists, not pulled: low learning value"


def keep_document(filing_class, form, items, doc_type, is_primary, images=False):
    """Document-level rule after the filing index is read."""
    t = (doc_type or "").upper()
    if is_primary:
        return True, None
    if t.startswith(KEEP_EXHIBIT_PREFIX):
        return True, None
    if t == "GRAPHIC":                      # images shown inside the filing's pages (D-019)
        return (True, None) if images else (False, IMAGE_LATER)
    return False, OFF_LIST


def apply_d037(con, now):
    """8-Ks listed or indexed earlier as not pulled that carry an item D-037 added (idempotent; 8-K/A: apply_auditor_letters).
    Returns (filings re-listed, documents of already indexed filings taken back)."""
    def new(items):
        return bool({x.strip() for x in (items or "").split(",")} & NEW_8K_ITEMS)
    ids = [fid for fid, items in con.execute("SELECT id, items FROM filing WHERE form='8-K' AND pull=0 AND not_pulled_reason LIKE ?",
                                             (LOW_8K + "%",)) if new(items)]
    con.executemany("""UPDATE filing SET pull=1, status='expected', not_pulled_reason=NULL, learn_class='current report (8-K learning item)',
                       updated_at=? WHERE id=?""", [(now, i) for i in ids])
    # 7.01/8.01 filings without an EX-99 that also carry a new item: their documents were held back at index time
    docs = [(did, fid) for did, fid, items in con.execute("""SELECT d.id, f.id, f.items FROM document d JOIN filing f ON f.id=d.filing_id
                WHERE f.form='8-K' AND d.pull=0 AND d.not_pulled_reason=?""", (NO_EX99,)) if new(items)]
    con.executemany("UPDATE document SET pull=1, status='expected', not_pulled_reason=NULL, updated_at=? WHERE id=?",
                    [(now, d) for d, _ in docs])
    con.executemany("UPDATE filing SET status='indexed', updated_at=? WHERE id=? AND status='done'", [(now, f) for _, f in docs])
    con.commit()
    return len(ids), len(docs)


def apply_auditor_letters(con, now):
    """8-K/As (4.01/4.02) and EX-16 documents listed earlier as not pulled (idempotent; run after apply_d037,
    which takes back the 2.04 8-Ks). Returns (filings re-listed, EX-16 documents taken back)."""
    ids = [fid for fid, items in con.execute("SELECT id, items FROM filing WHERE form='8-K/A' AND pull=0 AND not_pulled_reason LIKE ?",
                                             (LOW_8KA + "%",)) if {x.strip() for x in (items or "").split(",")} & AMENDED_8K_ITEMS]
    con.executemany("""UPDATE filing SET pull=1, status='expected', not_pulled_reason=NULL, learn_class='current report (8-K learning item)',
                       updated_at=? WHERE id=?""", [(now, i) for i in ids])
    # a 7.01/8.01 filing still held back for want of an EX-99 stays held back, its EX-16 too
    docs = con.execute("""SELECT d.id, d.filing_id FROM document d JOIN filing f ON f.id=d.filing_id
                WHERE f.pull=1 AND d.pull=0 AND d.not_pulled_reason=? AND upper(d.doc_type) LIKE 'EX-16%'
                  AND d.filing_id NOT IN (SELECT filing_id FROM document WHERE not_pulled_reason=?)""", (OFF_LIST, NO_EX99)).fetchall()
    con.executemany("UPDATE document SET pull=1, status='expected', not_pulled_reason=NULL, updated_at=? WHERE id=?",
                    [(now, d) for d, _ in docs])
    con.executemany("UPDATE filing SET status='indexed', updated_at=? WHERE id=? AND status='done'", [(now, f) for _, f in docs])
    con.commit()
    return len(ids), len(docs)
