"""Verkehrsmeldungen der AVG: Parser gegen echte Seiten, Abrufpolitik, Zuordnung, Replay.

Grundsatz wie bei classify: Eine Meldung aendert nie die Einstufung einer Fahrt. Sie liefert
nur Ursache laut AVG und Vorlauf; ohne Abruf der Seite heisst es "Meldungslage unbekannt".
"""
import datetime as dt
import gzip
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="kvv-test-ticker-"))
import synth  # noqa: E402
import common as c  # noqa: E402
import gold  # noqa: E402
import replay  # noqa: E402
import report as rep  # noqa: E402
import ticker  # noqa: E402

FX = os.path.join(os.path.dirname(__file__), "fixtures")
D1 = dt.date(2026, 12, 16)
D2 = D1 + dt.timedelta(days=1)
D3 = D1 + dt.timedelta(days=2)
at = lambda d, h, m: int(dt.datetime(d.year, d.month, d.day, h, m, tzinfo=c.TZ).timestamp())
D4 = D1 + dt.timedelta(days=3)
NOW = at(D3, 12, 0)


def page(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return f.read()


class RealPages(unittest.TestCase):
    """Echte Seiten vom 16.12.2026. Scheitert ein Test hier nach einem Umbau der Seite: Parser anpassen."""

    def test_list(self):
        items = ticker.parse_list(page("avg_list_2026-12-16.html"))
        self.assertEqual(len(items), 10)
        first = items[0]
        self.assertEqual(first["id"], "282980")
        self.assertEqual(first["subject"], "Linien S7 und S8: Stellwerkstörung")
        self.assertEqual(dt.datetime.fromtimestamp(first["valid_from"], c.TZ).strftime("%d.%m.%Y %H:%M"), "16.12.2026 06:28")
        self.assertIn("Durmersheim", first["text"])
        self.assertTrue(all(i["valid_from"] and i["valid_to"] and i["subject"] for i in items))

    def test_detail_trains_and_cause(self):
        d = ticker.parse_detail(page("avg_detail_282972.html"))
        self.assertEqual([t["train_num"] for t in d["trains"]], ["84792", "84791", "84810", "84805", "84820"])
        self.assertEqual(d["trains"][0], dict(train_num="84792", from_stop="Tullastraße", from_time="04:10",
                                              to_stop="Wörth Badepark", to_time="04:42"))
        self.assertEqual(d["unparsed"], 0)
        self.assertEqual(ticker.cause_of(d["subject"] + "\n" + d["text"]), "Personal (AVG)")
        self.assertEqual(dt.datetime.fromtimestamp(d["valid_from"], c.TZ).strftime("%d.%m.%Y %H:%M"), "16.12.2026 01:48")

    def test_detail_dash_without_space(self):
        d = ticker.parse_detail(page("avg_detail_282964.html"))  # "85433 Albtalbahnhof (11:15 Uhr) -Tullastraße (11:29 Uhr)"
        self.assertEqual([(t["train_num"], t["to_stop"], t["to_time"]) for t in d["trains"]],
                         [("85516", "Albtalbahnhof", "10:22"), ("85433", "Tullastraße", "11:29")])

    def test_construction_notice(self):
        d = ticker.parse_detail(page("avg_detail_282640.html"))
        self.assertEqual(d["trains"], [])
        # "Willy-Brandt-Pl." darf nicht als Brand (extern) zaehlen; die Zeile "Grund:" hat Vorrang
        self.assertEqual(ticker.cause_of(d["subject"] + "\n" + d["text"]), "Infrastruktur/Bau")
        self.assertEqual(ticker.lines_of(d["subject"] + "\n" + d["text"]), ["S4"])
        self.assertGreater(d["valid_to"] - d["valid_from"], 30 * 86400)

    def test_unknown_structure_is_error_not_empty(self):
        with self.assertRaises(ValueError):
            ticker.parse_list("<html><body>Wartungsarbeiten</body></html>")
        con = c.connect(":memory:")
        self.assertIsNone(ticker.ingest_list(con, 100, 200, b"<html>neu gestaltet</html>"))
        self.assertIsNone(ticker.ingest_list(con, 200, 503, b""))
        self.assertEqual(con.execute("SELECT COUNT(*), SUM(ok) FROM ticker_polls").fetchone(), (2, 0))

    def test_empty_list_is_ok(self):
        con = c.connect(":memory:")
        self.assertEqual(ticker.ingest_list(con, 100, 200, synth.ticker_list_html([])), [])
        self.assertEqual(con.execute("SELECT ok, n FROM ticker_polls").fetchone(), (1, 0))


class Helpers(unittest.TestCase):
    def test_causes(self):
        cases = {
            "wegen Engpässen beim Fahrpersonal der AVG": "Personal (AVG)",
            "Fahrzeugstörung": "Fahrzeug (AVG)",
            "Warnstreik der GDL": "Streik",
            "Notarzteinsatz an der Strecke": "extern (Einsatz, Wetter, Unfall)",
            "Baum im Gleis": "extern (Einsatz, Wetter, Unfall)",
            "Böschungsbrand bei Grötzingen": "extern (Einsatz, Wetter, Unfall)",
            "Baumaßnahme in Bretten": "Infrastruktur/Bau",
            "Stellwerkstörung im Bereich Durmersheim": "Infrastruktur/Bau",
            "Gleis 2 in Bretten": UNKNOWN,
            "Heilbronn Hbf./Willy-Brandt-Pl.": UNKNOWN,
            "": UNKNOWN,
        }
        for text, want in cases.items():
            self.assertEqual(ticker.cause_of(text), want, text)

    def test_lines(self):
        self.assertEqual(ticker.lines_of("S41/S42 – Einschränkungen"), ["S41", "S42"])
        self.assertEqual(ticker.lines_of("Linien S7 und S8"), ["S7", "S8"])
        self.assertEqual(ticker.lines_of("Linie S41"), ["S41"])  # nicht S4
        self.assertEqual(ticker.lines_of("RE 45 und RB45, Gleis 4"), ["RB45", "RE45"])


UNKNOWN = ticker.UNKNOWN_CAUSE


class Polling(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="kvv-tick-")
        self.con = c.connect(":memory:")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def details(self):
        return self.con.execute("SELECT COUNT(*) FROM ticker_polls WHERE kind='detail'").fetchone()[0]

    def test_detail_policy(self):
        short = synth.notice(1, at(D1, 1, 45), at(D1, 23, 59), "Fahrtausfälle S4", "Fahrpersonal", [("85516", "A", "10:07", "B", "10:22")])
        long = synth.notice(2, at(D1, 0, 0), at(D1, 0, 0) + 20 * 86400, "S4 Bauarbeiten", "Grund: Bauarbeiten")
        clock = [at(D1, 2, 0)]
        fetch = synth.ticker_fetch([short, long], clock)
        st, rdir = {}, os.path.join(self.dir, "ticker")
        poll = lambda: ticker.poll(self.con, st, now=clock[0], fetch=fetch, rdir=rdir, pause=0)
        self.assertEqual(poll(), 2)                    # neu: beide Details
        clock[0] += 900
        self.assertEqual(poll(), 0)                    # unveraendert: keine
        clock[0] = at(D1, 3, 1)
        self.assertEqual(poll(), 1)                    # kurze Meldung stuendlich, lange nicht
        short["text"] = "Fahrpersonal, aktualisiert"   # Listentext geaendert -> neue Fassung -> Detail sofort
        clock[0] += 900
        self.assertEqual(poll(), 1)
        clock[0] = at(D2, 1, 30)
        self.assertEqual(poll(), 0)                    # kurze ist abgelaufen und weg, lange erst 23,5 h alt
        clock[0] = at(D2, 2, 30)
        self.assertEqual(poll(), 1)                    # lange nach 24 h
        recs = [json.loads(ln) for fn in sorted(os.listdir(rdir)) for ln in gzip.open(os.path.join(rdir, fn), "rt")]
        self.assertEqual({r["kind"] for r in recs}, {"ticker_list", "ticker_detail"})
        self.assertTrue(all(r["kind"] == "ticker_list" or r["notice_id"] for r in recs))
        versions = self.con.execute("SELECT COUNT(DISTINCT version) FROM avg_notices WHERE notice_id='1' AND source='list'").fetchone()[0]
        self.assertEqual(versions, 2)

    def test_network_error_is_logged_poll(self):
        def boom(url):
            raise OSError("Netz weg")
        self.assertEqual(ticker.poll(self.con, {}, now=100, fetch=boom, rdir=self.dir, pause=0), 0)
        self.assertEqual(self.con.execute("SELECT ok, err FROM ticker_polls").fetchone(), (0, "Netz weg"))


def scenario():
    return [
        synth.trip(at(D1, 9, 40), "85516", cancel_from=40),        # Ausfall, Meldung mit Zugnummer
        synth.trip(at(D1, 11, 0), "85520", cancel_from=20, hints=("Defektes Stellwerk",)),        # Ausfall, nur Linienmeldung (Stellwerk)
        synth.trip(at(D1, 15, 0), "85530", vanish_min=8, hints=("WLAN", "Stau")),          # verschwunden, keine Meldung
        synth.trip(at(D1, 16, 0), "85433"),                        # gefahren, steht aber in der Meldung
        synth.trip(at(D3, 7, 0), "85540", cancel_from=30),         # Ausfall D3, Meldung seit D1 (Vorlauf ueber zwei Tagesgrenzen)
        synth.trip(at(D2, 13, 0), "85550", cancel_from=10),        # Ausfall, Meldung erst nach Abfahrt
        synth.trip(at(D2, 20, 0), "85560", cancel_from=15),        # Ausfall, Ticker lief nicht -> unbekannt
        synth.trip(at(D1, 11, 28), "15837", cancel_from=30, line="RB45", hints=("Klimaanlage", "Kurzfristiger Personalausfall")),
        synth.trip(at(D1, 12, 28), "15843", cancel_from=30, line="RE 45", hints=("Klimaanlage", "nähere Informationen in Kürze")),
        synth.trip(at(D1, 14, 28), "15841", vanish_min=8, line="RB45", hints=("Stau",)),  # DB, verschwunden: Hinweis ist kein Ausfallgrund
        synth.trip(at(D1, 13, 28), "15839", line="RB45"),          # DB, gefahren
    ]


def notices():
    return [
        synth.notice(100, at(D1, 1, 45), at(D1, 23, 59), "Betriebsbedingte Fahrtausfälle auf der Linie S4",
                     "Auf der Linie S4 kommt es wegen Engpässen beim Fahrpersonal der AVG zu Fahrtausfällen.",
                     [("85516", "Tullastraße", "10:07", "Albtalbahnhof", "10:22"),
                      ("85433", "Albtalbahnhof", "11:15", "Tullastraße", "11:29")]),
        synth.notice(101, at(D1, 10, 30), at(D1, 13, 0), "Linien S4, RB45, RE45: Stellwerkstörung", "Stellwerkstörung im Bereich Grötzingen."),
        synth.notice(102, at(D1, 0, 0), at(D1, 0, 0) + 30 * 86400, "S4 – Einschränkungen in einer Nacht",
                     "Grund: DB InfraGO: Bauarbeiten"),                       # lang, Linie S4: darf nicht pauschal zugeordnet werden
        synth.notice(103, at(D1, 18, 0), at(D3, 9, 0), "Fahrtausfälle S4", "Fahrzeugstörung",
                     [("85540", "Bretten", "06:40", "Karlsruhe", "07:30")]),
        synth.notice(104, at(D2, 13, 10), at(D2, 15, 0), "Fahrtausfälle S4", "Notarzteinsatz",
                     [("85550", "Bretten", "12:40", "Karlsruhe", "13:30")]),
    ]


class Matching(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="kvv-tick-match-")
        cls.raw = os.path.join(cls.dir, "raw")
        cls.db = os.path.join(cls.dir, "bahn.sqlite")
        con = c.connect(cls.db)
        trips = scenario()
        synth.soll_snapshot(con, cls.raw, D1, trips, at(D1, 3, 0) - 86400)
        synth.soll_snapshot(con, cls.raw, D2, trips, at(D1, 3, 0))
        synth.soll_snapshot(con, cls.raw, D3, trips, at(D2, 3, 0))
        synth.run(con, cls.raw, trips, at(D1, 4, 0), at(D3, 11, 0), step=120)
        synth.ticker_run(con, cls.raw, notices(), at(D1, 2, 0), at(D2, 18, 0))  # ab D2 18:00 kein Ticker mehr
        con.close()
        cls.data = rep.build(c.connect(cls.db), D1, D4, now=NOW)
        cls.by = {r["train_num"]: r for r in cls.data["res"]}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_train_level(self):
        a = self.by["85516"]["avg"]
        self.assertEqual((a["level"], a["id"], a["cause"]), ("Zug", "100", "Personal (AVG)"))
        self.assertEqual(a["lead_min"], (at(D1, 9, 40) - at(D1, 2, 0)) // 60)
        self.assertTrue(a["lead_ge"])  # Meldung stand schon im ersten Abruf ueberhaupt

    def test_line_level_only_short_notices(self):
        a = self.by["85520"]["avg"]
        self.assertEqual((a["level"], a["id"], a["cause"]), ("Linie", "101", "Infrastruktur/Bau"))
        self.assertFalse(a["lead_ge"])
        # weder die wochenlange Baustellenmeldung 102 noch Meldung 100 (S4, mit Zugliste ohne 85530) ordnen pauschal zu
        self.assertEqual(self.by["85530"]["avg"]["level"], "keine")

    def test_lead_across_days_and_after_departure(self):
        a = self.by["85540"]["avg"]
        self.assertEqual((a["level"], a["id"], a["cause"]), ("Zug", "103", "Fahrzeug (AVG)"))
        self.assertEqual(a["lead_min"], (at(D3, 7, 0) - at(D1, 18, 0)) // 60)
        b = self.by["85550"]["avg"]
        self.assertEqual(b["level"], "Zug")
        self.assertLess(b["lead_min"], 0)
        self.assertIn("nach Abfahrt", rep.avg_label(b))

    def test_unknown_without_ticker(self):
        self.assertEqual(self.by["85560"]["avg"], dict(level="keine Daten"))
        self.assertEqual(rep.avg_label(self.by["85560"]["avg"]), "Meldungslage unbekannt")

    def test_notice_never_changes_state(self):
        self.assertEqual(self.by["85433"]["state"], "gefahren")
        self.assertEqual(self.by["85433"]["avg"]["level"], "Zug")
        tmp = os.path.join(self.dir, "ohne.sqlite")
        shutil.copy(self.db, tmp)
        con = sqlite3.connect(tmp)
        con.executescript("DELETE FROM ticker_polls; DELETE FROM avg_notices; DELETE FROM avg_notice_trains;")
        con.commit()
        con.close()
        plain = rep.build(c.connect(tmp), D1, D4, now=NOW)
        key = lambda d: [(r["trip_key"], r["state"], r["final_delay"], r["cancel_lead_min"]) for r in d["res"]]
        self.assertEqual(key(plain), key(self.data))
        self.assertTrue(all(r["avg"]["level"] in ("keine Daten", "DB") for r in plain["res"]))

    def test_db_trains_are_separate(self):
        # trotz passender Linienmeldung (101) kein AVG-Bezug; Ausstattung und Platzhalter sind kein Grund
        self.assertEqual(self.by["15837"]["avg"], dict(level="DB", grund="Kurzfristiger Personalausfall"))
        self.assertEqual(self.by["15843"]["avg"], dict(level="DB", grund=None))
        self.assertEqual(rep.avg_label(self.by["15837"]["avg"]), "DB: Kurzfristiger Personalausfall")
        a = rep.avg_row(self.data["res"])
        self.assertEqual((a["db"], a["db_gruende"]), (3, {"Kurzfristiger Personalausfall": 1, "kein Grund genannt": 2}))

    def test_kvv_reason_next_to_avg_notice(self):
        a = self.by["85520"]["avg"]     # gemeldeter Ausfall: Meldung der AVG bleibt, KVV-Grund kommt dazu
        self.assertEqual((a["level"], a["cause"], a["grund"]), ("Linie", "Infrastruktur/Bau", "Defektes Stellwerk"))
        self.assertTrue(rep.avg_label(a).endswith(" · KVV: Defektes Stellwerk"))
        self.assertEqual(self.by["85530"]["avg"], dict(level="keine", grund="Stau"))  # verschwunden: letzter Hinweis
        self.assertEqual(rep.avg_label(self.by["85530"]["avg"]), "keine Meldung · KVV: Stau")
        self.assertEqual(rep.avg_label(dict(level="keine Daten", grund="Stau")), "Meldungslage unbekannt · KVV: Stau")
        self.assertNotIn("grund", self.by["85516"]["avg"])
        self.assertIsNone(self.by["15841"]["avg"]["grund"])

    def test_avg_row(self):
        a = rep.avg_row(self.data["res"])
        self.assertEqual(a["ausfall"], 6)
        self.assertEqual((a["mit_meldung"], a["zug"], a["linie"], a["ohne"], a["unbekannt"]), (4, 3, 1, 1, 1))
        self.assertEqual(a["nachher"], 1)
        self.assertEqual(a["gefahren_trotz"], 1)
        self.assertEqual(a["ursachen"], {"Personal (AVG)": 1, "Infrastruktur/Bau": 1, "Fahrzeug (AVG)": 1,
                                         "extern (Einsatz, Wetter, Unfall)": 1})

    def test_gold_roundtrip(self):
        con = c.connect(self.db)
        gold.ensure(con, D1, D4, now=NOW)
        trips, _ = gold.load(con, D1, D4)
        self.assertEqual({t["train_num"]: t["avg"] for t in trips}, {r["train_num"]: r["avg"] for r in self.data["res"]})

    def test_report_and_csv(self):
        out = tempfile.mkdtemp(dir=self.dir)
        h, cs, _ = rep.write_outputs(self.data, D1, D3, out)
        with open(h, encoding="utf-8") as f:
            doc = f.read()
        self.assertIn("8. Verkehrsmeldungen der AVG", doc)
        self.assertIn("Personal (AVG) · Zugnummer", doc)
        self.assertIn("Betriebsbedingte Fahrtausfälle auf der Linie S4", doc)
        with open(cs, encoding="utf-8-sig") as f:
            head = f.readline().strip().split(";")
        self.assertEqual(head[-5:], ["AVG_Meldung_ID", "AVG_Bezug", "AVG_Ursache", "AVG_Vorlauf_Min", "KVV_Grund"])

    def test_replay_identical_including_lead_from_earlier_day(self):
        # Zeitraum D3: Meldung 103 wurde schon an D1 erfasst, vor dem Rand-Tag D2. Replay muss alle
        # Ticker-Dateien laden, sonst stimmt der Vorlauf nicht.
        res = replay.verify(c.connect(self.db), D3, D4, raw_dir=self.raw, now=NOW)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["trips"], 1)
        self.assertGreater(res["ticker"], 0)

    def test_rebuild_all_matches(self):
        out = os.path.join(self.dir, "rebuilt.sqlite")
        replay.rebuild_all(self.raw, out, force=True)
        a = rep.build(c.connect(self.db), D1, D4, now=NOW)["res"]
        b = rep.build(c.connect(out), D1, D4, now=NOW)["res"]
        self.assertEqual([r["avg"] for r in a], [r["avg"] for r in b])


class Migration(unittest.TestCase):
    def test_old_trips_table_gets_avg_column(self):
        d = tempfile.mkdtemp(prefix="kvv-mig-")
        p = os.path.join(d, "alt.sqlite")
        con = sqlite3.connect(p)
        con.execute("CREATE TABLE trips (day TEXT NOT NULL, trip_key TEXT NOT NULL, soll INTEGER NOT NULL, line TEXT, dirc TEXT, "
                    "direction TEXT, train_num TEXT, state TEXT NOT NULL, final_delay INTEGER, cancel_lead_min REAL, esc TEXT, "
                    "note TEXT, PRIMARY KEY (day, trip_key))")
        con.execute("INSERT INTO trips VALUES ('2026-12-15','k',1,'S4','H','X','1','gefahren',0,NULL,'{}','')")
        con.commit()
        con.close()
        con = c.connect(p)
        self.assertIn("avg", {r[1] for r in con.execute("PRAGMA table_info(trips)")})
        trips, _ = gold.load(con, dt.date(2026, 12, 15), dt.date(2026, 12, 16))
        self.assertEqual(trips[0]["avg"], dict(level="keine Daten"))
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
