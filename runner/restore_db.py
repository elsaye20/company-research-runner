"""Restore the newest database copy from Drive so a run continues where the last one stopped.
Usage: python -I restore_db.py <pull.sqlite>"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drive_store import DriveStore

if os.path.exists(sys.argv[1]):
    raise SystemExit("refusing to overwrite an existing database")
from drive_store import NoUsableCopy
try:
    name = DriveStore().restore_latest_db(sys.argv[1])
except NoUsableCopy as e:
    raise SystemExit(f"STOP, no chain: {e}")   # non-zero: the workflow must not start from an empty database
print("restored:", name or "none (_db is empty: first run)")
