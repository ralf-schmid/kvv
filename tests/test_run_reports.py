import datetime as dt
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="kvv-test-rr-"))
import common as c  # noqa: E402
import run_reports as rr  # noqa: E402

T = lambda *a: dt.datetime(*a, tzinfo=c.TZ)


class Planung(unittest.TestCase):
    def test_next_run_montag_5_uhr(self):
        self.assertEqual(rr.next_run(T(2026, 12, 15, 12, 0)), T(2026, 12, 21, 5, 0))   # Di -> naechster Mo
        self.assertEqual(rr.next_run(T(2026, 12, 21, 4, 59)), T(2026, 12, 21, 5, 0))
        self.assertEqual(rr.next_run(T(2026, 12, 21, 5, 0)), T(2026, 12, 28, 5, 0))

    def test_last_week(self):
        self.assertEqual(rr.last_week(T(2026, 12, 21, 5, 0)), (dt.date(2026, 12, 14), dt.date(2026, 12, 21)))
        self.assertEqual(rr.last_week(T(2026, 12, 27, 23, 0)), (dt.date(2026, 12, 14), dt.date(2026, 12, 21)))  # So

    def test_verpasster_bericht(self):
        d = tempfile.mkdtemp()
        # Mo 04:00: letzter Termin war Mo 14.12. 05:00 -> Woche 07.12.-14.12., nicht die laufende
        self.assertEqual(rr.missed(T(2026, 12, 21, 4, 0), d), T(2026, 12, 14, 5, 0))
        self.assertEqual(rr.last_week(T(2026, 12, 14, 5, 0)), (dt.date(2026, 12, 7), dt.date(2026, 12, 14)))
        self.assertEqual(rr.missed(T(2026, 12, 22, 9, 0), d), T(2026, 12, 21, 5, 0))
        open(os.path.join(d, "bericht_2026-12-14_2026-12-21.html"), "w").close()
        self.assertIsNone(rr.missed(T(2026, 12, 22, 9, 0), d))   # schon erzeugt

    def test_nachholen_nur_mit_daten(self):
        self.assertFalse(rr.has_polls(dt.date(2026, 12, 7), dt.date(2026, 12, 14)))
        con = c.connect()
        con.execute("INSERT INTO polls(ts,ok) VALUES (?,1)", (int(T(2026, 12, 9, 7, 0).timestamp()),))
        con.commit()
        con.close()
        self.assertTrue(rr.has_polls(dt.date(2026, 12, 7), dt.date(2026, 12, 14)))


if __name__ == "__main__":
    unittest.main()
