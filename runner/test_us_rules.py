"""python -I runner/test_us_rules.py : D-037 8-K items, 8-K/A 4.01/4.02 and EX-16, for new filings and for rows an earlier run listed.
With a database path, applies both steps to it (use a copy) and prints counts."""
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
    def snap():
        return (dict(con.execute("SELECT status, count(*) FROM document GROUP BY 1")),
                con.execute("SELECT count(*) FROM filing WHERE form='8-K' AND pull=1").fetchone()[0],
                con.execute("SELECT count(*) FROM filing WHERE pull=1").fetchone()[0])
    before = snap(); print("before (documents by status, 8-K pulled, all pulled)", before)
    print("D-037 (filings, documents)", apply_d037(con, db.now()))
    after = snap(); print("after", after)
    print("8-K/A and EX-16 (filings, documents)", apply_auditor_letters(con, db.now()))
    after = snap(); print("after both", after)
    again = (apply_d037(con, db.now()), apply_auditor_letters(con, db.now())); print("second run", again)
    check("second run changes nothing", again == ((0, 0), (0, 0)))
    for item in sorted(NEW_8K_ITEMS):
        print(item, "8-K filings pulled", con.execute("SELECT count(*) FROM filing WHERE form='8-K' AND pull=1 AND ','||replace(items,' ','')||',' LIKE ?",
              (f"%,{item},%",)).fetchone()[0])
    check("stored documents unchanged", before[0].get("stored") == after[0].get("stored"))
    sys.exit(fail)

check("new 8-K items pulled", all(classify_filing("8-K", i + ",9.01")[1] == 1 for i in NEW_8K_ITEMS))
check("other 8-K item still not pulled", classify_filing("8-K", "5.07")[1] == 0)
check("8-K/A with 4.01, 4.02 or 2.01 pulled", all(classify_filing("8-K/A", i + ",9.01")[1] == 1 for i in ("2.01", "4.01", "4.02")))
check("other 8-K/A still not pulled", all(classify_filing("8-K/A", i)[1] == 0 for i in ("2.04", "5.02", "9.01")))
check("2.04 pulled", classify_filing("8-K", "2.04")[1] == 1)
check("EX-16 kept", all(keep_document(None, "8-K", "4.01", x, False)[0] for x in ("EX-16", "EX-16.1")))
check("images and main document rules unchanged", keep_document(None, "8-K", "2.02,9.01", "8-K", True) == (True, None)
      and keep_document(None, "10-K", "", "GRAPHIC", False, True) == (True, None))
con = db.connect(":memory:")
for i, form, items, pull, why, status in ((1, "8-K", "4.02,9.01", 0, LOW_8K + "4.02,9.01)", "expected"), (2, "8-K", "5.07", 0, LOW_8K + "5.07)", "expected"),
                                          (3, "8-K/A", "4.02", 0, LOW_8KA + "item 2.01)", "expected"), (4, "8-K", "2.05,8.01", 1, None, "done")):
    con.execute("INSERT INTO filing(id,source,accession,form,items,pull,not_pulled_reason,status) VALUES(?,'SEC',?,?,?,?,?,?)",
                (i, str(i), form, items, pull, why, status))
con.execute("INSERT INTO document(id,filing_id,filename,pull,not_pulled_reason,status) VALUES(1,4,'m.htm',0,?,'not pulled')", (NO_EX99,))
check("earlier rows taken back once", apply_d037(con, "t") == (1, 1) and apply_d037(con, "t") == (0, 0))
check("only the new-item 8-Ks changed", [r[0] for r in con.execute("SELECT pull FROM filing ORDER BY id")] == [1, 0, 0, 1]
      and con.execute("SELECT status FROM filing WHERE id=4").fetchone()[0] == "indexed"
      and con.execute("SELECT pull, status FROM document").fetchone() == (1, "expected"))
check("8-K/A taken back once", apply_auditor_letters(con, "t") == (1, 0) and apply_auditor_letters(con, "t") == (0, 0)
      and con.execute("SELECT pull, status, not_pulled_reason FROM filing WHERE id=3").fetchone() == (1, "expected", None))
for i, items, status, why in ((5, "4.01", "done", None), (6, "7.01", "done", NO_EX99)):
    con.execute("INSERT INTO filing(id,source,accession,form,items,pull,status) VALUES(?,'SEC',?,'8-K',?,1,?)", (i, str(i), items, status))
    for n, (kind, reason) in enumerate((("8-K", why), ("EX-16.1", OFF_LIST), ("EX-10", OFF_LIST))):
        con.execute("INSERT INTO document(id,filing_id,filename,doc_type,pull,not_pulled_reason,status) VALUES(?,?,?,?,?,?,?)",
                    (i * 10 + n, i, f"{n}.htm", kind, int(reason is None), reason, "stored" if reason is None else "not pulled"))
check("EX-16 taken back once, held-back filing left alone", apply_auditor_letters(con, "t") == (0, 1) and apply_auditor_letters(con, "t") == (0, 0)
      and [r[0] for r in con.execute("SELECT id FROM document WHERE pull=1 AND status='expected' AND filing_id IN (5,6)")] == [51]
      and [r[0] for r in con.execute("SELECT status FROM filing WHERE id IN (5,6) ORDER BY id")] == ["indexed", "done"])
print("all ok" if not fail else "FAILED"); sys.exit(fail)
