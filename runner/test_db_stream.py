"""python -I runner/test_db_stream.py : a 200 MB database copy is restored and saved with under 100 MB of extra memory.
The real Google client runs over a fake network (no network, no Drive) that answers byte ranges and resumable uploads, and
refuses one download piece and one upload piece with a 503, so a retried piece must still give the exact file.
Each direction runs in its own process; memory is that process's peak (operating system's figure) minus its peak just before."""
import hashlib, json, os, re, shutil, sqlite3, subprocess, sys, tempfile, threading
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
SIZE, LIMIT = 200 * 2**20, 100 * 2**20
NAME = "pull_20260101_000000.sqlite"


def peak():
    """Peak memory of this process in bytes."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes as w
        class C(ctypes.Structure):
            _fields_ = [("cb", w.DWORD), ("faults", w.DWORD)] + [(n, ctypes.c_size_t) for n in ("peak", "ws", "a", "b", "c", "d", "e", "f")]
        k = ctypes.WinDLL("kernel32"); k.GetCurrentProcess.restype = w.HANDLE
        k.K32GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.POINTER(C), w.DWORD]
        c = C(); c.cb = ctypes.sizeof(C)
        if not k.K32GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(c), c.cb):
            raise OSError("no memory figure")
        return c.peak
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        while b := f.read(2**20):
            h.update(b)
    return h.hexdigest()


class Net:
    """Fake Drive behind the real client: `src` is the stored copy, uploads land in `out`."""
    def __init__(s, src, out): s.src, s.out, s.failed, s.pieces, s.renamed = src, out, set(), 0, None

    def once(s, key):
        first = key not in s.failed; s.failed.add(key); return first

    def request(s, uri, method="GET", body=None, headers=None, **k):
        import httplib2
        def ans(status, data=b"", **h): return httplib2.Response({"status": str(status), **h}), data
        def js(o): return ans(200, json.dumps(o).encode(), **{"content-type": "application/json"})
        headers = {a.lower(): b for a, b in (headers or {}).items()}
        if uri == "http://fake/session":
            a, b, total = (int(x) for x in re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", headers["content-range"]).groups())
            data = body if isinstance(body, bytes) else body.read()
            if a and s.once("up"):
                return ans(503, b"busy")
            if len(data) != b - a + 1 or os.path.getsize(s.out) != a:
                return ans(400, b"wrong piece")
            with open(s.out, "ab") as f:
                f.write(data)
            s.pieces += 1
            if b + 1 < total:
                return ans(308, range=f"bytes=0-{b}")
            return js({"id": "new", "md5Checksum": md5(s.out), "size": str(os.path.getsize(s.out))})
        if "/upload/" in uri:
            s.renamed = json.loads(body)["name"]; open(s.out, "wb").close()
            return ans(200, location="http://fake/session")
        if "alt=media" in uri:
            n = os.path.getsize(s.src)
            a, b = (int(x) for x in headers["range"][6:].split("-")) if "range" in headers else (0, n - 1)
            if s.once("down"):
                return ans(503, b"busy")
            with open(s.src, "rb") as f:
                f.seek(a); data = f.read(b - a + 1)
            s.pieces += 1
            return ans(206, data, **{"content-range": f"bytes {a}-{a + len(data) - 1}/{n}"})
        if "/files/rid" in uri:
            return js({"size": "0"})
        return js({"files": [{"id": "x", "name": NAME, "md5Checksum": md5(s.src), "size": str(os.path.getsize(s.src))}]})


def child(way, src, out):
    from googleapiclient.discovery import build
    import drive_store as ds, upload_db
    net = Net(src, out)
    st = ds.DriveStore.__new__(ds.DriveStore)
    st._folder = lambda parent, name: "dbid"; st.root = "r"; st._local = threading.local()
    st._local.svc = build("drive", "v3", http=net, cache_discovery=False, static_discovery=True)
    before = peak()
    if way == "restore":
        ok = st.restore_latest_db(out) == NAME
    else:
        res = out + ".id"
        with open(res, "w") as f:
            f.write(f"rid _db/{NAME}")
        upload_db.main([None, src, res], st); ok = net.renamed == NAME
    print(json.dumps({"extra": peak() - before, "ok": ok, "pieces": net.pieces, "refused": sorted(net.failed)}))


def main():
    fail = 0
    def check(label, ok):
        nonlocal fail
        print(("ok   " if ok else "FAIL ") + label); fail |= (not ok)
    d = tempfile.mkdtemp()
    try:
        src = os.path.join(d, "src.sqlite"); c = sqlite3.connect(src); c.execute("create table t(x)"); c.commit(); c.close()
        seed = os.urandom(2**20 - 8)
        with open(src, "ab") as f:
            for i in range(SIZE // 2**20):
                f.write(i.to_bytes(8, "big") + seed)   # every MB differs, so a swapped or repeated piece shows
        want = md5(src)
        runs = {w: subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), w, src, os.path.join(d, w)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for w in ("restore", "upload")}
        for w, p in runs.items():
            so, se = p.communicate(timeout=300)
            if p.returncode:
                check(f"{w}: ran ({se.strip().splitlines()[-1] if se.strip() else 'no message'})", False); continue
            r = json.loads(so.strip().splitlines()[-1])
            check(f"{w}: the {os.path.getsize(src) // 2**20} MB file is exact after a refused piece ({r['pieces']} pieces)",
                  r["ok"] and len(r["refused"]) == 1 and md5(os.path.join(d, w)) == want)
            check(f"{w}: {r['extra'] / 2**20:.0f} MB of extra memory, under {LIMIT // 2**20}", r["extra"] < LIMIT)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("all ok" if not fail else "FAILED"); return int(fail)


if __name__ == "__main__":
    if len(sys.argv) == 4:
        child(*sys.argv[1:])
    else:
        sys.exit(main())
