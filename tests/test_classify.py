"""Unit- und Invariantentests fuer die Klassifikation (ohne Datenbank).

Kerninvariante aus CLAUDE.md: Eine Fahrt, die tatsaechlich gefahren ist, darf durch
keine Messluecke als Ausfall (gemeldet / verschwunden / nie gelistet) gezaehlt werden.
"""
import datetime as dt
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="kvv-test-classify-"))
import common as c  # noqa: E402
import report as rep  # noqa: E402

OUTAGE = {"Ausfall (gemeldet)", "verschwunden", "nie gelistet"}
SOLL = int(dt.datetime(2026, 12, 16, 7, 30, tzinfo=c.TZ).timestamp())
MIN = 60


def observe(soll, delay_min, gap=None, poll=60, listed_from=150, cancel_between=None):
    """Simuliert die Polls des Collectors fuer EINE Fahrt, die tatsaechlich mit delay_min faehrt.

    EFA listet die Fahrt von listed_from Min vor Soll bis zur prognostizierten Abfahrt.
    gap = (von, bis) in Epoch: in diesem Fenster gibt es keine erfolgreichen Polls.
    cancel_between = (von, bis): in diesem Fenster zeigt das System die Fahrt als ausgefallen.
    Gibt (obs, polls) zurueck.
    """
    dep = soll + delay_min * MIN
    obs, polls = [], []
    t = soll - 200 * MIN
    while t < dep + 30 * MIN:
        if gap and gap[0] <= t < gap[1]:
            polls.append((t, 0))
        else:
            polls.append((t, 1))
            if soll - listed_from * MIN <= t <= dep:
                canc = bool(cancel_between and cancel_between[0] <= t < cancel_between[1])
                obs.append(dict(ts=t, soll=soll, real=None if canc else dep,
                                delay_min=None if canc else delay_min,
                                cancelled=1 if canc else 0, has_rt=1))
        t += poll
    return obs, polls


def run(soll, obs, polls):
    t0, t1 = soll - 200 * MIN, soll + 120 * MIN
    gaps = rep.find_gaps(polls, t0, t1)
    return rep.classify(dict(trip_key="x", soll=soll), obs, gaps)


class GapInvariant(unittest.TestCase):
    def test_gefahrene_fahrt_wird_durch_keine_luecke_zum_ausfall(self):
        """Sweep ueber Verspaetung, Lueckenlaenge und Lueckenlage."""
        for delay in (0, 3, 8, 20, 45):
            for length in (3, 10, 25, 60, 200):
                for start in range(-210, 60, 2):
                    gap = (SOLL + start * MIN, SOLL + (start + length) * MIN)
                    obs, polls = observe(SOLL, delay, gap=gap)
                    r = run(SOLL, obs, polls)
                    self.assertNotIn(r["state"], OUTAGE,
                                     f"delay={delay} gap_start={start} len={length}: {r['state']} {r['note']}")

    def test_ohne_luecke_gefahren_mit_richtiger_verspaetung(self):
        for delay in (0, 3, 8, 20, 45):
            obs, polls = observe(SOLL, delay)
            r = run(SOLL, obs, polls)
            self.assertEqual(r["state"], "gefahren", delay)
            self.assertEqual(r["final_delay"], delay)

    def test_verspaetete_fahrt_mit_luecke_vor_prognose_ist_unklar(self):
        # Regression: Luecke liegt nach Soll, aber vor der prognostizierten Abfahrt (+20)
        obs, polls = observe(SOLL, 20, gap=(SOLL + 5 * MIN, SOLL + 25 * MIN))
        self.assertEqual(run(SOLL, obs, polls)["state"], "unklar (Messluecke)")


class Verschwunden(unittest.TestCase):
    def test_verschwindet_bei_lueckenlosen_polls(self):
        obs, polls = observe(SOLL, 2)
        obs = [o for o in obs if o["ts"] < SOLL - 6 * MIN]  # 6 Min vorher weg, Collector laeuft
        r = run(SOLL, obs, polls)
        self.assertEqual(r["state"], "verschwunden")
        self.assertAlmostEqual(r["last_seen_min_before"], 9, delta=1.1)

    def test_nie_gelistet_bei_lueckenlosen_polls(self):
        _, polls = observe(SOLL, 0)
        self.assertEqual(run(SOLL, [], polls)["state"], "nie gelistet")

    def test_nie_gelistet_in_luecke_ist_unklar(self):
        _, polls = observe(SOLL, 0, gap=(SOLL - 20 * MIN, SOLL + 5 * MIN))
        self.assertEqual(run(SOLL, [], polls)["state"], "unklar (Messluecke)")


