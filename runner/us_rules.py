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
NEW_8K_ITEMS = {"4.01", "4.02", "1.03", "2.05", "2.06"}          # added by D-037
EIGHTK_ALWAYS = {"2.02", "1.01", "2.01", "5.02"} | NEW_8K_ITEMS
LOW_8K = "exists, not pulled: low learning value (8-K items "
EIGHTK_IF_EX99 = {"7.01", "8.01"}
DATA_ONLY = {"3", "3/A", "4", "4/A", "5", "5/A", "13F-HR", "13F-HR/A", "13F-NT"}   # captured from SEC bulk data sets

# exhibits kept (by SEC's own <TYPE> field); everything else in a pulled filing is listed, not downloaded
KEEP_EXHIBIT_PREFIX = ("EX-99", "EX-21", "EX-13", "EX-96")

# D-036 as revised by D-037 (2026-12-18; 6-K main documents are kept): not worth reading for learning = not pulled. Decided from SEC's own codes only.
NO_IMAGES = "D-036: image (SEC type GRAPHIC), never pulled"
NO_8K_COVER = "D-036: 8-K main document, items only 2.02/9.01, with an EX-99 exhibit"
IMAGE_LATER = "image: second pass"     # reason written before D-036; rewritten to NO_IMAGES


def cover_reason(form, items, has_ex99):
    """Why a filing's main document is not pulled (D-036), or None. has_ex99: a non-primary EX-99 is in the filing."""
    if not has_ex99:
        return None
    its = {x.strip() for x in (items or "").split(",") if x.strip()}
    if form == "8-K" and "2.02" in its and its <= {"2.02", "9.01"}:
        return NO_8K_COVER
    return None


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
        if form == "8-K/A" and "2.01" not in its:
            return "current report (8-K/A)", 0, "exists, not pulled: low learning value (8-K/A without item 2.01)"
        if its & EIGHTK_ALWAYS:
            return "current report (8-K learning item)", 1, None
        if its & EIGHTK_IF_EX99:
            return "current report (8-K 7.01/8.01)", 1, None      # kept only if an EX-99 is present (decided at index time)
        return "current report (8-K other items)", 0, LOW_8K + ",".join(sorted(its)) + ")"
    if form in DATA_ONLY:
        return "data table only", 0, "captured as data table (SEC bulk data set), not as document"
    return "other", 0, "exists, not pulled: low learning value"


def keep_document(form, items, doc_type, is_primary, has_ex99):
    """Document-level rule after the filing index is read."""
    t = (doc_type or "").upper()
    if t == "GRAPHIC":
        return False, NO_IMAGES
    if is_primary:
        why = cover_reason(form, items, has_ex99)
        return why is None, why
    if t.startswith(KEEP_EXHIBIT_PREFIX):
        return True, None
    return False, "exhibit type not on allow-list"


def apply_d036(con, now):
    """Apply D-036 to rows an earlier run listed or stored (idempotent). Stored rows keep drive_id, md5, bytes and path,
    so the Drive copies can be found and recycled. Returns {reason: rows changed}."""
    hit = []                                                       # (reason, document id, filing id)
    for did, fid in con.execute("""SELECT id, filing_id FROM document WHERE upper(doc_type)='GRAPHIC'
                                   AND (pull=1 OR not_pulled_reason=?)""", (IMAGE_LATER,)):
        hit.append((NO_IMAGES, did, fid))
    ex99 = {}                                                      # filing id -> ids of its EX-99 rows
    for fid, did in con.execute("SELECT filing_id, id FROM document WHERE upper(doc_type) LIKE 'EX-99%'"):
        ex99.setdefault(fid, set()).add(did)
    for did, fid, fn, form, items, primary in con.execute("""SELECT d.id, f.id, d.filename, f.form, f.items, f.primary_doc
            FROM document d JOIN filing f ON f.id=d.filing_id WHERE d.pull=1 AND f.form='8-K'"""):
        if fn != primary_name(primary):
            continue
        why = cover_reason(form, items, bool(ex99.get(fid, set()) - {did}))
        if why:
            hit.append((why, did, fid))
    counts = {}
    for why, did, fid in hit:
        con.execute("UPDATE document SET pull=0, status='not pulled', not_pulled_reason=?, retry_after=NULL, updated_at=? WHERE id=?",
                    (why, now, did))
        counts[why] = counts.get(why, 0) + 1
    for fid in {h[2] for h in hit}:                                # nothing left to fetch: the filing is done
        con.execute("""UPDATE filing SET status='done', updated_at=? WHERE id=? AND status='indexed' AND NOT EXISTS
                       (SELECT 1 FROM document WHERE filing_id=? AND pull=1 AND status!='stored')""", (now, fid, fid))
    con.commit()
    return counts


def apply_d037(con, now):
    """8-K filings listed earlier as not pulled that carry an item D-037 added (idempotent). Returns how many."""
    ids = [fid for fid, items in con.execute("SELECT id, items FROM filing WHERE form='8-K' AND pull=0 AND not_pulled_reason LIKE ?",
                                             (LOW_8K + "%",))
           if {x.strip() for x in (items or "").split(",")} & NEW_8K_ITEMS]
    con.executemany("""UPDATE filing SET pull=1, status='expected', not_pulled_reason=NULL, learn_class='current report (8-K learning item)',
                       updated_at=? WHERE id=?""", [(now, i) for i in ids])
    con.commit()
    return len(ids)
