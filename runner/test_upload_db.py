"""python -I runner/test_upload_db.py : no 0-byte database copy can be written, and a run that dies leaves no empty
file under a copy's name (fake Drive, no network)."""
import hashlib, os, sqlite3, sys, tempfile, threading
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import drive_store as ds
import upload_db


class Req:
    def __init__(s, f): s.f = f
    def execute(s, num_retries=0): return s.f()


class Files:
    def __init__(s): s.items = {}
    def create(s, body, fields=None, media_body=None):
        def go():
            i = f"id{len(s.items)}"; s.items[i] = {"name": body["name"], "body": b""}; return {"id": i}
        return Req(go)
    def get(s, fileId, fields=None): return Req(lambda: {"size": len(s.items[fileId]["body"])})
    def update(s, fileId, media_body, body=None, fields=None):
        def go():
            data = media_body.getbytes(0, media_body.size())
            s.items[fileId].update(name=body["name"], body=data)
            return {"md5Checksum": hashlib.md5(data).hexdigest(), "size": len(data)}
        return Req(go)


class Svc:
    def __init__(s): s._f = Files()
    def files(s): return s._f


fail = 0
def check(label, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + label); fail |= (not ok)


st = ds.DriveStore.__new__(ds.DriveStore)
st._folder = lambda parent, name: "dbid"; st.root = "r"; st._local = threading.local(); st._local.svc = Svc()
items = st._local.svc._f.items
d = tempfile.mkdtemp()
rid = st.reserve("_db/pull_20260101_000000.sqlite")
check("a reservation (all that a dead run leaves) is not named like a copy", items[rid]["name"] == "reserved_pull_20260101_000000.sqlite")
res = os.path.join(d, "r.id"); open(res, "w").write(f"{rid} _db/pull_20260101_000000.sqlite")
for label, data in (("empty", b""), ("non-SQLite", b"oops")):
    p = os.path.join(d, label); open(p, "wb").write(data)
    for args in ([None, p, res], [None, p]):
        try:
            upload_db.main(args, st); check(f"{label} file is refused", False)
        except SystemExit:
            check(f"{label} file is refused ({'reserved' if len(args) > 2 else 'new'} path), nothing written", len(items) == 1 and items[rid]["body"] == b"")
try:
    st.fill(rid, b"", "_db/x"); check("fill refuses an empty body", False)
except ValueError:
    check("fill refuses an empty body", True)
good = os.path.join(d, "good.sqlite"); c = sqlite3.connect(good); c.execute("create table t(x)"); c.commit(); c.close()
upload_db.main([None, good, res], st)
check("a real database fills the reservation and takes the copy name",
      items[rid]["name"] == "pull_20260101_000000.sqlite" and items[rid]["body"] == open(good, "rb").read())
print("all ok" if not fail else "FAILED"); sys.exit(fail)
