import datetime as dt
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="kvv-test-metrics-"))
import synth  # noqa: E402
import common as c  # noqa: E402
import gold  # noqa: E402
import metrics as m  # noqa: E402
import report as rep  # noqa: E402

D1 = dt.datetime.now(c.TZ).date() - dt.timedelta(days=3)
at = lambda h, mi: int(dt.datetime(D1.year, D1.month, D1.day, h, mi, tzinfo=c.TZ).timestamp())


def parse(lines):
    """Line Protocol grob zurueck in (measurement, tags, fields, ts)."""
    out = []
    for ln in lines:
        head, fields, ts = ln.rsplit(" ", 2)
        meas, *tags = re.split(r"(?<!\\),", head)  # maskierte Kommas gehoeren zum Wert
        f = {}
        for kv in fields.split(","):
            k, v = kv.split("=", 1)
            f[k] = int(v[:-1]) if v.endswith("i") else (v == "true" if v in ("true", "false") else float(v))
        out.append((meas, dict(t.split("=", 1) for t in tags), f, int(ts)))
    return out


class Inhalt(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="kvv-metrics-")
        cls.con = c.connect(os.path.join(cls.dir, "bahn.sqlite"))
        trips = [synth.trip(at(7, 10), "1", delay=4), synth.trip(at(7, 40), "2", "R", cancel_from=6),
                 synth.trip(at(8, 10), "3", line="RB45"), synth.trip(at(8, 40), "4", delay=7)]
        synth.soll_snapshot(cls.con, os.path.join(cls.dir, "raw"), D1, trips, at(3, 0))
        synth.run(cls.con, os.path.join(cls.dir, "raw"), trips, at(4, 0), at(10, 0))
        cls.lines = m.content_lines(cls.con, D1, D1 + dt.timedelta(days=1))
        cls.p = parse(cls.lines)

    @classmethod
    def tearDownClass(cls):
        cls.con.close()
        shutil.rmtree(cls.dir, ignore_errors=True)

    def get(self, meas, **tags):
        return [x for x in self.p if x[0] == meas and all(x[1].get(k) == v for k, v in tags.items())]

    def test_gleiche_zahlen_wie_bericht(self):
        trips, _ = gold.load(self.con, D1, D1 + dt.timedelta(days=1))
        a = rep.agg_row(trips)
        (_, _, f, ts), = self.get("kvv_tag", richtung="alle")
        self.assertEqual(ts, rep.day_start(D1))
        self.assertEqual((f["soll"], f["gewertet"], f["ausfall"], f["spaet"], f["ab6"]),
                         (a["n"], a["gewertet"], a["ausfall"], a["spaet"], a["ab6"]))
        self.assertEqual(f["problem"], a["ausfall"] + a["spaet"])
        self.assertAlmostEqual(f["problem_pct"], round(a["problem_pct"], 3))

    def test_richtungen_ergeben_summe(self):
        alle = self.get("kvv_tag", richtung="alle")[0][2]
        h, r = self.get("kvv_tag", richtung="H")[0][2], self.get("kvv_tag", richtung="R")[0][2]
        for k in ("soll", "gewertet", "ausfall", "spaet", "problem"):
            self.assertEqual(alle[k], h[k] + r[k], k)

    def test_stunden(self):
        hours = {x[2]["stunde"]: x[2] for x in self.get("kvv_stunde", richtung="alle")}
        self.assertEqual(sorted(hours), [7, 8])
        self.assertEqual(hours[7]["problem"], 2)  # 4 Min Verspaetung + Ausfall

    def test_ursache_und_betrieb(self):
        self.assertTrue(self.get("kvv_betrieb"))
        self.assertEqual(sum(x[2]["ausfall"] for x in self.get("kvv_ursache")),
                         self.get("kvv_tag", richtung="alle")[0][2]["ausfall"])

    def test_spaete_meldung_zaehlt_ausfall_nicht_doppelt(self):
        # 22.12.2026: Ausfall erst "ohne Meldung" geschrieben, spaeter zugeordnet; der alte Punkt blieb in InfluxDB stehen
        d = tempfile.mkdtemp(prefix="kvv-ursache-")
        self.addCleanup(shutil.rmtree, d, True)
        con, raw = c.connect(os.path.join(d, "bahn.sqlite")), os.path.join(d, "raw")
        self.addCleanup(con.close)
        trips = [synth.trip(at(7, 10), "1"), synth.trip(at(7, 40), "2", "R", cancel_from=6)]
        synth.soll_snapshot(con, raw, D1, trips, at(3, 0))
        synth.run(con, raw, trips, at(4, 0), at(9, 0))
        influx = {}  # wie InfluxDB: gleiche Messung, Tags und Zeit ueberschreiben, alles andere bleibt

        def schreiben(now):
            for meas, tags, f, ts in parse(m.content_lines(con, D1, D1 + dt.timedelta(days=1), now=now)):
                if meas == "kvv_ursache":
                    influx[tags["ursache"], ts] = f["ausfall"]
            return {u: n for (u, _), n in influx.items() if n}

        state = synth.ticker_run(con, raw, [], at(5, 0), at(9, 0))
        self.assertEqual(schreiben(at(9, 0)), {"ohne\\ Meldung": 1})
        note = synth.notice(1, at(6, 0), at(12, 0), "S4: Ausfall wegen Weichenstörung", trains=[("2", "A", "07:40", "B", "08:00")],
                            show_from=at(9, 0))
        synth.ticker_run(con, raw, [note], at(9, 0), at(10, 0), state=state)
        self.assertEqual(schreiben(at(10, 0)), {"Infrastruktur/Bau": 1})

    def test_messbeginn(self):
        old = c.MESSBEGINN
        try:
            c.MESSBEGINN = (D1 + dt.timedelta(days=1)).isoformat()
            self.assertEqual(m.content_lines(self.con, D1, D1 + dt.timedelta(days=1)), [])
        finally:
            c.MESSBEGINN = old


