"""Verify one downloaded document. Returns (ok, result_text). The result text names every check and its outcome,
so 'verified' always says exactly what was proven.

Checks:
 1. not empty; size == HTTP Content-Length and == SEC index size (an error/login page cannot match SEC's own size)
 2. content type from the bytes themselves (magic) agrees with SEC's declared file
 3. opens: PDF parses with a page count; HTML/text parses and has text
 4. identity: inline-XBRL dei:EntityCentralIndexKey == record CIK, dei:DocumentPeriodEndDate == record period.
    Documents without those tags: identity rests on SEC's archive path (CIK/accession) + exact size, stated as such.
"""
import re, io, datetime, html, html.parser
import pypdf                                    # at the top: a missing library stops the run, never marks a document failed

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


def magic(body):
    h = body[:2048].lstrip()
    if body[:5] == b"%PDF-": return "pdf"
    if body[:8] == b"\x89PNG\r\n\x1a\n": return "png"
    if body[:3] == b"\xff\xd8\xff": return "jpg"
    if body[:6] in (b"GIF87a", b"GIF89a"): return "gif"
    if body[:4] == b"PK\x03\x04": return "zip"
    low = h[:2048].lower()
    if low.startswith(b"<?xml") or b"<html" in low or b"<!doctype html" in low or b"<xbrl" in low: return "html"
    try:
        body[:4096].decode("utf-8"); return "text"
    except UnicodeDecodeError:
        try:
            body[:4096].decode("latin-1"); return "text"
        except Exception:
            return "binary"


EXPECT = {".pdf": {"pdf"}, ".htm": {"html", "text"}, ".html": {"html", "text"}, ".xml": {"html", "text"},
          ".txt": {"text", "html"}, ".png": {"png"}, ".jpg": {"jpg"}, ".jpeg": {"jpg"}, ".gif": {"gif"}, ".zip": {"zip"}}

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif"}


class _T(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(); self.n = 0
    def handle_data(self, d):
        self.n += len(d.strip())


def parse_date(raw):
    s = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", raw))).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d %B %Y", "%B %d, %Y", "%B %d %Y", "%b. %d, %Y", "%b %d, %Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            pass
    m = re.fullmatch(r"([A-Za-z]+)\s+(\d{1,2})\s*,?\s*(\d{4})", s)
    if m and m.group(1).lower() in MONTHS:
        return datetime.date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2))).isoformat()
    return None


def dei(text, name):
    """Inner content of the first ix:nonNumeric element named dei:<name>, following nested ix:nonNumeric tags."""
    m = re.search(r'<ix:nonNumeric[^>]*name="dei:' + name + r'"[^>]*>', text, re.I)
    if not m:
        return None
    depth, pos = 1, m.end()
    for t in re.finditer(r'<(/?)ix:nonNumeric\b[^>]*>', text[pos:], re.I):
        depth += -1 if t.group(1) else 1
        if depth == 0:
            return text[pos:pos + t.start()]
    return None


def verify_document(body, filename, doc_type, content_length, index_size, cik, period):
    out = []
    if not body:
        return False, "empty file"
    n = len(body)
    if content_length and str(content_length).isdigit() and int(content_length) != n:
        return False, f"truncated: {n} bytes vs Content-Length {content_length}"
    if index_size and int(index_size) != n:
        return False, f"size {n} != SEC index size {index_size}"
    out.append(f"size {n} = " + ("SEC index size" if index_size else "Content-Length" if content_length else "no reference size"))
    kind = magic(body)
    ext = ("." + filename.rsplit(".", 1)[-1].lower()) if "." in filename else ""
    if ext in EXPECT and kind not in EXPECT[ext]:
        # SEC itself names some images with the wrong extension: accepted when the bytes are a real image and the size equals SEC's index
        if not (ext in IMAGE_EXT and kind in ("png", "jpg", "gif") and index_size):
            return False, f"content is {kind}, file declared {ext}"
        out.append(f"NOTE image is {kind}, SEC named it {ext}")
    out.append(f"type {kind}")
    if kind == "pdf":
        try:
            pages = len(pypdf.PdfReader(io.BytesIO(body)).pages)
            if pages < 1: return False, "pdf has no pages"
            out.append(f"pdf opens, {pages} pages")
        except Exception as e:
            return False, f"pdf does not open: {type(e).__name__}"
    elif kind in ("html", "text"):
        txt = body.decode("utf-8", errors="replace")
        t = _T()
        try:
            t.feed(txt); t.close()
        except Exception as e:
            return False, f"html does not parse: {type(e).__name__}"
        if t.n == 0:
            return False, "no text content"
        out.append(f"parses, {t.n} text chars")
        c = dei(txt, "EntityCentralIndexKey")
        if c is not None:
            cv = re.sub(r"<[^>]+>|\D", "", c)
            if not cv or int(cv) != int(cik):
                return False, f"CIK in document {cv} != record {cik}"
            out.append("CIK tag matches")
            p = dei(txt, "DocumentPeriodEndDate")
            if p is not None and period:
                pd = parse_date(p)
                if pd is None:
                    out.append(f"period tag not machine-readable ({re.sub(r'<[^>]+>', '', p).strip()[:30]}); period NOT checked")
                elif pd != period:
                    return False, f"period in document {pd} != record {period}"
                else:
                    out.append("period tag matches")
            else:
                out.append("no period tag; period NOT checked")
        else:
            out.append("no XBRL identity tags; identity = SEC archive path + exact size")
    else:
        out.append("identity = SEC archive path + exact size")
    return True, "; ".join(out)
