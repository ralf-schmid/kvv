"""Pipeline-Tests: Raender des Zeitraums, Gold-Layer (Tag == Woche), Replay aus Rohdaten."""
import datetime as dt
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="kvv-test-pipe-"))
import synth  # noqa: E402
import common as c  # noqa: E402
import gold  # noqa: E402
import replay  # noqa: E402
import report as rep  # noqa: E402

MIN = synth.MIN
D1 = dt.date(2026, 12, 16)
D2 = D1 + dt.timedelta(days=1)
D3 = D1 + dt.timedelta(days=2)
at = lambda d, h, m: int(dt.datetime(d.year, d.month, d.day, h, m, tzinfo=c.TZ).timestamp())
NOW = at(D3, 12, 0)


def scenario():
    return [
        synth.trip(at(D1, 7, 10), "1001"),                                  # puenktlich
        synth.trip(at(D1, 7, 40), "1002", delay=7),                         # +7
        synth.trip(at(D1, 8, 10), "1003", "R", cancel_from=12),             # Ausfall 12 Min vorher
        synth.trip(at(D1, 8, 40), "1004", vanish_min=8),                    # verschwunden
        synth.trip(at(D1, 23, 50), "1005", delay=25),                       # verspaetet ueber Mitternacht
        synth.trip(at(D2, 0, 5), "1006", "R"),                              # Luecke ueber Mitternacht
        synth.trip(at(D2, 6, 30), "1007", delay=3),
        synth.trip(at(D2, 7, 0), "1008", vanish_min=5),                     # verschwunden
    ]


class Pipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="kvv-pipe-")
        cls.raw = os.path.join(cls.dir, "raw")
        cls.db = os.path.join(cls.dir, "bahn.sqlite")
        con = c.connect(cls.db)
        trips = scenario()
        synth.soll_snapshot(con, cls.raw, D1, trips, at(D1, 3, 0) - 86400)
        synth.soll_snapshot(con, cls.raw, D2, trips, at(D1, 3, 0))
        # extra Soll-Fahrt, die nie gelistet wird
        never = [synth.trip(at(D2, 9, 0), "1009")]
        synth.soll_snapshot(con, cls.raw, D2, trips + never, at(D1, 3, 5))
        gaps = [(at(D1, 23, 30), at(D2, 0, 20))]
        synth.run(con, cls.raw, trips, at(D1, 4, 0), at(D2, 12, 0), gaps=gaps)
        con.close()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def con(self):
        return c.connect(self.db)

    def states(self, d0, d1):
        return {r["train_num"]: (r["state"], r["final_delay"], r["cancel_lead_min"])
                for r in rep.build(self.con(), d0, d1, now=NOW)["res"]}

    def test_erwartete_ergebnisse(self):
        s = self.states(D1, D3)
        self.assertEqual(s["1001"], ("gefahren", 0, None))
        self.assertEqual(s["1002"], ("gefahren", 7, None))
        self.assertEqual(s["1003"], ("Ausfall (gemeldet)", None, 12.0))
        self.assertEqual(s["1004"][0], "verschwunden")
        self.assertEqual(s["1007"], ("gefahren", 3, None))
        self.assertEqual(s["1008"][0], "verschwunden")
        self.assertEqual(s["1009"][0], "nie gelistet")

    def test_luecke_ueber_mitternacht_nie_ausfall(self):
        # 1005: Soll 23:50 (+25) liegt in Tag 1, Prognose nach Mitternacht in der Luecke
        # 1006: Soll 00:05 an Tag 2, Luecke beginnt am Vortag
        for d0, d1 in ((D1, D2), (D2, D3), (D1, D3)):
            s = self.states(d0, d1)
            for tn in ("1005", "1006"):
                if tn in s:
                    self.assertEqual(s[tn][0], "unklar (Messluecke)", (tn, d0, d1))

    def test_tagespartitionen_gleich_gesamtzeitraum(self):
        con = self.con()
        now = at(D3, 2, 0)  # Tag 2 ist erst ab 06:00 des Folgetags endgueltig
        con.execute("DELETE FROM trip_days")
        self.assertEqual(gold.ensure(con, D1, D3, now=now), 2)
        trips, days = gold.load(con, D1, D3)
        whole = {r["trip_key"]: (r["state"], r["final_delay"], r["cancel_lead_min"], r["esc"])
                 for r in rep.build(con, D1, D3, now=now)["res"]}
        part = {t["trip_key"]: (t["state"], t["final_delay"], t["cancel_lead_min"], t["esc"]) for t in trips}
        self.assertEqual(part, whole)
        self.assertEqual([d["final"] for d in days], [1, 0])
        self.assertEqual(gold.ensure(con, D1, D3, now=now + 30), 0)   # nichts zu tun
        self.assertEqual(gold.ensure(con, D1, D3, now=now + 120), 1)  # offener Tag wird aufgefrischt
        gold.ensure(con, D1, D3, now=NOW)
        self.assertEqual([d["final"] for d in gold.load(con, D1, D3)[1]], [1, 1])

    def test_gold_rechnet_bei_neuer_version_neu(self):
        con = self.con()
        gold.ensure(con, D1, D3, now=NOW)
        con.execute("UPDATE trip_days SET version=version-1 WHERE day=?", (D1.isoformat(),))
        con.commit()
        self.assertGreaterEqual(gold.ensure(con, D1, D3, now=NOW + 1), 1)

    def test_replay_identisch(self):
        r = replay.verify(self.con(), D1, D3, raw_dir=self.raw, now=NOW)
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["soll_from_db"], [])
        self.assertGreater(r["soll_pages"], 0)

    def test_replay_erkennt_veraenderte_db(self):
        tmp = tempfile.mkdtemp()
        try:
            db = os.path.join(tmp, "x.sqlite")
            shutil.copy(self.db, db)
            con = c.connect(db)
            con.execute("UPDATE obs SET delay_min=0, real=soll WHERE train_num='1002'")  # Verspaetung "geschoent"
            con.commit()
            r = replay.verify(con, D1, D3, raw_dir=self.raw, now=NOW)
            self.assertFalse(r["ok"])
            self.assertEqual([d["trip_key"].split("|")[0] for d in r["diffs"]], ["1002"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_replay_fehlende_rohdaten(self):
        tmp = tempfile.mkdtemp()
        try:
            shutil.copytree(self.raw, os.path.join(tmp, "raw"))
            os.remove(os.path.join(tmp, "raw", f"{D2.isoformat()}.jsonl.gz"))
            r = replay.verify(self.con(), D1, D3, raw_dir=os.path.join(tmp, "raw"), now=NOW)
            self.assertFalse(r["ok"])
            self.assertEqual(r["missing_raw"], [D2.isoformat()])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


    def test_neuaufbau_aus_allen_rohdaten(self):
        tmp = tempfile.mkdtemp()
        try:
            out = os.path.join(tmp, "neu.sqlite")
            st = replay.rebuild_all(self.raw, out)
            self.assertEqual(st["bad_lines"], 0)
            self.assertGreater(st["soll"], 0)
            a = {r["trip_key"]: (r["state"], r["final_delay"], r["cancel_lead_min"], r["esc"])
                 for r in rep.build(self.con(), D1, D3, now=NOW)["res"]}
            b = {r["trip_key"]: (r["state"], r["final_delay"], r["cancel_lead_min"], r["esc"])
                 for r in rep.build(c.connect(out), D1, D3, now=NOW)["res"]}
            self.assertEqual(a, b)
            self.assertFalse(os.path.exists(out + "-wal") and os.path.getsize(out + "-wal"))  # alles im Hauptfile
            with self.assertRaises(SystemExit):
                replay.rebuild_all(self.raw, out)  # ueberschreibt nichts ohne force
            replay.rebuild_all(self.raw, out, force=True)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_install_nur_bei_gestopptem_collector(self):
        tmp = tempfile.mkdtemp()
        try:
            live, new, hb = (os.path.join(tmp, n) for n in ("bahn.sqlite", "neu.sqlite", "heartbeat"))
            for p, txt in ((live, "alt"), (live + "-wal", "altwal"), (new, "neu")):
                with open(p, "w") as f:
                    f.write(txt)
            with open(hb, "w") as f:
                f.write(str(NOW - 30))
            with self.assertRaises(SystemExit):
                replay.install(new, live, hb, now=NOW)            # Collector lief vor 30 s
            self.assertEqual(open(live).read(), "alt")
            bak = replay.install(new, live, hb, now=NOW + 300)     # gestoppt
            self.assertEqual(open(live).read(), "neu")
            self.assertEqual(open(bak).read(), "alt")
            self.assertEqual(open(bak + "-wal").read(), "altwal")  # WAL wandert mit, nicht in die neue DB
            self.assertFalse(os.path.exists(live + "-wal"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Wilson(unittest.TestCase):
    def test_referenzwerte(self):
        # Referenz: Wilson 1927 / Agresti-Coull 1998; 10 von 100 -> [5,52 %; 17,44 %]
        lo, hi = rep.wilson(10, 100)
        self.assertAlmostEqual(lo, 5.52, places=2)
        self.assertAlmostEqual(hi, 17.44, places=2)
        lo, hi = rep.wilson(0, 20)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 16.11, places=2)
        self.assertAlmostEqual(rep.wilson(20, 20)[0], 83.89, places=2)
        self.assertIsNone(rep.wilson(0, 0))

    def test_intervall_ueber_ganze_tage(self):
        ci = rep.wilson_tage
        self.assertIsNone(ci([(1, 10)] * 4))                    # unter 5 Tagen laesst sich die Streuung nicht schaetzen
        self.assertIsNone(ci([(0, 0)] * 9))
        # t-Quantile (Tabelle): 4 Freiheitsgrade 2,776; 9: 2,262; 30: 2,042
        for df, t in ((4, 2.776), (9, 2.262), (30, 2.042)):
            self.assertAlmostEqual(rep.t95(df), t, delta=0.01)
        # von Hand: 6 Tage je 10 Fahrten, 0/10/0/10/0/10 Probleme -> p=0,5, Var=6/5*150/3600=0,05, Deff=12, n_eff=5
        a, b = ci([(0, 10), (10, 10)] * 3), rep.wilson(2.5, 5, rep.t95(5))
        self.assertAlmostEqual(a[0], b[0])
        self.assertAlmostEqual(a[1], b[1])
        for days in ([(5, 10)] * 7, [(0, 10)] * 7, [(10, 10)] * 7, [(1, 10), (9, 12), (3, 8), (0, 5), (7, 7)]):
            k, n = sum(d[0] for d in days), sum(d[1] for d in days)
            (lo, hi), (wlo, whi) = ci(days), rep.wilson(k, n)   # nie schmaler als Wilson, nie ausserhalb 0-100
            self.assertTrue(0 <= lo <= wlo and whi <= hi <= 100, days)


if __name__ == "__main__":
    unittest.main()