class AusfallMeldung(unittest.TestCase):
    def test_ausfall_bis_zum_schluss(self):
        obs, polls = observe(SOLL, 0, cancel_between=(SOLL - 4 * MIN, SOLL + 99 * MIN))
        r = run(SOLL, obs, polls)
        self.assertEqual(r["state"], "Ausfall (gemeldet)")
        self.assertEqual(r["cancel_lead_min"], 4.0)
        self.assertEqual(r["esc"][5], 0)
        self.assertEqual(r["esc"][2], "X")

    def test_zurueckgenommene_ausfallmeldung_zaehlt_nicht(self):
        # System meldet zwischen T-40 und T-30 Ausfall, danach faehrt der Zug normal (+3)
        obs, polls = observe(SOLL, 3, cancel_between=(SOLL - 40 * MIN, SOLL - 30 * MIN))
        r = run(SOLL, obs, polls)
        self.assertEqual(r["state"], "gefahren")
        self.assertEqual(r["final_delay"], 3)
        self.assertIn("zwischenzeitlich", r["note"])

    def test_vorlauf_zaehlt_ab_letzter_meldung(self):
        # Erst kurz gemeldet und zurueckgenommen, dann endgueltig 3 Min vorher
        obs, polls = observe(SOLL, 0, cancel_between=(SOLL - 60 * MIN, SOLL - 50 * MIN))
        for o in obs:
            if o["ts"] >= SOLL - 3 * MIN:
                o.update(cancelled=1, real=None, delay_min=None)
        r = run(SOLL, obs, polls)
        self.assertEqual(r["state"], "Ausfall (gemeldet)")
        self.assertEqual(r["cancel_lead_min"], 3.0)


class Hilfsfunktionen(unittest.TestCase):
    def test_find_gaps_raender_und_fehlpolls(self):
        polls = [(100, 1), (200, 0), (300, 0), (400, 1), (500, 1)]
        self.assertEqual(rep.find_gaps(polls, 0, 600), [(100, 400)])
        self.assertEqual(rep.find_gaps(polls, 0, 700), [(100, 400), (500, 700)])
        self.assertEqual(rep.find_gaps([], 0, 1000), [(0, 1000)])
        self.assertEqual(rep.find_gaps([(150, 1)], 0, 300), [])  # genau GAP_SEC ist keine Luecke

    def test_overlaps_halboffen(self):
        self.assertFalse(rep.overlaps([(10, 20)], 20, 30))
        self.assertTrue(rep.overlaps([(10, 20)], 19, 30))

    def test_percentile(self):
        self.assertIsNone(rep.percentile([], 0.9))
        self.assertEqual(rep.percentile([5], 0.9), 5)
        self.assertAlmostEqual(rep.percentile(list(range(11)), 0.9), 9.0)

    def test_window_of(self):
        f = lambda h, m: rep.window_of(int(dt.datetime(2026, 12, 16, h, m, tzinfo=c.TZ).timestamp()))
        self.assertEqual(f(5, 0), "05:00-08:30 Morgen")
        self.assertEqual(f(8, 30), "00:00-05:00 / 08:30-11:30 Rest")
        self.assertEqual(f(23, 59), "18:30-24:00 Abend")

    def test_schultag(self):
        ferien = [(dt.date(2026, 12, 23), dt.date(2027, 1, 8))]
        self.assertTrue(rep.is_school_day(dt.date(2026, 12, 22), ferien))
        self.assertFalse(rep.is_school_day(dt.date(2026, 12, 23), ferien))
        self.assertFalse(rep.is_school_day(dt.date(2026, 12, 19), ferien))  # Samstag

    def test_agg_row_trennt_gemeldet_und_wahrscheinlich(self):
        rows = [dict(state="gefahren", final_delay=d) for d in (0, 3, 4, 7)]
        rows += [dict(state="Ausfall (gemeldet)", final_delay=None),
                 dict(state="verschwunden", final_delay=None),
                 dict(state="unklar (Messluecke)", final_delay=None),
                 dict(state="ohne Echtzeit", final_delay=None)]
        a = rep.agg_row(rows)
        self.assertEqual((a["n"], a["gewertet"], a["unklar"]), (8, 6, 2))
        self.assertEqual((a["ausfall"], a["ausfall_gemeldet"]), (2, 1))
        self.assertEqual((a["spaet"], a["ab6"]), (2, 1))
        self.assertAlmostEqual(a["spaet_pct"], 50.0)
        self.assertAlmostEqual(a["problem_pct"], 100.0 * 4 / 6)
        # andere Schwelle: 3 zaehlt die Fahrt mit +3 dazu, 6 nur die mit +7; Ausfaelle und gewertete Fahrten bleiben gleich
        for ab, n in ((3, 3), (6, 1)):
            b = rep.agg_row(rows, ab)
            self.assertEqual((b["spaet"], b["ausfall"], b["gewertet"]), (n, 2, 6))
            self.assertAlmostEqual(b["problem_pct"], 100.0 * (n + 2) / 6)

    def test_to_epoch_winter_und_sommerzeit(self):
        w = c.to_epoch(dict(year="2026", month="12", day="16", hour="7", minute="30"))
        s = c.to_epoch(dict(year="2026", month="7", day="16", hour="7", minute="30"))
        self.assertEqual(w, int(dt.datetime(2026, 12, 16, 6, 30, tzinfo=dt.timezone.utc).timestamp()))
        self.assertEqual(s, int(dt.datetime(2026, 7, 16, 5, 30, tzinfo=dt.timezone.utc).timestamp()))


if __name__ == "__main__":
    unittest.main()
