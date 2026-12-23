import json
import os
import re
import sys
import unittest

GRAFANA = os.path.join(os.path.dirname(__file__), "..", "grafana")
sys.path.insert(0, GRAFANA)
import build_dashboard  # noqa: E402
import report as rep  # noqa: E402


class Grafana(unittest.TestCase):
    def setUp(self):
        self.d = build_dashboard.build()

    def test_stundenachse_nur_zahlen(self):
        # 24 Balken: mit " Uhr" laufen die Beschriftungen ineinander
        q = [t["query"] for p in self.d["panels"] for t in p.get("targets", []) if "string(v: r.stunde)" in t["query"]]
        self.assertEqual(len(q), 2)
        self.assertNotIn("Uhr", "".join(q))

    def test_achsenbeschriftung_bleibt_text(self):
        # sonst liest Grafana die Stunde "7" als Messwert und zeigt "7%"
        charts = [p for p in self.d["panels"] if p["type"] == "barchart"]
        self.assertTrue(charts)
        for p in charts:
            units = [q["value"] for o in p["fieldConfig"]["overrides"] if o["matcher"]["options"] == p["options"]["xField"]
                     for q in o["properties"] if q["id"] == "unit"]
            self.assertEqual(units, ["string"], p["title"])

    def test_stapel_hat_feste_reihenfolge(self):
        # Flux liefert die Spalten von Abfrage zu Abfrage anders sortiert, der Stapel wechselte die Farben
        p = next(p for p in self.d["panels"] if p["title"] == "Probleme je Tag")
        t = p["transformations"][0]
        self.assertEqual(t["id"], "organize")
        self.assertEqual(sorted(t["options"]["indexByName"], key=t["options"]["indexByName"].get),
                         ["Verspätung 4–5 Min", "ab 6 Min", "Ausfall"])

    def test_schwelle_wie_im_bericht(self):
        text = json.dumps(self.d, ensure_ascii=False)
        self.assertEqual(set(re.findall(r"≥(\d+) Min", text)), {str(rep.SCHWELLE)})

    def test_stundenachse_zeigt_alle_stunden(self):
        # Stunden ohne gewertete Fahrten sind eine Luecke auf der Achse, kein weggelassener Platz und keine 0 %
        q = next(p for p in self.d["panels"] if p["title"] == "Wann es hakt: je Abfahrtsstunde")["targets"][0]["query"]
        for h in range(24):
            self.assertIn(f"{{stunde: {h}, gewertet: 0, problem: 0}}", q)
        self.assertIn('else debug.null(type: "float")', q)
        self.assertNotIn("r.g > 0)\n", q)

    def test_tagesbalken_stehen_im_eigenen_tag(self):
        # metrics.py stempelt auf den Tagesbeginn: der Balken muss rechts davon liegen (1), nicht im Vortag (-1)
        bars = {p["title"]: p["fieldConfig"]["defaults"]["custom"]["barAlignment"] for p in self.d["panels"]
                if p["type"] == "timeseries" and p["fieldConfig"]["defaults"]["custom"]["drawStyle"] == "bars"}
        self.assertEqual(bars, {"Probleme je Tag": 1, "Aufrufe und Besucher je Tag": 1, "Rückmeldungen je Tag nach Art": 1})

    def test_zeitraum_reicht_bis_tagesende(self):
        # sonst schneidet der rechte Rand den heutigen Balken ab
        self.assertEqual(self.d["time"]["to"], "now/d")

    def test_ursachen_ohne_ausfall_ausgeblendet(self):
        # metrics.py schreibt jede Ursache, auch mit 0; das Panel zeigt nur vorhandene
        q = next(p for p in self.d["panels"] if p["title"] == "Ausfälle nach Ursache laut AVG")["targets"][0]["query"]
        self.assertRegex(q, r"(?s)sum\(\).*r\._value > 0")

    def test_json_stammt_aus_dem_generator(self):
        with open(os.path.join(GRAFANA, "kvv-dashboard.json"), encoding="utf-8") as f:
            self.assertEqual(json.load(f), self.d)


if __name__ == "__main__":
    unittest.main()
