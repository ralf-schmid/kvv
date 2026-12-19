"""Moegliche Erstattungsfaelle (web.claims): Wartezeit bis zur naechsten gefahrenen Bahn gleicher Richtung."""
import datetime as dt
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="kvv-test-claims-"))
import common as c  # noqa: E402
import web  # noqa: E402


def t(hhmm, state="gefahren", delay=0, dirc="H", line="S4", day=dt.date(2026, 12, 18), avg=None):
    h, m = map(int, hhmm.split(":"))
    soll = int(dt.datetime(day.year, day.month, day.day, h, m, tzinfo=c.TZ).timestamp())
    return dict(day=day.isoformat(), soll=soll, line=line, dirc=dirc, direction="Ziel", train_num=hhmm,
                state=state, final_delay=delay if state == "gefahren" else None, avg=avg or {"level": "keine"})


OUT = "Ausfall (gemeldet)"


def get(*trips):
    return {x["zug"]: x for x in web.claims(list(trips))}


class Claims(unittest.TestCase):
    def test_verspaetung_ab_30(self):
        r = get(t("08:10", delay=30), t("08:31", delay=22))
        self.assertEqual((r["08:10"]["wait"], r["08:10"]["next"]["t"]), (30, "08:40"))
        self.assertEqual(get(t("08:10", delay=29)), {})

    def test_verspaetet_aber_andere_bahn_fuhr_frueher(self):
        # S4 +66, RE45 nach 23 Min: gelistet (Ziel evtl. nicht vom RE45 bedient), aber mit kurzer Wartezeit
        x = get(t("06:06", delay=66), t("06:26", delay=3, line="RE45"))["06:06"]
        self.assertEqual((x["delay"], x["wait"], x["next"]["line"]), (66, 23, "RE45"))

    def test_ausfall_zaehlt_ab_30_min_wartezeit(self):
        for state in (OUT, "verschwunden", "nie gelistet"):
            self.assertEqual(get(t("13:10", state), t("13:31", delay=15))["13:10"]["wait"], 36)
        self.assertEqual(get(t("13:10", OUT), t("13:31", delay=8)), {})

    def test_frueher_geplante_verspaetete_bahn_zaehlt_als_naechste(self):
        self.assertEqual(get(t("07:50", delay=25), t("08:10", OUT), t("08:50")), {})

    def test_gegenrichtung_und_weitere_ausfaelle_zaehlen_nicht(self):
        r = get(t("13:10", OUT), t("13:20", dirc="R"), t("13:31", OUT), t("13:50"))
        self.assertEqual(r["13:10"]["wait"], 40)
        self.assertNotIn("13:31", r)

    def test_unklare_bahn_dazwischen(self):
        for state in ("unklar (Messluecke)", "ohne Echtzeit"):
            self.assertTrue(get(t("13:10", OUT), t("13:31", state), t("13:50"))["13:10"]["unsure"])
        self.assertFalse(get(t("13:10", OUT), t("13:50"), t("14:10", "ohne Echtzeit"))["13:10"]["unsure"])
        self.assertFalse(get(t("13:10", OUT), t("13:20", "ohne Echtzeit", dirc="R"), t("13:50"))["13:10"]["unsure"])

    def test_unklare_fahrt_ist_nie_ein_fall(self):
        self.assertEqual(get(t("13:10", "unklar (Messluecke)"), t("14:10")), {})

    def test_noch_keine_naechste_bahn(self):
        self.assertEqual(get(t("13:10", OUT)), {})

    def test_naechste_bahn_nach_mitternacht(self):
        x = get(t("23:31", OUT), t("00:10", day=dt.date(2026, 12, 19), delay=3))["23:31"]
        self.assertEqual((x["wait"], x["next"]["t"]), (42, "00:13"))

    def test_frist_zwei_monate_mit_monatsende(self):
        for day, frist in ((dt.date(2026, 12, 18), "2027-02-18"), (dt.date(2026, 12, 31), "2027-02-28"),
                           (dt.date(2027, 10, 31), "2027-12-31")):
            self.assertEqual(web.claims([t("08:10", delay=40, day=day)])[0]["frist"], frist)


if __name__ == "__main__":
    unittest.main()
