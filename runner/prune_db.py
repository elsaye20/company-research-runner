"""Which old _db/pull_<YYYYMMDD>_<HHMMSS>.sqlite copies to prune (D-035): keep the newest 3, plus the newest copy of each
UTC day older than those; everything else is a candidate. Pure planning: it moves nothing. Empty reserve files (size 0) and
names that do not match the pattern are never candidates and never counted as keepers.
Usage: python -I prune_db.py <listing.json>   (JSON list of {id,name,size}); prints 'KEEP|PRUNE <id> <name>' lines."""
import json, re, sys

PAT = re.compile(r"pull_(\d{8})_(\d{6})\.sqlite")


def plan(files, keep_newest=3):
    """files: [{id,name,size}] -> (keep, prune) lists of the same dicts, newest first."""
    ok = [f for f in files if PAT.fullmatch(f["name"]) and int(f.get("size", 0)) > 0]
    ok.sort(key=lambda f: f["name"], reverse=True)   # the name is the UTC time
    keep, prune, days = list(ok[:keep_newest]), [], set()
    for f in ok[keep_newest:]:
        day = PAT.fullmatch(f["name"]).group(1)
        if day in days:
            prune.append(f)
        else:
            days.add(day); keep.append(f)
    return keep, prune


if __name__ == "__main__":
    k, p = plan(json.load(open(sys.argv[1])))
    for f in k:
        print("KEEP", f["id"], f["name"])
    for f in p:
        print("PRUNE", f["id"], f["name"])
