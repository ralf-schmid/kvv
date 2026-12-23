import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="kvv-test-web-"))
import synth  # noqa: E402
import common as c  # noqa: E402
import web  # noqa: E402

D1 = dt.datetime.now(c.TZ).date() - dt.timedelta(days=3)  # Server rechnet mit echter Uhrzeit
at = lambda h, m: int(dt.datetime(D1.year, D1.month, D1.day, h, m, tzinfo=c.TZ).timestamp())


class Web(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="kvv-web-")
        web.DB = os.path.join(cls.dir, "bahn.sqlite")
        con = c.connect(web.DB)
        trips = [synth.trip(at(7, 10), "1", delay=4), synth.trip(at(7, 40), "2", "R", cancel_from=6),
                 synth.trip(at(8, 10), "3", line="RB45"), synth.trip(at(8, 40), "4", line="RE 45")]
        synth.soll_snapshot(con, os.path.join(cls.dir, "raw"), D1, trips, at(3, 0))
        synth.run(con, os.path.join(cls.dir, "raw"), trips, at(4, 0), at(10, 0))
        con.close()
        cls.srv = web.ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        web.DB = None
        shutil.rmtree(cls.dir, ignore_errors=True)

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return r.status, r.headers.get("Content-Type"), r.read()

    def test_seite(self):
        st, ct, body = self.get("/")
        self.assertEqual(st, 200)
        self.assertIn("text/html", ct)
        self.assertIn(b"api/data", body)

    def test_api_daten(self):
        st, ct, body = self.get(f"/api/data?from={D1}&to={D1 + dt.timedelta(days=1)}")
        d = json.loads(body)
        self.assertEqual(st, 200)
        got = {t["zug"]: t for t in d["trips"]}
        self.assertEqual(got["1"]["state"], "gefahren")
        self.assertEqual(got["1"]["delay"], 4)
        self.assertEqual(got["2"]["state"], "Ausfall (gemeldet)")
        self.assertEqual(got["2"]["lead"], 6.0)
        self.assertEqual((got["3"]["line"], got["4"]["line"]), ("RB45", "RB45"))  # KVV nennt dieselbe Linie teils noch RE 45
        self.assertEqual(got["1"]["t"], "07:10")
        self.assertEqual(len(got["1"]["esc"]), len(d["meta"]["offsets"]))
        self.assertEqual([x["day"] for x in d["days"]], [D1.isoformat()])
        self.assertTrue(d["days"][0]["has_soll"])

    def test_zeitraum_beginnt_mit_messbeginn(self):
        d = json.loads(self.get(f"/api/data?from={D1 - dt.timedelta(days=20)}&to={D1 + dt.timedelta(days=1)}")[2])
        self.assertEqual(d["meta"]["von"], D1.isoformat())
        self.assertEqual([x["day"] for x in d["days"]], [D1.isoformat()])

    def test_ungueltiger_zeitraum(self):
        for q in ("from=2026-12-17&to=2026-12-16", "from=kaputt", "from=2020-01-01&to=2026-12-16", "to=2026-13-01"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.get("/api/data?" + q)
            self.assertEqual(e.exception.code, 400, q)

    def test_unbekannter_pfad(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get("/../common.py")
        self.assertEqual(e.exception.code, 404)

    def test_export_bettet_daten_sicher_ein(self):
        page = web.embed("<head><!--DATA--></head>", {"x": "</script><script>alert(1)</script>"})
        self.assertNotIn("</script><script>alert", page)
        self.assertEqual(page.count("</script>"), 1)


if __name__ == "__main__":
    unittest.main()
