"""Create this run's empty database copy on Drive now, while Drive still accepts new items (D-027).
Writes '<drive id> <name>' to <reserve.id>. Usage: python -I reserve_db.py <reserve.id>"""
import sys, os, datetime
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drive_store import DriveStore

name = "_db/pull_" + datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S") + ".sqlite"
fid = DriveStore().reserve(name)
open(sys.argv[1], "w").write(f"{fid} {name}")
print("reserved", name)