def log(t, u="/kvv/", s=200, ip="203.0.113.0", ua="Mozilla/5.0 (iPhone) Mobile", ref=""):
    return json.dumps({"t": t, "u": u, "s": s, "b": 10, "ip": ip, "ua": ua, "ref": ref})


class Nutzung(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="kvv-usage-")
        self.ucon = m.usage_connect(os.path.join(self.dir, "u.sqlite"))
        self.now = int(dt.datetime(2026, 12, 17, 12, 0, tzinfo=c.TZ).timestamp())

    def tearDown(self):
        self.ucon.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def web(self):
        return {(x[0], tuple(sorted(x[1].items()))): x[2] for x in parse(m.usage_lines(self.ucon))}

    def test_zaehlung(self):
        text = "\n".join([
            log("2026-12-17T08:00:00+00:00"),
            log("2026-12-17T08:00:01+00:00", u="/kvv/data.json"),
            log("2026-12-17T08:05:00+00:00", u="/kvv/index.html"),                   # gleicher Besucher
            log("2026-12-17T09:00:00+00:00", ip="198.51.100.0", ua="Mozilla/5.0 (Windows NT 10.0)",
                ref="www.google.com"),
            log("2026-12-17T09:01:00+00:00", u="/kvv/data.json", ua="Blackbox Exporter/0.29.0"),  # Monitoring
            log("2026-12-17T09:02:00+00:00", u="/kvv/", ref="www.ralf-schmid.de", ip="192.0.2.0", ua="Mozilla/5.0 (iPad)"),
            log("2026-12-17T09:03:00+00:00", u="/kvv/", s=304, ip="192.0.2.0", ua="Mozilla/5.0 (iPad)"),
            "kaputt",
        ])
        self.assertEqual(m.ingest_log(self.ucon, "2026-12-17.log", text, now=self.now), 7)
        w = self.web()[("kvv_web", ())]
        self.assertEqual((w["aufrufe"], w["besucher"], w["datenabrufe"], w["bots"]), (4, 3, 1, 1))
        self.assertEqual((w["mobil"], w["desktop"], w["tablet"]), (2, 1, 1))
        refs = {dict(k[1])["quelle"]: v["aufrufe"] for k, v in self.web().items() if k[0] == "kvv_web_ref"}
        self.assertEqual(refs, {"direkt": 3, "www.google.com": 1})  # eigene Seite zaehlt als direkt

    def test_idempotent_und_inkrementell(self):
        a = log("2026-12-17T08:00:00+00:00")
        b = log("2026-12-17T08:30:00+00:00", ip="198.51.100.0")
        m.ingest_log(self.ucon, "2026-12-17.log", a, now=self.now)
        self.assertEqual(m.ingest_log(self.ucon, "2026-12-17.log", a + "\n" + b, now=self.now), 1)
        self.assertEqual(self.web()[("kvv_web", ())]["aufrufe"], 2)

    def test_keine_ip_und_kein_ua_gespeichert(self):
        m.ingest_log(self.ucon, "2026-12-17.log", log("2026-12-17T08:00:00+00:00", ip="203.0.113.0",
                                                     ua="Mozilla/5.0 Einzigartig/1.2.3"), now=self.now)
        dump = "\n".join(self.ucon.iterdump())
        self.assertNotIn("203.0.113", dump)
        self.assertNotIn("Einzigartig", dump)

    def test_salz_wird_geloescht(self):
        m.ingest_log(self.ucon, "2026-12-17.log", log("2026-12-17T08:00:00+00:00"), now=self.now)
        self.assertEqual(self.ucon.execute("SELECT COUNT(*) FROM salts").fetchone()[0], 1)
        later = self.now + 3 * 86400
        m.ingest_log(self.ucon, "2026-12-20.log", log("2026-12-20T08:00:00+00:00"), now=later)
        self.assertEqual([r[0] for r in self.ucon.execute("SELECT day FROM salts")], ["2026-12-20"])
        # alter Tag bleibt gezaehlt
        self.assertEqual(self.web()[("kvv_web", ())]["besucher"], 1)

    def test_ftp_alte_dateien_loeschen(self):
        files = {"2026-12-15.log": log("2026-12-15T08:00:00+00:00"), "2026-12-16.log": log("2026-12-16T08:00:00+00:00"),
                 "2026-12-17.log": log("2026-12-17T08:00:00+00:00"), "fremd.txt": "x"}
        deleted = []

        class FakeFtp:
            def nlst(self):
                return list(files)

            def retrbinary(self, cmd, cb):
                cb(files[cmd.split(" ", 1)[1]].encode())

            def delete(self, name):
                deleted.append(name)

            def quit(self):
                pass
        self.assertEqual(m.fetch_logs(self.ucon, connect=FakeFtp, now=self.now), 3)
        self.assertEqual(deleted, ["2026-12-15.log"])  # gestern (UTC) bleibt noch liegen


