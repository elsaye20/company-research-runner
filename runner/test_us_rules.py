"""python -I runner/test_us_rules.py : D-036 rules, for new filings and for rows an earlier run stored.
With a database path, applies D-036 to it (use a copy) and prints counts by reason."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import db
from us_rules import *

fail = 0
def check(label, ok):
    global fail
    print(("ok   " if ok else "FAIL ") + label); fail |= (not ok)

if len(sys.argv) > 1:
    con = db.connect(sys.argv[1])
    print("changed", apply_d036(con, db.now()), "8-K added", apply_d037(con, db.now())); print("second run changes", apply_d036(con, db.now()), apply_d037(con, db.now()))
    for r in con.execute("SELECT not_pulled_reason, status, count(*), sum(bytes), count(drive_id) FROM document WHERE not_pulled_reason LIKE 'D-036%' GROUP BY 1,2"):
        print(r)
    print("indexed filings with nothing left to fetch", con.execute("""SELECT count(*) FROM filing f WHERE status='indexed' AND pull=1 AND NOT EXISTS
        (SELECT 1 FROM document d WHERE d.filing_id=f.id AND d.pull=1 AND d.status!='stored')""").fetchone()[0])
    sys.exit(0)

check("images never pulled, even as main document", keep_document("10-K", "", "GRAPHIC", True, False) == (False, NO_IMAGES))
check("6-K cover with EX-99 pulled (D-037)", keep_document("6-K", None, "6-K", True, True) == (True, None))
check("6-K cover without EX-99 pulled", keep_document("6-K", None, "6-K", True, False) == (True, None))
check("6-K/A cover pulled", keep_document("6-K/A", None, "6-K/A", True, True)[0])
check("8-K 2.02,9.01 with EX-99 not pulled", keep_document("8-K", "2.02,9.01", "8-K", True, True) == (False, NO_8K_COVER))
check("8-K 2.02 with another item pulled", keep_document("8-K", "2.02,5.02,9.01", "8-K", True, True)[0])
check("8-K 2.02 without EX-99 pulled", keep_document("8-K", "2.02,9.01", "8-K", True, False)[0])
check("EX-99 kept", keep_document("8-K", "2.02,9.01", "EX-99.1", False, True) == (True, None))

check("new 8-K items pulled", all(classify_filing("8-K", i + ",9.01")[1] == 1 for i in ("4.01", "4.02", "1.03", "2.05", "2.06")))
check("other 8-K item still not pulled", classify_filing("8-K", "5.07")[1] == 0)
c2 = db.connect(":memory:")
for i, form, items in ((1, "8-K", "4.02,9.01"), (2, "8-K", "5.07"), (3, "8-K/A", "4.02")):
    cls, pull, why = ("x", 0, LOW_8K + items + ")")
    c2.execute("INSERT INTO filing(id,source,accession,form,items,pull,not_pulled_reason,status) VALUES(?,'SEC',?,?,?,?,?,'expected')", (i, str(i), form, items, pull, why))
check("earlier 8-K rows with a new item are taken back", apply_d037(c2, "t") == 1 and apply_d037(c2, "t") == 0
      and [r[0] for r in c2.execute("SELECT pull FROM filing ORDER BY id")] == [1, 0, 0])

con = db.connect(":memory:")
con.execute("INSERT INTO filing(id,source,accession,form,items,primary_doc,pull,status) VALUES(1,'SEC','a','8-K','2.02,9.01','m.htm',1,'indexed')")
for i, typ, fn, status, pull, why in ((1, "8-K", "m.htm", "stored", 1, None), (2, "EX-99.1", "e.htm", "stored", 1, None),
                                      (3, "GRAPHIC", "g.jpg", "not pulled", 0, IMAGE_LATER)):
    con.execute("INSERT INTO document(id,filing_id,doc_type,filename,status,pull,not_pulled_reason,drive_id) VALUES(?,1,?,?,?,?,?,'x')",
                (i, typ, fn, status, pull, why))
check("earlier rows: cover and image changed", apply_d036(con, "t") == {NO_IMAGES: 1, NO_8K_COVER: 1})
check("stored cover keeps its Drive id", con.execute("SELECT status,pull,drive_id FROM document WHERE id=1").fetchone() == ("not pulled", 0, "x"))
check("exhibit untouched", con.execute("SELECT status FROM document WHERE id=2").fetchone()[0] == "stored")
check("filing with nothing left is done", con.execute("SELECT status FROM filing").fetchone()[0] == "done")
check("idempotent", apply_d036(con, "t") == {})
print("all ok" if not fail else "FAILED"); sys.exit(fail)
