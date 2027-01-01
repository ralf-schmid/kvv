import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import feedback as fb  # noqa: E402

BITS = 8  # kleine Aufgabe, damit die Tests schnell sind


def solve(salt, bits):
    n = 0
    while not fb.pow_ok(salt, n, bits):
        n += 1
    return n


class Clock:
    def __init__(self, t=1_800_000_000):
        self.t = t

    def __call__(self):
        return self.t


def app(clock=None):
    sent = []
    a = fb.Feedback(send=sent.append, now=clock or Clock(), secret=b"test", bits=BITS)
    return a, sent


def form(a, clock, **kw):
    ch = a.challenge()
    clock.t += fb.MIN_FILL_SEC + 1
    f = {"kind": "idee", "text": "Bitte eine Auswertung nur für Schultage.", "name": "", "mail": "",
         "website": "", "token": ch["token"], "nonce": solve(ch["salt"], ch["bits"])}
    f.update(kw)
    return f


class Pruefung(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.a, self.sent = app(self.clock)

    def rejected(self, f, code, ip="1.2.3.4"):
        with self.assertRaises(fb.Rejected) as cm:
            self.a.submit(f, ip)
        self.assertEqual(cm.exception.code, code)
        self.assertEqual(self.sent, [])

    def test_gueltig_genau_eine_mail_an_den_betreiber(self):
        self.assertEqual(self.a.submit(form(self.a, self.clock), "1.2.3.4"), "ok")
        self.assertEqual(len(self.sent), 1)
        m = self.sent[0]
        self.assertEqual(m["To"], fb.MAIL_TO)
        self.assertIsNone(m["Cc"])
        self.assertIsNone(m["Bcc"])
        self.assertIsNone(m["Reply-To"])

    def test_keine_kopie_an_den_absender(self):
        """Angegebene Adresse nur als Reply-To, nie als Empfaenger."""
        self.a.submit(form(self.a, self.clock, mail="anna@beispiel.de", name="Anna"), "1.2.3.4")
        m = self.sent[0]
        self.assertEqual(m["To"], fb.MAIL_TO)
        self.assertNotIn("anna@beispiel.de", m["To"])
        self.assertIsNone(m["Cc"])
        self.assertIsNone(m["Bcc"])
        self.assertIn("anna@beispiel.de", m["Reply-To"])

    def test_betreff_fest_ohne_nutzertext(self):
        self.a.submit(form(self.a, self.clock, kind="lob", text="Gewinn! Klick hier sofort jetzt."), "1.2.3.4")
        self.assertEqual(self.sent[0]["Subject"], "[KVV-Rückmeldung] Lob")

    def test_kontaktformular_eigener_betreff_und_zaehler(self):
        self.a.submit(form(self.a, self.clock, kind="kontakt", mail="a@example.org"), "1.2.3.4")
        m = self.sent[0]
        self.assertEqual((m["To"], m["Subject"]), (fb.MAIL_TO, "[Website] Kontaktformular"))
        self.assertIn("www.ralf-schmid.de/contact", m.get_content())
        self.assertNotRegex(m.as_string() + m.get_content(), "(?i)kvv|Jöhlingen")
        day, = self.a.stats().values()
        self.assertEqual((day.get("sent"), day["sent_kontakt"]), (None, 1))

    def test_header_injection_in_mail_abgelehnt(self):
        self.rejected(form(self.a, self.clock, mail="a@b.de\r\nBcc: opfer@x.de"), "mail")
        self.rejected(form(self.a, self.clock, mail="a@b.de, opfer@x.de"), "mail")

    def test_header_injection_im_namen_abgelehnt(self):
        self.rejected(form(self.a, self.clock, name="Anna\r\nBcc: opfer@x.de", mail="a@b.de"), "name")

    def test_lockfeld_meldet_ok_sendet_nichts(self):
        self.assertEqual(self.a.submit(form(self.a, self.clock, website="http://spam"), "1.2.3.4"), "ignoriert")
        self.assertEqual(self.sent, [])

    def test_zu_schnell_ausgefuellt(self):
        ch = self.a.challenge()
        self.clock.t += 1
        f = {"kind": "idee", "text": "x" * 20, "token": ch["token"], "nonce": solve(ch["salt"], BITS)}
        self.rejected(f, "zu_schnell")

    def test_token_abgelaufen(self):
        f = form(self.a, self.clock)
        self.clock.t += fb.MAX_AGE_SEC
        self.rejected(f, "abgelaufen")

    def test_token_nur_einmal(self):
        f = form(self.a, self.clock)
        self.a.submit(f, "1.2.3.4")
        with self.assertRaises(fb.Rejected) as cm:
            self.a.submit(dict(f), "5.6.7.8")
        self.assertEqual(cm.exception.code, "token")
        self.assertEqual(len(self.sent), 1)

    def test_token_gefaelscht(self):
        f = form(self.a, self.clock)
        ts, salt, bits, sig = f["token"].split(".")
        f["token"] = ".".join([ts, salt, "1", sig])  # leichtere Aufgabe erschleichen
        self.rejected(f, "token")
        self.rejected(form(self.a, self.clock, token="kaputt"), "token")

    def test_rechenaufgabe_falsch(self):
        f = form(self.a, self.clock)
        while fb.pow_ok(f["token"].split(".")[1], f["nonce"], BITS):
            f["nonce"] += 1
        self.rejected(f, "token")

    def test_inhalt(self):
        self.rejected(form(self.a, self.clock, kind="werbung"), "art")
        self.rejected(form(self.a, self.clock, text="kurz"), "text_laenge")
        self.rejected(form(self.a, self.clock, text="x" * (fb.TEXT_MAX + 1)), "text_laenge")
        self.rejected(form(self.a, self.clock, text="a http://a b http://b c http://c d www.d.de"), "links")
        self.rejected(form(self.a, self.clock, text="Hallo\x00 Welt hier"), "text")

    def test_grenze_je_absender(self):
        for _ in range(fb.PER_SENDER_HOUR):
            self.a.submit(form(self.a, self.clock), "9.9.9.9")
        self.rejected_after = len(self.sent)
        with self.assertRaises(fb.Rejected) as cm:
            self.a.submit(form(self.a, self.clock), "9.9.9.9")
        self.assertEqual(cm.exception.code, "zu_viele")
        self.a.submit(form(self.a, self.clock), "8.8.8.8")  # anderer Absender geht
        self.assertEqual(len(self.sent), fb.PER_SENDER_HOUR + 1)

    def test_grenze_je_absender_ipv6_gilt_fuers_ganze_64er_netz(self):
        for i in range(fb.PER_SENDER_HOUR):
            self.a.submit(form(self.a, self.clock), f"2001:db8:1:2::{i:x}")
        with self.assertRaises(fb.Rejected) as cm:
            self.a.submit(form(self.a, self.clock), "2001:db8:1:2:ffff::1")
        self.assertEqual(cm.exception.code, "zu_viele")
        self.a.submit(form(self.a, self.clock), "2001:db8:1:3::1")  # anderes Netz geht
        self.assertNotEqual(fb.sender_net("::ffff:1.2.3.4"), fb.sender_net("::ffff:1.2.3.5"))

    def test_tageslimit(self):
        for i in range(fb.DAILY_MAX):
            self.a.submit(form(self.a, self.clock), f"10.0.{i // 200}.{i % 200}")
        with self.assertRaises(fb.Rejected) as cm:
            self.a.submit(form(self.a, self.clock), "10.1.1.1")
        self.assertEqual(cm.exception.code, "tageslimit")
        self.clock.t += 86400
        self.assertEqual(self.a.submit(form(self.a, self.clock), "10.1.1.1"), "ok")

    def test_versandfehler_zaehlt_nicht_ins_tageslimit(self):
        def boom(msg):
            raise OSError("smtp weg")
        self.a.send = boom
        with self.assertRaises(fb.Rejected) as cm:
            self.a.submit(form(self.a, self.clock), "1.2.3.4")
        self.assertEqual(cm.exception.code, "versand")
        self.assertEqual(self.a.day_count, 0)

    def test_zaehler_je_tag_ohne_inhalt(self):
        self.a.submit(form(self.a, self.clock, kind="lob", mail="anna@beispiel.de"), "1.2.3.4")
        self.a.submit(form(self.a, self.clock, website="x"), "1.2.3.4")
        with self.assertRaises(fb.Rejected):
            self.a.submit(form(self.a, self.clock, text="kurz"), "1.2.3.4")
        (day, c), = self.a.stats().items()
        self.assertEqual((c["sent"], c["sent_lob"], c["honeypot"], c["rejected_text_laenge"]), (1, 1, 1, 1))
        self.assertNotIn("anna", json.dumps(self.a.stats()))

    def test_zaehler_ueberleben_neustart(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(), "stats.json")
        a = fb.Feedback(send=lambda m: None, now=self.clock, secret=b"t", bits=BITS, stats_file=path)
        a.submit(form(a, self.clock), "1.2.3.4")
        b = fb.Feedback(send=lambda m: None, now=self.clock, secret=b"t", bits=BITS, stats_file=path)
        self.assertEqual(list(b.stats().values())[0]["sent"], 1)

    def test_ip_nur_gehasht(self):
        self.a.submit(form(self.a, self.clock), "203.0.113.7")
        self.assertNotIn("203.0.113.7", repr(self.a.senders))


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.clock = Clock()
        cls.app, cls.sent = app(cls.clock)
        fb.APP = cls.app
        cls.srv = fb.ThreadingHTTPServer(("127.0.0.1", 0), fb.Handler)
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def req(self, path, data=None, origin="https://www.ralf-schmid.de", ctype="application/json", method=None):
        h = {"Content-Type": ctype} if data is not None else {}
        if origin:
            h["Origin"] = origin
        r = urllib.request.Request(self.url + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(r) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_ablauf(self):
        st, h, body = self.req("/api/challenge")
        self.assertEqual(st, 200)
        self.assertEqual(h["Access-Control-Allow-Origin"], "https://www.ralf-schmid.de")
        ch = json.loads(body)
        self.clock.t += fb.MIN_FILL_SEC + 1
        f = {"kind": "hinweis", "text": "Fahrt um 7:14 war nicht ausgefallen.", "token": ch["token"],
             "nonce": solve(ch["salt"], ch["bits"])}
        st, h, body = self.req("/api/feedback", json.dumps(f).encode())
        self.assertEqual((st, json.loads(body)), (200, {"ok": True}))

    def test_fremde_origin_abgelehnt(self):
        self.assertEqual(self.req("/api/challenge", origin="https://spam.example")[0], 403)
        self.assertEqual(self.req("/api/challenge", origin=None)[0], 403)
        self.assertEqual(self.req("/api/feedback", b"{}", origin="https://spam.example")[0], 403)

    def test_preflight(self):
        st, h, _ = self.req("/api/feedback", method="OPTIONS")
        self.assertEqual(st, 204)
        self.assertIn("POST", h["Access-Control-Allow-Methods"])

    def test_nur_json(self):
        self.assertEqual(self.req("/api/feedback", b"kind=idee", ctype="application/x-www-form-urlencoded")[0], 415)

    def test_kaputtes_json_bekommt_400(self):
        for body in (b"[" * 16000, json.dumps({"token": "1.a.8.\u00e9"}).encode(),
                     json.dumps(form(self.app, self.clock, kind=[])).encode()):
            self.assertEqual(self.req("/api/feedback", body)[0], 400)

    def test_haengende_verbindung_wird_beendet(self):
        import socket
        old, fb.Handler.timeout = fb.Handler.timeout, 0.2
        try:
            self.assertTrue(old)
            with socket.create_connection(self.srv.server_address, timeout=5) as s:
                s.sendall(b"POST /api/feedback HTTP/1.1\r\nOrigin: https://www.ralf-schmid.de\r\n"
                          b"Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{")
                self.assertEqual(s.recv(100), b"")
        finally:
            fb.Handler.timeout = old

    def test_zu_gross(self):
        self.assertEqual(self.req("/api/feedback", b"{" + b" " * (fb.MAX_BODY + 1) + b"}")[0], 413)

    def test_stats_nur_mit_token(self):
        old = fb.STATS_TOKEN
        try:
            fb.STATS_TOKEN = ""
            self.assertEqual(self.req("/api/stats", origin=None)[0], 404)
            fb.STATS_TOKEN = "geheim"
            self.assertEqual(self.req("/api/stats", origin=None)[0], 404)
            r = urllib.request.Request(self.url + "/api/stats", headers={"Authorization": "Bearer geheim"})
            with urllib.request.urlopen(r) as resp:
                self.assertIn("days", json.loads(resp.read()))
        finally:
            fb.STATS_TOKEN = old

    def test_health(self):
        self.assertEqual(self.req("/healthz", origin=None)[0], 200)


if __name__ == "__main__":
    unittest.main()
