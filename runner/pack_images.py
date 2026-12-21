"""IMG-ARCHIVE-PILOT: prove one ZIP per filing for the images of the pilot filings (docs/drive-item-limit-design.md 4, 5).

Reads the pilot database copy (by name, read only) and the loose images on Drive (by id, each checked against its
database MD5). Writes only under  <pull root>/_archive_test/ . Never touches US/ or _db/, never contacts SEC, never
deletes, moves or overwrites (DriveStore.put refuses to overwrite different content).

  python -I pack_images.py build   <work> [--limit N]   pack the first N filings (default all); existing archives are skipped
  python -I pack_images.py snapshot <work> <out.json>   id, MD5, size, modifiedTime of every archive (for the stop/restart check)
  python -I pack_images.py compare <a.json> <b.json>    same id, MD5, modifiedTime in both; counts
  python -I pack_images.py verify  <work> [--limit N]               download every archive, re-hash every member against the database
  python -I pack_images.py rebuild <work>               second, independent build from fresh downloads; MD5 must equal Drive's
  python -I pack_images.py unpack  <work>               one filing unpacked beside its page == the loose layout
Env: GDRIVE_CLIENT_ID, GDRIVE_CLIENT_SECRET, GDRIVE_REFRESH_TOKEN. <work> is a scratch folder."""
import hashlib, io, json, os, re, sqlite3, sys, zipfile
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

DB_NAME = "pull_20261215_210346.sqlite"
TEST_ROOT = "_archive_test"
THREADS = 8
FIXED_TIME = (1980, 1, 1, 0, 0, 0)


def archive_name(accession):
    return f"_images__{accession}.zip"


def safe_name(fn):                                   # the loose layout's file name (fetch_us.path_for)
    return re.sub(r"[^A-Za-z0-9._-]+", "_", fn)


def build_zip(members):
    """members: [(sec_name, bytes)] in SEC order. Stored, fixed timestamps and attributes: same input, same bytes."""
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_STORED) as z:
        for name, body in members:
            zi = zipfile.ZipInfo(name, FIXED_TIME)
            zi.compress_type = zipfile.ZIP_STORED
            zi.create_system = 3
            zi.external_attr = 0o644 << 16
            z.writestr(zi, body)
    return bio.getvalue()


def check_zip(data, expect):
    """expect: [(name, md5, size)] in SEC order. Returns (members_ok, missing, extra, order_ok, method_ok)."""
    z = zipfile.ZipFile(io.BytesIO(data))
    infos = z.infolist()
    names = [i.filename for i in infos]
    method_ok = all(i.compress_type == zipfile.ZIP_STORED for i in infos)
    want = {n: (m, s) for n, m, s in expect}
    ok = 0
    for i in infos:
        if i.filename in want:
            b = z.read(i)
            if hashlib.md5(b).hexdigest() == want[i.filename][0] and len(b) == want[i.filename][1]:
                ok += 1
    missing = [n for n, _, _ in expect if n not in set(names)]
    extra = [n for n in names if n not in want] + [n for n in set(names) if names.count(n) > 1]
    return ok, len(missing), len(extra), names == [n for n, _, _ in expect], method_ok


def load_filings(dbpath):
    """[{id, accession, dir, images: [(name, md5, size, drive_id)]}] for every pilot filing with stored images."""
    con = sqlite3.connect(f"file:{dbpath.replace(os.sep, '/')}?mode=ro", uri=True)
    rows = con.execute("""SELECT f.id, f.accession, d.filename, d.md5, d.bytes, d.drive_id, d.path, d.drive_md5
                          FROM document d JOIN filing f ON f.id = d.filing_id
                          WHERE upper(d.doc_type) = 'GRAPHIC' AND d.status = 'stored'
                          ORDER BY f.id, d.seq, d.id""").fetchall()
    out, cur = [], None
    for fid, acc, fn, md5, size, did, path, dmd5 in rows:
        if md5 != dmd5 or not did or size is None:
            raise SystemExit(f"database row without a checked Drive copy: filing {fid} {fn}")
        d = path.rsplit("/", 1)[0]
        if cur is None or cur["id"] != fid:
            cur = {"id": fid, "accession": acc, "dir": d, "images": []}
            out.append(cur)
        if cur["dir"] != d or not d.endswith("__" + acc):
            raise SystemExit(f"filing {fid}: images in more than one folder")
        cur["images"].append((fn, md5, size, did))
    return out


