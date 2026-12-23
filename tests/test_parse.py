import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATA_DIR", "/tmp/kvv-test-parse")
import common as c  # noqa: E402

FIX = os.path.join(os.path.dirname(__file__), "fixture_live_2026-12-15.json")


class ParseLive(unittest.TestCase):
    def setUp(self):
        self.j = json.load(open(FIX, encoding="utf-8"))
        self.obs, self.notices, self.statuses = c.parse_departures(self.j, 1)

    def test_nur_schiene(self):
        self.assertEqual([o["line"] for o in self.obs], ["RB45", "S4", "S4"])  # Bus 159 raus

    def test_verspaetung_aus_zeitstempeln(self):
        rb = self.obs[0]
        self.assertEqual(rb["delay_min"], 2)
        self.assertEqual(rb["dirc"], "H")
        self.assertEqual(c.richtung_label(rb["dirc"]), "Richtung Karlsruhe")
        self.assertEqual(rb["has_rt"], 1)

    def test_ohne_echtzeit(self):
        s4_night = self.obs[2]
        self.assertEqual(s4_night["has_rt"], 0)
        self.assertIsNone(s4_night["real"])

    def test_trip_key_nutzt_zugnummer(self):
        self.assertTrue(self.obs[1]["trip_key"].startswith("85465|"))

    def test_hinweis_wird_erkannt(self):
        self.assertEqual(self.notices[0][0], "100004590_KVV_ICSKVV")

    def test_ausfall_erkennung(self):
        # Kombinationen (Fahrt, Halt) aus den Rohdaten vom 16. bis 22.12.2026; -9999 ohne Kennzeichen kam nie vor
        for trip, halt, want in (("TRIP_CANCELLED|MONITORED", "TRIP_CANCELLED", 1), ("TRIP_CANCELLED", "TRIP_CANCELLED", 1),
                                 ("MONITORED", "DEPARTURE_CANCELLED", 1), ("", "DEPARTURE_CANCELLED", 1),
                                 ("EXTRA_STOPS|DEVIATION|MONITORED", "DEPARTURE_CANCELLED", 1),
                                 ("EXTRA_STOPS|DEVIATION", None, 0), ("MONITORED", None, 0)):
            it = json.loads(json.dumps(self.j["departureList"][1]))
            it.pop("realDateTime", None)
            it.update(realtimeTripStatus=trip, realtimeStatus=halt)
            it["servingLine"]["delay"] = "-9999"
            o = c.parse_departures({"departureList": [it]}, 1)[0][0]
            self.assertEqual((o["cancelled"], o["delay_min"], o["has_rt"]), (want, None, 0), (trip, halt))
        self.assertEqual(self.obs[1]["cancelled"], 0)

    def test_einzelnes_dict_statt_liste(self):
        o = c.parse_departures({"departureList": self.j["departureList"][1]}, 1)[0]
        self.assertEqual(len(o), 1)


class Linie(unittest.TestCase):
    def test_re45_ist_rb45(self):
        self.assertEqual([c.linie(x) for x in ("RE 45", "RE45", "RB45", "S4", "RE 4", None)], ["RB45", "RB45", "RB45", "S4", "RE4", ""])


if __name__ == "__main__":
    unittest.main()
