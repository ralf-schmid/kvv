import datetime as dt
import ftplib
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(__file__))
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="kvv-test-publish-"))
import synth  # noqa: E402
import common as c  # noqa: E402
import publish  # noqa: E402
import web  # noqa: E402

D1 = dt.datetime.now(c.TZ).date() - dt.timedelta(days=3)
at = lambda h, m: int(dt.datetime(D1.year, D1.month, D1.day, h, m, tzinfo=c.TZ).timestamp())


class FakeFtp:
    def __init__(self, rename_over_existing=True):
        self.files, self.log, self.over = {}, [], rename_over_existing

    def storbinary(self, cmd, fp):
        name = cmd.split(" ", 1)[1]
        self.files[name] = fp.read()
        self.log.append(("STOR", name))

    def rename(self, a, b):
        if b in self.files and not self.over:
            raise ftplib.error_perm("553 Zieldatei existiert")
        self.files[b] = self.files.pop(a)
        self.log.append(("RENAME", a, b))

    def delete(self, name):
        del self.files[name]
        self.log.append(("DELE", name))

    def quit(self):
        self.log.append(("QUIT",))


class Publish(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="kvv-publish-")
        web.DB = os.path.join(cls.dir, "bahn.sqlite")
        con = c.connect(web.DB)
        trips = [synth.trip(at(7, 10), "1", delay=4), synth.trip(at(7, 40), "2", "R", cancel_from=6)]
        synth.soll_snapshot(con, os.path.join(cls.dir, "raw"), D1, trips, at(3, 0))
        synth.run(con, os.path.join(cls.dir, "raw"), trips, at(4, 0), at(10, 0))
        con.close()

    @classmethod
    def tearDownClass(cls):
        web.DB = None
        shutil.rmtree(cls.dir, ignore_errors=True)

    def build(self):
        con = c.connect(web.DB)
        try:
            return publish.build(con)
        finally:
            con.close()

    def test_seite_laedt_daten_nach(self):
        page, _ = self.build()
        page = page.decode("utf-8")
        self.assertIn('window.KVV_SRC="data.json"', page)
        self.assertNotIn("<!--DATA-->", page)
        self.assertNotIn("window.KVV_DATA=", page)  # keine eingebetteten Daten in der Seite

    def test_formular_nur_mit_feedback_url(self):
        old = publish.FEEDBACK_URL
        try:
            publish.FEEDBACK_URL = ""
            self.assertNotIn(b"window.KVV_FEEDBACK=", self.build()[0])
            publish.FEEDBACK_URL = "https://kontakt.ralf-schmid.de"
            self.assertIn(b'window.KVV_FEEDBACK="https://kontakt.ralf-schmid.de";', self.build()[0])
        finally:
            publish.FEEDBACK_URL = old

    def test_daten_wie_api_ab_messbeginn(self):
        _, data = self.build()
        d = json.loads(data)
        self.assertEqual(d["meta"]["von"], D1.isoformat())
        got = {t["zug"]: t for t in d["trips"]}
        self.assertEqual(got["1"]["state"], "gefahren")
        self.assertEqual(got["2"]["state"], "Ausfall (gemeldet)")
        self.assertEqual(d["claims"], [])  # keine Fahrt ab 30 Min, nach dem Ausfall fuhr noch keine Bahn

    def test_messbeginn_blendet_angebrochenen_starttag_aus(self):
        start = (D1 + dt.timedelta(days=1)).isoformat()
        c.MESSBEGINN = start
        try:
            d = json.loads(self.build()[1])
        finally:
            c.MESSBEGINN = ""
        self.assertEqual(d["meta"]["von"], start)
        self.assertEqual(d["trips"], [])  # alle Testfahrten liegen am Tag davor

    def test_kein_upload_wenn_collector_steht(self):
        con = c.connect(web.DB)
        try:
            publish.check_fresh(con, now=at(10, 10))  # letzter Abruf kurz vor 10:00
            with self.assertRaises(RuntimeError) as e:
                publish.check_fresh(con, now=at(11, 0))
        finally:
            con.close()
        self.assertIn("nicht veroeffentlicht", str(e.exception))

    def test_nur_abgefahrene_fahrten(self):
        con = c.connect(web.DB)
        try:  # "jetzt" = 07:30 am Messtag: Fahrt um 07:40 darf noch nicht drin sein
            con.execute("DELETE FROM trip_days")  # endgueltige Partition aus anderen Tests verwerfen
            con.commit()
            d = json.loads(publish.build(con, now=at(7, 30))[1])
        finally:
            con.close()
        self.assertEqual([t["zug"] for t in d["trips"]], ["1"])

    def test_upload_atomar_daten_vor_seite(self):
        ftp = FakeFtp()
        ftp.files["data.json"] = b"alt"
        publish.upload([("data.json", b"neu"), ("index.html", b"<html>")], connect=lambda: ftp)
        self.assertEqual(ftp.files, {"data.json": b"neu", "index.html": b"<html>"})
        self.assertEqual([x[0] for x in ftp.log], ["STOR", "RENAME", "STOR", "RENAME", "QUIT"])
        self.assertEqual(ftp.log[0], ("STOR", "data.json.tmp"))

    def test_upload_server_ohne_ueberschreibendes_rename(self):
        ftp = FakeFtp(rename_over_existing=False)
        ftp.files["data.json"] = b"alt"
        publish.upload([("data.json", b"neu")], connect=lambda: ftp)
        self.assertEqual(ftp.files, {"data.json": b"neu"})
        self.assertIn(("DELE", "data.json"), ftp.log)

    def test_out_schreibt_lokal(self):
        out = tempfile.mkdtemp(prefix="kvv-publish-out-")
        try:
            publish.once(out)
            self.assertEqual(sorted(os.listdir(out)), ["data.json", "index.html"])
        finally:
            shutil.rmtree(out, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