class Drive:
    def __init__(self):
        from drive_store import DriveStore
        self.ds = DriveStore()
        self._cache = {}

    def find_dir(self, parts):
        """Folder id for a path under the pull root, or None. Never creates."""
        key = tuple(parts)
        if key in self._cache:
            return self._cache[key]
        parent = self.ds.root
        for i, p in enumerate(parts):
            k = tuple(parts[:i + 1])
            if k in self._cache:
                parent = self._cache[k]
                if parent is None:
                    return None
                continue
            from drive_store import FOLDER, _esc, _x
            q = f"name = '{_esc(p)}' and mimeType = '{FOLDER}' and '{parent}' in parents and trashed = false"
            hits = _x(self.ds.svc.files().list(q=q, fields="files(id)", pageSize=3)).get("files", [])
            if len(hits) > 1:
                raise RuntimeError(f"two folders named {p}")
            parent = hits[0]["id"] if hits else None
            self._cache[k] = parent
            if parent is None:
                return None
        return parent

    def lookup(self, filing):
        """All live files named like the archive in the filing's archive folder: [{id, md5Checksum, size, modifiedTime}]."""
        from drive_store import _esc, _x
        folder = self.find_dir([TEST_ROOT] + filing["dir"].split("/"))
        if folder is None:
            return []
        q = f"name = '{_esc(archive_name(filing['accession']))}' and '{folder}' in parents and trashed = false"
        return _x(self.ds.svc.files().list(q=q, fields="files(id,md5Checksum,size,modifiedTime)")).get("files", [])

    def get(self, fid):
        from drive_store import _x
        return _x(self.ds.svc.files().get_media(fileId=fid))

    def restore_db(self, dest):
        from drive_store import _x
        parent = self.ds._folder(self.ds.root, "_db")
        hits = _x(self.ds.svc.files().list(q=f"name = '{DB_NAME}' and '{parent}' in parents and trashed = false",
                                          fields="files(id,md5Checksum,size)")).get("files", [])
        if len(hits) != 1:
            raise SystemExit(f"{DB_NAME}: {len(hits)} copies in _db")
        body = self.get(hits[0]["id"])
        if hashlib.md5(body).hexdigest() != hits[0]["md5Checksum"] or len(body) != int(hits[0]["size"]):
            raise SystemExit("database copy does not match Drive's MD5")
        with open(dest, "wb") as f:
            f.write(body)


def fetch_images(drv, filing):
    """[(name, bytes)] in SEC order, each checked against the database MD5 and size."""
    out = []
    for name, md5, size, did in filing["images"]:
        b = drv.get(did)
        if hashlib.md5(b).hexdigest() != md5 or len(b) != size:
            raise RuntimeError(f"loose image {name} differs from the database")
        out.append((name, b))
    return out


def pool(fn, items):
    from drive_store import DriveStop
    res = []
    with ThreadPoolExecutor(THREADS) as ex:
        futs = [ex.submit(fn, it) for it in items]
        for it, f in zip(items, futs):
            try:
                res.append(f.result())
            except DriveStop:
                for g in futs:
                    g.cancel()
                print("STOP: Drive refused (quota or item limit); nothing lost, rerun resumes")
                raise SystemExit(3)
            except Exception as e:
                res.append({"id": it["id"], "error": f"{type(e).__name__}: {str(e)[:150]}"})
    return res


def report(tag, res, extra=""):
    errs = [r for r in res if "error" in r]
    for r in errs[:10]:
        print(f"  ERROR filing {r['id']}: {r['error']}")
    return errs


