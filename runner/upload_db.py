"""Copy the run database to Drive as _db/pull_<UTC time>.sqlite (never overwrites).
With a reserve file (written by reserve_db.py at the start of the run), the copy fills that empty file, so it still
lands when Drive refuses new items (D-027). Usage: python -I upload_db.py <pull.sqlite> [<reserve.id>]"""
import sys, os, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drive_store import DriveStore, DriveStop

p = sys.argv[1]; body = open(p, "rb").read(); s = DriveStore()
rid = open(sys.argv[2]).read().split() if len(sys.argv) > 2 and os.path.exists(sys.argv[2]) else None
if rid:
    print("db copy", rid[1], s.fill(rid[0], body), "(reserved)")
else:
    name = "_db/pull_" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S") + ".sqlite"
    fid, md5 = s.put(name, body)
    print("db copy", name, md5)
