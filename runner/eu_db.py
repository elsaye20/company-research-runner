"""EU pull's own database copies on Drive, folder _db_eu (the US chain reads only _db, so neither run can touch the other's).
Usage: python -I eu_db.py restore <eu.sqlite> | python -I eu_db.py save <eu.sqlite>"""
import sys, os, hashlib, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drive_store import DriveStore
from upload_db import read_db
DIR = "_db_eu"


def restore(s, dest):
    """Newest copy whose MD5 is Drive's. None only when the folder holds no copy; copies without a usable one stop the run."""
    if os.path.exists(dest): raise SystemExit("refusing to overwrite an existing database")
    parent = s._folder(s.root, DIR); files, tok = [], None
    while True:
        r = s.svc.files().list(q=f"'{parent}' in parents and trashed = false", pageSize=100, pageToken=tok,
                               fields="nextPageToken,files(id,name,md5Checksum,size)").execute(num_retries=5)
        files += r.get("files", []); tok = r.get("nextPageToken")
        if not tok: break
    for h in sorted(files, key=lambda h: h["name"], reverse=True):
        body = s.svc.files().get_media(fileId=h["id"]).execute(num_retries=5) if int(h.get("size", 0)) else b""
        if body and hashlib.md5(body).hexdigest() == h.get("md5Checksum"):
            with open(dest, "wb") as f: f.write(body)
            return h["name"]
    if files: raise SystemExit(f"STOP: {len(files)} copies in {DIR}, none usable")
    return None


def save(s, src):
    name = f"{DIR}/eu_" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S") + ".sqlite"
    return name, s.put(name, read_db(src))[1]


if __name__ == "__main__":
    if sys.argv[1] == "restore": print("restored:", restore(DriveStore(), sys.argv[2]) or "none (first run)")
    elif sys.argv[1] == "save": print("db copy", *save(DriveStore(), sys.argv[2]))
    else: raise SystemExit(__doc__)