def cmd_build(drv, filings, limit):
    sel = filings[:limit] if limit else filings

    def one(f):
        hit = drv.lookup(f)
        if len(hit) > 1:
            raise RuntimeError("archive exists twice")
        if hit:
            return {"id": f["id"], "state": "existing"}
        data = build_zip(fetch_images(drv, f))
        ok, miss, extra, order, meth = check_zip(data, [(n, m, s) for n, m, s, _ in f["images"]])
        if ok != len(f["images"]) or miss or extra or not order or not meth:
            raise RuntimeError("archive failed its re-read")
        fid, md5 = drv.ds.put(f"{TEST_ROOT}/{f['dir']}/{archive_name(f['accession'])}", data)   # checks Drive's MD5 and size
        if md5 != hashlib.md5(data).hexdigest():
            raise RuntimeError("Drive MD5 differs")
        return {"id": f["id"], "state": "uploaded", "bytes": len(data)}

    res = pool(one, sel)
    errs = report("build", res)
    up = sum(r.get("state") == "uploaded" for r in res)
    ex = sum(r.get("state") == "existing" for r in res)
    print(f"COUNT build: filings asked {len(sel)} uploaded {up} existing-skipped {ex} errors {len(errs)} "
          f"uploaded bytes {sum(r.get('bytes', 0) for r in res)}")
    return 1 if errs else 0


def cmd_snapshot(drv, filings, out):
    def one(f):
        return {"id": f["id"], "hits": drv.lookup(f)}
    res = pool(one, filings)
    snap = {str(r["id"]): r["hits"] for r in res if "hits" in r}
    json.dump(snap, open(out, "w"))
    n = sum(len(v) for v in snap.values())
    print(f"COUNT snapshot: filings {len(filings)} with an archive {sum(1 for v in snap.values() if v)} archives {n} "
          f"filings with two {sum(1 for v in snap.values() if len(v) > 1)}")
    return 0


def cmd_compare(a, b):
    A, B = json.load(open(a)), json.load(open(b))
    kept = changed = dup = 0
    for k, va in A.items():
        if not va:
            continue
        vb = B.get(k, [])
        if len(vb) == 1 and vb[0] == va[0]:
            kept += 1
        else:
            changed += 1
    dup = sum(1 for v in B.values() if len(v) > 1)
    print(f"COUNT restart: archives after the first {sum(1 for v in A.values() if v)} runs, same id/md5/size/modifiedTime "
          f"after the restart {kept}, changed or gone {changed}; archives after restart {sum(len(v) for v in B.values())}; "
          f"filings with two archives {dup}")
    return 0 if changed == 0 and dup == 0 else 1


def cmd_verify(drv, filings):
    def one(f):
        hit = drv.lookup(f)
        if len(hit) != 1:
            return {"id": f["id"], "absent": len(hit)}
        h = hit[0]
        data = drv.get(h["id"])
        ok, miss, extra, order, meth = check_zip(data, [(n, m, s) for n, m, s, _ in f["images"]])
        return {"id": f["id"], "n": len(f["images"]), "ok": ok, "miss": miss, "extra": extra, "order": order, "meth": meth,
                "drive_eq": hashlib.md5(data).hexdigest() == h["md5Checksum"] and len(data) == int(h["size"])}
    res = pool(one, filings)
    errs = report("verify", res)
    got = [r for r in res if "n" in r]
    absent = sum(1 for r in res if "absent" in r)
    t = dict(archives=len(got), members=sum(r["n"] for r in got), ok=sum(r["ok"] for r in got), missing=sum(r["miss"] for r in got),
             extra=sum(r["extra"] for r in got), order_bad=sum(not r["order"] for r in got), not_stored=sum(not r["meth"] for r in got),
             drive_md5_size_differs=sum(not r["drive_eq"] for r in got))
    print(f"COUNT verify: filings {len(filings)} archives found {t['archives']} absent or duplicate {absent} errors {len(errs)}")
    print(f"COUNT verify members: {t['ok']} of {t['members']} equal database MD5 and size, missing {t['missing']}, extra {t['extra']}, "
          f"names out of SEC order {t['order_bad']}, members not stored {t['not_stored']}, Drive MD5/size differs from downloaded {t['drive_md5_size_differs']}")
    bad = absent or errs or t["ok"] != t["members"] or t["missing"] or t["extra"] or t["order_bad"] or t["not_stored"] or t["drive_md5_size_differs"]
    return 1 if bad else 0


