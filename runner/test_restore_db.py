"""python -I runner/test_restore_db.py : restore_latest_db with a fake Drive (no network)."""
import os, sys, hashlib, tempfile
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drive_store as ds

class Req:
    def __init__(s, v): s.v = v
    def execute(s, num_retries=0): return s.v

class Files:
    def __init__(s, items, page): s.items, s.page = items, page
    def list(s, q, orderBy, pageSize, pageToken=None, fields=None):
        items = sorted(s.items, key=lambda h: h["name"], reverse=True)
        a = int(pageToken or 0); b = a + s.page
        return Req({"files": items[a:b], **({"nextPageToken": str(b)} if b < len(items) else {})})
    def get_media(s, fileId): return Req(next(h["body"] for h in s.items if h["id"] == fileId))

class Svc:
    def __init__(s, items, page=3): s._f = Files(items, page)
    def files(s): return s._f

def store(items, page=3):
    st = ds.DriveStore.__new__(ds.DriveStore)
    st._folder = lambda parent, name: "dbid"; st.root = "r"; import threading; st._local = threading.local(); st._local.svc = Svc(items, page)
    return st

def item(name, body):
    return {"id": name, "name": name, "size": len(body), "md5Checksum": hashlib.md5(body).hexdigest(), "body": body}

fail = 0
def check(label, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + label); fail |= (not ok)

d = tempfile.mkdtemp(); dest = os.path.join(d, "x.sqlite")
try:
    st = store([]); check("truly empty _db is a first run (None)", st.restore_latest_db(dest) is None)
    empties = [item(f"pull_2026-12-1{i}.sqlite", b"") for i in range(6)]
    try:
        store(empties).restore_latest_db(dest); check("6 empty reserves raise, not 'first run'", False)
    except ds.NoUsableCopy:
        check("6 empty reserves raise NoUsableCopy (no chain)", not os.path.exists(dest))
    good = item("pull_2026-12-01.sqlite", b"data")
    got = store(empties + [good]).restore_latest_db(dest)
    check("an older good copy under 6 empty reserves (page size 3) is found", got == good["name"] and open(dest, "rb").read() == b"data")
    os.remove(dest)
    bad = dict(item("pull_2026-12-20.sqlite", b"zz"), md5Checksum="0" * 32)
    got = store([bad, good]).restore_latest_db(dest)
    check("a newest copy that fails its MD5 falls back to the next", got == good["name"])
    os.remove(dest)
    try:
        store([bad]).restore_latest_db(dest); check("only a bad MD5 copy raises", False)
    except ds.NoUsableCopy:
        check("only a bad MD5 copy raises NoUsableCopy", True)
finally:
    import shutil; shutil.rmtree(d, ignore_errors=True)
print("all ok" if not fail else "FAILED"); sys.exit(fail)
