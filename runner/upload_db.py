"""Copy the run database to Drive as _db/pull_<UTC time>.sqlite (never overwrites). Usage: python -I upload_db.py <pull.sqlite>"""
import sys, os, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drive_store import DriveStore

p = sys.argv[1]
name = "_db/pull_" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S") + ".sqlite"
fid, md5 = DriveStore().put(name, open(p, "rb").read())
print("db copy", name, md5)