def cmd_rebuild(drv, filings):
    def one(f):
        hit = drv.lookup(f)
        if len(hit) != 1:
            return {"id": f["id"], "absent": 1}
        data = build_zip(fetch_images(drv, f))
        return {"id": f["id"], "same": hashlib.md5(data).hexdigest() == hit[0]["md5Checksum"] and len(data) == int(hit[0]["size"])}
    res = pool(one, filings)
    errs = report("rebuild", res)
    same = sum(1 for r in res if r.get("same"))
    print(f"COUNT rebuild: second build from fresh downloads: {same} of {len(filings)} archives have the MD5 and size of the stored one; "
          f"differ {sum(1 for r in res if r.get('same') is False)} absent {sum(1 for r in res if 'absent' in r)} errors {len(errs)}")
    return 0 if same == len(filings) else 1


def cmd_unpack(drv, filings, dbpath, work):
    f = max(filings, key=lambda x: (len(x["images"]), -x["id"]))
    con = sqlite3.connect(f"file:{dbpath.replace(os.sep, '/')}?mode=ro", uri=True)
    docs = con.execute("""SELECT filename, md5, bytes, drive_id FROM document WHERE filing_id = ? AND status = 'stored'
                          AND upper(doc_type) != 'GRAPHIC' ORDER BY seq, id""", (f["id"],)).fetchall()
    loose = os.path.join(work, "loose"); page = os.path.join(work, "page")
    os.makedirs(loose); os.makedirs(page)
    for fn, md5, size, did in docs:                                   # the loose layout: documents and images side by side
        b = drv.get(did)
        assert hashlib.md5(b).hexdigest() == md5 and len(b) == size, fn
        open(os.path.join(loose, safe_name(fn)), "wb").write(b)
        open(os.path.join(page, safe_name(fn)), "wb").write(b)         # a copy of the page
    for fn, b in fetch_images(drv, f):
        open(os.path.join(loose, safe_name(fn)), "wb").write(b)
    hit = drv.lookup(f)
    assert len(hit) == 1
    zipfile.ZipFile(io.BytesIO(drv.get(hit[0]["id"]))).extractall(page)
    la, pa = sorted(os.listdir(loose)), sorted(os.listdir(page))
    renamed = sum(1 for n, _, _, _ in f["images"] if safe_name(n) != n)
    same = sum(1 for n in la if n in pa and open(os.path.join(loose, n), "rb").read() == open(os.path.join(page, n), "rb").read())
    # pages find their images by SEC's names: check the first document's img src names resolve beside it
    srcs = 0
    for fn, *_ in docs:
        if fn.lower().endswith((".htm", ".html")):
            t = open(os.path.join(page, safe_name(fn)), "rb").read().decode("utf-8", "replace")
            srcs = sum(1 for m in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', t, re.I) if os.path.exists(os.path.join(page, m)))
            break
    print(f"COUNT unpack: filing {f['accession']} ({len(f['images'])} images, {len(docs)} documents): loose files {len(la)}, "
          f"unpacked-beside-page files {len(pa)}, byte-identical {same}, names SEC != loose {renamed}, img src resolving in the unpacked page {srcs}")
    return 0 if la == pa and same == len(la) else 1


def main(argv):
    cmd, work = argv[1], argv[2] if len(argv) > 2 else None
    if cmd == "compare":
        return cmd_compare(argv[2], argv[3])
    os.makedirs(work, exist_ok=True)
    drv = Drive()
    dbpath = os.path.join(work, DB_NAME)
    if not os.path.exists(dbpath):
        drv.restore_db(dbpath)
    filings = load_filings(dbpath)
    imgs = sum(len(f["images"]) for f in filings)
    print(f"database {DB_NAME}: {len(filings)} filings with stored images, {imgs} images")
    lim = int(argv[argv.index("--limit") + 1]) if "--limit" in argv else 0
    if lim and cmd != "build":
        filings = filings[:lim]                       # same first N filings in every phase
    if cmd == "build":
        return cmd_build(drv, filings, lim)
    if cmd == "snapshot":
        return cmd_snapshot(drv, filings, argv[3])
    if cmd == "verify":
        return cmd_verify(drv, filings)
    if cmd == "rebuild":
        return cmd_rebuild(drv, filings)
    if cmd == "unpack":
        return cmd_unpack(drv, filings, dbpath, os.path.join(work, "unpack"))
    raise SystemExit("unknown command")


if __name__ == "__main__":
    sys.exit(main(sys.argv))
