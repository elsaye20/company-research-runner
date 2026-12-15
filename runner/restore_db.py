"""Restore the newest database copy from Drive so a run continues where the last one stopped.
Usage: python -I restore_db.py <pull.sqlite>"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from drive_store import DriveStore

if os.path.exists(sys.argv[1]):
    raise SystemExit("refusing to overwrite an existing database")
print("restored:", DriveStore().restore_latest_db(sys.argv[1]) or "none (first run)")
