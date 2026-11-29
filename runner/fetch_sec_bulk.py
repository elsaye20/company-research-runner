"""Download one SEC bulk file (submissions.zip or companyfacts.zip) to a given folder.
Usage: python -I fetch_sec_bulk.py <name> <outdir>
"""
import sys, os, urllib.request, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sec_ua import sec_user_agent, assert_sec_host

name, outdir = sys.argv[1], sys.argv[2]
url = f"https://www.sec.gov/Archives/edgar/daily-index/bulkdata/{name}"
assert_sec_host(url)
os.makedirs(outdir, exist_ok=True)
dest = os.path.join(outdir, name)
req = urllib.request.Request(url, headers={"User-Agent": sec_user_agent(), "Accept-Encoding": "identity"})
t = time.time()
with urllib.request.urlopen(req, timeout=120) as r, open(dest + ".part", "wb") as f:
    total = int(r.headers.get("Content-Length") or 0)
    while True:
        b = r.read(1 << 20)
        if not b:
            break
        f.write(b)
got = os.path.getsize(dest + ".part")
if total and got != total:
    raise SystemExit(f"truncated: {got} of {total}")
os.replace(dest + ".part", dest)
print(f"{name}: {got/1e9:.2f} GB in {time.time()-t:.0f}s (Content-Length {total})")