class Sonstiges(unittest.TestCase):
    def test_line_protocol_escaping(self):
        ln = m.line("kvv_ursache", {"ursache": "Störung am Zug, Weiche=kaputt"}, {"ausfall": 2, "x": None}, 100)
        self.assertEqual(ln, "kvv_ursache,ursache=Störung\\ am\\ Zug\\,\\ Weiche\\=kaputt ausfall=2i 100")
        self.assertIsNone(m.line("a", {}, {"x": None}, 1))

    def test_feedback(self):
        p = parse(m.feedback_lines({"2026-12-17": {"sent": 2, "sent_lob": 2, "rejected_token": 3,
                                                   "rejected_zu_viele": 1, "challenges": 9, "honeypot": 4}}))
        (meas, _, f, ts), = p
        self.assertEqual((meas, f["sent"], f["abgelehnt"], f["honeypot"], f["formular_geladen"]),
                         ("kvv_feedback", 2, 4, 4, 9))
        self.assertEqual(ts, rep.day_start(dt.date(2026, 12, 17)))

    def test_write_dry(self):
        buf = io.StringIO()
        old = sys.stdout
        sys.stdout = buf
        try:
            self.assertEqual(m.write(["a x=1i 1", None], dry=True), 1)
        finally:
            sys.stdout = old
        self.assertEqual(buf.getvalue(), "a x=1i 1\n")


if __name__ == "__main__":
    unittest.main()
