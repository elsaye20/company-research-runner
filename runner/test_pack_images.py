"""Tests for pack_images.py (no Drive, no network). Run: python -I runner/test_pack_images.py"""
import hashlib, os, sys, unittest, zipfile, io
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pack_images as p

M = [("a_g1.jpg", b"\xff\xd8abc"), ("a_g2.gif", b"GIF89a"), ("z.png", b"")]
EXP = [(n, hashlib.md5(b).hexdigest(), len(b)) for n, b in M]


class T(unittest.TestCase):
    def test_same_input_same_bytes(self):
        self.assertEqual(p.build_zip(M), p.build_zip(list(M)))

    def test_stored_and_fixed_time(self):
        for i in zipfile.ZipFile(io.BytesIO(p.build_zip(M))).infolist():
            self.assertEqual(i.compress_type, zipfile.ZIP_STORED)
            self.assertEqual(i.date_time, p.FIXED_TIME)

    def test_check_ok(self):
        self.assertEqual(p.check_zip(p.build_zip(M), EXP), (3, 0, 0, True, True))

    def test_check_detects_changed_missing_extra_order(self):
        bad = p.build_zip([("a_g1.jpg", b"changed"), ("a_g2.gif", b"GIF89a"), ("extra.png", b"x")])
        ok, miss, extra, order, _ = p.check_zip(bad, EXP)
        self.assertEqual((ok, miss, extra, order), (1, 1, 1, False))
        self.assertFalse(p.check_zip(p.build_zip(M[::-1]), EXP)[3])

    def test_names(self):
        self.assertEqual(p.archive_name("0001-26-1"), "_images__0001-26-1.zip")
        self.assertEqual(p.safe_name("a b(1).jpg"), "a_b_1_.jpg")


unittest.main()
