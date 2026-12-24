"""Copy the run database to Drive as _db/pull_<UTC time>.sqlite (never overwrites).
With a reserve file (written by reserve_db.py at the start of the run), the copy fills that empty file, so it still
lands when Drive refuses new items (D-027). Usage: python -I upload_db.py <pull.sqlite> [<reserve.id>]"""
import sys, os, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drive_store import DriveStore, DriveStop

def read_db(p):
    """The path of a database file, checked, for DriveStore.put/fill, which read it in pieces (never whole in memory).
    Refuses anything that is not a non-empty SQLite file, so no 0-byte copy is written."""
    with open(p, "rb") as f:
        head = f.read(16)
    if head != b"SQLite format 3\x00":
        raise SystemExit(f"refusing to copy: not a SQLite database ({os.path.getsize(p)} bytes)")
    return str(p)


def main(argv, store=None):
    body = read_db(argv[1]); s = store or DriveStore()
    rid = open(argv[2]).read().split() if len(argv) > 2 and os.path.exists(argv[2]) else None
    if rid:
        print("db copy", rid[1], s.fill(rid[0], body, rid[1]), "(reserved)")
    else:
        name = "_db/pull_" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S") + ".sqlite"
        fid, md5 = s.put(name, body)
        print("db copy", name, md5)


if __name__ == "__main__":
    main(sys.argv)
