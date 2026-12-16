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
EIGHTK_ALWAYS = {"2.02", "1.01", "2.01", "5.02"}
EIGHTK_IF_EX99 = {"7.01", "8.01"}
DATA_ONLY = {"3", "3/A", "4", "4/A", "5", "5/A", "13F-HR", "13F-HR/A", "13F-NT"}   # captured from SEC bulk data sets

# exhibits kept (by SEC's own <TYPE> field); everything else in a pulled filing is listed, not downloaded
KEEP_EXHIBIT_PREFIX = ("EX-99", "EX-21", "EX-13", "EX-96")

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
        if form == "8-K/A" and "2.01" not in its:
            return "current report (8-K/A)", 0, "exists, not pulled: low learning value (8-K/A without item 2.01)"
        if its & EIGHTK_ALWAYS:
            return "current report (8-K learning item)", 1, None
        if its & EIGHTK_IF_EX99:
            return "current report (8-K 7.01/8.01)", 1, None      # kept only if an EX-99 is present (decided at index time)
        return "current report (8-K other items)", 0, "exists, not pulled: low learning value (8-K items " + ",".join(sorted(its)) + ")"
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
    return False, "exhibit type not on allow-list"
