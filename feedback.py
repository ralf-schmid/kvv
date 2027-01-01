#!/usr/bin/env python3
"""Rueckmeldungen (/kvv) und Kontaktformular (/contact/) per Mail an den Betreiber (Container in dtadmin).

Ablauf im Browser:
  1. GET  /api/challenge  -> signiertes Token mit Zeitstempel und Rechenaufgabe (Proof-of-Work)
  2. Browser rechnet die Aufgabe (ca. 1 s), Mensch fuellt das Formular aus
  3. POST /api/feedback   -> Pruefungen, dann genau eine Mail an MAIL_TO

Keine Spamschleuder:
  - Empfaenger fest (MAIL_TO), nie eine Adresse aus dem Formular. Keine Kopie, keine Bestaetigungsmail.
  - Angegebene Adresse nur als Reply-To, nach Pruefung; Betreff fest, nie Nutzertext.
  - Lockfeld, Mindest-Ausfuellzeit, Token nur einmal gueltig, Proof-of-Work,
    Grenzen je Absender (nur im Speicher) und je Tag, Origin-Pruefung, Groessen- und Linkgrenzen.

Datenschutz: speichert nichts. IP-Adressen nur gehasht und nur im Speicher fuer die Ratenbegrenzung;
Protokoll ohne Inhalt und ohne IP.

  python feedback.py   # Port 8080, Konfiguration ueber Umgebungsvariablen (siehe ENV unten)
"""
import base64
import collections
import datetime as dt
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import smtplib
import ssl
import sys
import threading
import time
import urllib.parse
from email.headerregistry import Address
from email.message import EmailMessage
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo("Europe/Berlin")
except Exception:  # pragma: no cover
    TZ = dt.timezone.utc

ENV = os.environ.get
PORT = int(ENV("PORT", "8080"))
MAIL_TO = ENV("MAIL_TO", "mail@ralf-schmid.de")
SMTP_HOST = ENV("SMTP_HOST", "")
SMTP_PORT = int(ENV("SMTP_PORT", "465"))   # 465 = TLS sofort, 587 = STARTTLS
SMTP_USER = ENV("SMTP_USER", "")
SMTP_PASS = ENV("SMTP_PASS", "")
MAIL_FROM = ENV("MAIL_FROM", "") or SMTP_USER
ORIGINS = {o.strip().rstrip("/") for o in ENV("ALLOWED_ORIGINS", "https://www.ralf-schmid.de,https://ralf-schmid.de").split(",") if o.strip()}
SECRET = (ENV("FEEDBACK_SECRET", "") or secrets.token_hex(32)).encode()  # ohne Angabe: Tokens gelten bis zum Neustart
POW_BITS = int(ENV("POW_BITS", "16"))        # 16 Bit = im Mittel 65 536 Versuche, im Browser ca. 1 s
MIN_FILL_SEC = int(ENV("MIN_FILL_SEC", "4"))
MAX_AGE_SEC = int(ENV("MAX_AGE_SEC", str(2 * 3600)))
PER_SENDER_HOUR = int(ENV("PER_SENDER_HOUR", "5"))
DAILY_MAX = int(ENV("DAILY_MAX", "30"))
STATS_FILE = ENV("STATS_FILE", "")          # optional: Tageszaehler dauerhaft (Volume), sonst nur im Speicher
STATS_TOKEN = ENV("STATS_TOKEN", "")        # Bearer-Token fuer /api/stats (NAS holt die Zaehler); leer = aus
STATS_DAYS = 400

KINDS = {"idee": "Idee / Wunsch", "lob": "Lob", "hinweis": "Hinweis / Fehler", "sonstiges": "Sonstiges",
         "kontakt": "Kontaktformular"}   # kontakt = /contact/ der Website, alle anderen = /kvv
TEXT_MIN, TEXT_MAX = 10, 3000
NAME_MAX, MAIL_MAX = 80, 120
MAX_LINKS = 3
MAX_BODY = 16 * 1024
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\u2028\u2029]")   # Steuerzeichen (Tab/Zeilenumbruch nur im Text erlaubt)
MAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$")
LINK_RE = re.compile(r"https?://|www\.", re.I)


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def leading_zero_bits(digest):
    n = 0
    for byte in digest:
        if byte == 0:
            n += 8
            continue
        return n + 8 - byte.bit_length()
    return n


def pow_ok(salt, nonce, bits):
    """Proof-of-Work: SHA-256("salt:nonce") beginnt mit `bits` Null-Bits."""
    if not isinstance(nonce, int) or nonce < 0 or nonce > 2 ** 32:
        return False
    return leading_zero_bits(hashlib.sha256(f"{salt}:{nonce}".encode()).digest()) >= bits


def sender_net(ip):
    """IPv6 auf das /64 kuerzen: so viele Adressen hat ein einzelner Anschluss, sonst griffe die Grenze je Absender nicht."""
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return ip or "-"
    return f"{int(a) >> 64:x}/64" if a.version == 6 and not a.ipv4_mapped else ip


class Rejected(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code, self.status = code, status


class Feedback:
    """Pruefung und Versand; ohne HTTP, damit testbar. send(msg) verschickt eine EmailMessage."""

    def __init__(self, send=None, now=time.time, secret=SECRET, bits=POW_BITS, stats_file=STATS_FILE):
        self.send = send or smtp_send
        self.now = now
        self.secret = secret
        self.bits = bits
        self.lock = threading.Lock()
        self.used = {}                                   # token-sig -> Ablauf; verhindert Wiederverwendung
        self.senders = collections.defaultdict(list)     # hash(IP) -> Zeitpunkte der letzten Stunde
        self.day, self.day_count = None, 0
        self.stats_file = stats_file
        self.daily = self._load_stats()                  # {"YYYY-MM-DD": {zaehler: n}}, nur Zahlen

    # --- Zaehler (nur Anzahlen je Tag, keine Inhalte) ----------------------------
    def _load_stats(self):
        try:
            with open(self.stats_file, encoding="utf-8") as f:
                d = json.load(f)
            return {k: dict(v) for k, v in d.items() if isinstance(v, dict)}
        except (OSError, ValueError, TypeError):
            return {}

    def count(self, key, n=1):
        day = dt.datetime.fromtimestamp(self.now(), TZ).date().isoformat()
        with self.lock:
            d = self.daily.setdefault(day, {})
            d[key] = d.get(key, 0) + n
            for old in sorted(self.daily)[:-STATS_DAYS]:
                del self.daily[old]
            if self.stats_file:
                tmp = self.stats_file + ".tmp"
                try:
                    with open(tmp, "w", encoding="utf-8") as f:
                        json.dump(self.daily, f, separators=(",", ":"))
                    os.replace(tmp, self.stats_file)
                except OSError as e:
                    print(f"feedback: Zaehler nicht gespeichert ({type(e).__name__})", file=sys.stderr, flush=True)

    def stats(self):
        with self.lock:
            return {k: dict(v) for k, v in self.daily.items()}

    # --- Token -----------------------------------------------------------------
    def challenge(self):
        ts = int(self.now())
        salt = _b64(secrets.token_bytes(12))
        body = f"{ts}.{salt}.{self.bits}"
        sig = _b64(hmac.new(self.secret, body.encode(), hashlib.sha256).digest())
        self.count("challenges")
        return {"token": f"{body}.{sig}", "salt": salt, "bits": self.bits}

    def _check_token(self, token, nonce):
        try:
            ts_s, salt, bits_s, sig = str(token).split(".")
            ts, bits = int(ts_s), int(bits_s)
        except (ValueError, AttributeError):
            raise Rejected("token")
        want = _b64(hmac.new(self.secret, f"{ts}.{salt}.{bits}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(want, sig) or bits < self.bits:
            raise Rejected("token")
        age = self.now() - ts
        if age < MIN_FILL_SEC:
            raise Rejected("zu_schnell", 429)
        if age > MAX_AGE_SEC:
            raise Rejected("abgelaufen")
        if not pow_ok(salt, nonce, bits):
            raise Rejected("token")
        with self.lock:
            now = self.now()
            for k in [k for k, exp in self.used.items() if exp < now]:
                del self.used[k]
            if sig in self.used:
                raise Rejected("token")
            self.used[sig] = ts + MAX_AGE_SEC

    # --- Grenzen ---------------------------------------------------------------
    def _sender_key(self, ip):
        return hmac.new(self.secret, sender_net(ip).encode(), hashlib.sha256).hexdigest()[:16]

    def _check_limits(self, ip):
        now = self.now()
        today = dt.datetime.fromtimestamp(now, TZ).date()
        with self.lock:
            if self.day != today:
                self.day, self.day_count = today, 0
            if self.day_count >= DAILY_MAX:
                raise Rejected("tageslimit", 429)
            key = self._sender_key(ip)
            hits = [t for t in self.senders[key] if now - t < 3600]
            if len(hits) >= PER_SENDER_HOUR:
                self.senders[key] = hits
                raise Rejected("zu_viele", 429)
            hits.append(now)
            self.senders[key] = hits
            for k in [k for k, v in self.senders.items() if not v or now - v[-1] > 3600]:
                del self.senders[k]
            self.day_count += 1

    # --- Inhalt ----------------------------------------------------------------
    @staticmethod
    def clean(form):
        kind = form.get("kind")
        if kind not in KINDS:
            raise Rejected("art")
        text = form.get("text")
        if not isinstance(text, str):
            raise Rejected("text")
        text = text.replace("\r\n", "\n").strip()
        if CTRL.search(text):
            raise Rejected("text")
        if not TEXT_MIN <= len(text) <= TEXT_MAX:
            raise Rejected("text_laenge")
        if len(LINK_RE.findall(text)) > MAX_LINKS:
            raise Rejected("links")
        name = form.get("name") or ""
        mail = form.get("mail") or ""
        if not isinstance(name, str) or not isinstance(mail, str):
            raise Rejected("feld")
        name, mail = name.strip(), mail.strip()
        if len(name) > NAME_MAX or CTRL.search(name) or "\n" in name or LINK_RE.search(name):
            raise Rejected("name")
        if mail and (len(mail) > MAIL_MAX or not MAIL_RE.match(mail)):
            raise Rejected("mail")
        return kind, text, name, mail

    def message(self, kind, text, name, mail):
        """Genau ein Empfaenger: MAIL_TO. Absenderadresse nur als Reply-To."""
        msg = EmailMessage()
        contact = kind == "kontakt"
        msg["From"] = Address("Website – Kontakt" if contact else "Bahn Jöhlingen – Rückmeldung", addr_spec=MAIL_FROM or MAIL_TO)
        msg["To"] = MAIL_TO
        msg["Subject"] = "[Website] Kontaktformular" if contact else f"[KVV-Rückmeldung] {KINDS[kind]}"
        if mail:
            msg["Reply-To"] = Address(name[:NAME_MAX] if name else "", addr_spec=mail)
        stamp = dt.datetime.fromtimestamp(self.now(), TZ).strftime("%d.%m.%Y %H:%M")
        msg.set_content(
            f"Art:   {KINDS[kind]}\n"
            f"Name:  {name or '(keine Angabe)'}\n"
            f"Mail:  {mail or '(keine Angabe, Antwort nicht möglich)'}\n"
            f"Zeit:  {stamp}\n"
            f"{'-' * 40}\n{text}\n{'-' * 40}\n"
            f"Gesendet über das Formular auf www.ralf-schmid.de/{'contact' if contact else 'kvv'}. Der Absender hat keine Kopie erhalten.\n")
        return msg

    def submit(self, form, ip=""):
        """form: dict aus dem JSON-Body. Gibt 'ok' oder 'ignoriert' (Lockfeld) zurueck, sonst Rejected."""
        try:
            if not isinstance(form, dict):
                raise Rejected("feld")
            if form.get("website"):                     # Lockfeld: Bot bekommt "ok", es geht nichts raus
                self.count("honeypot")
                return "ignoriert"
            self._check_token(form.get("token"), form.get("nonce"))
            kind, text, name, mail = self.clean(form)
            self._check_limits(ip)
            msg = self.message(kind, text, name, mail)
        except Rejected as e:
            self.count("rejected_" + e.code)
            raise
        try:
            self.send(msg)
        except Exception:
            with self.lock:
                self.day_count -= 1
            self.count("send_error")
            raise Rejected("versand", 502)
        if kind != "kontakt":     # "sent" ist in Grafana die Zahl der KVV-Rueckmeldungen
            self.count("sent")
        self.count("sent_" + kind)
        return "ok"


def smtp_send(msg):
    if not (SMTP_HOST and SMTP_USER and SMTP_PASS):
        raise RuntimeError("SMTP nicht konfiguriert")
    ctx = ssl.create_default_context()
    if SMTP_PORT == 465:
        s = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=20, context=ctx)
    else:
        s = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=20)
        s.starttls(context=ctx)
    try:
        s.login(SMTP_USER, SMTP_PASS)
        s.send_message(msg, from_addr=MAIL_FROM, to_addrs=[MAIL_TO])  # Empfaenger fest, nie aus dem Formular
    finally:
        try:
            s.quit()
        except Exception:
            s.close()


APP = None


def client_ip(handler):
    """Hinter Traefik: X-Real-Ip bzw. letzter Eintrag in X-Forwarded-For."""
    real = handler.headers.get("X-Real-Ip")
    if real:
        return real.strip()
    xff = handler.headers.get("X-Forwarded-For")
    if xff:
        return xff.split(",")[-1].strip()
    return handler.client_address[0]


class Handler(BaseHTTPRequestHandler):
    server_version = "kvv-feedback"
    sys_version = ""
    timeout = 15   # haengende Verbindungen beenden, sonst belegt jede dauerhaft einen Thread

    def _origin(self):
        o = (self.headers.get("Origin") or "").rstrip("/")
        return o if o in ORIGINS else None

    def _send(self, code, obj, origin=None):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        origin = self._origin()
        if not origin:
            return self._send(403, {"ok": False, "error": "origin"})
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Methods", "GET, POST")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Vary", "Origin")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path == "/healthz":
            return self._send(200, {"ok": True})
        if path == "/api/stats":  # nur fuer die NAS, mit Token; ohne STATS_TOKEN abgeschaltet
            auth = self.headers.get("Authorization") or ""
            if not STATS_TOKEN or not hmac.compare_digest(auth.encode(), f"Bearer {STATS_TOKEN}".encode()):
                return self._send(404, {"ok": False, "error": "nicht_gefunden"})
            return self._send(200, {"ok": True, "days": APP.stats()})
        if path == "/api/challenge":
            origin = self._origin()
            if not origin:
                return self._send(403, {"ok": False, "error": "origin"})
            return self._send(200, APP.challenge(), origin)
        self._send(404, {"ok": False, "error": "nicht_gefunden"})

    def do_POST(self):
        if urllib.parse.urlsplit(self.path).path != "/api/feedback":
            return self._send(404, {"ok": False, "error": "nicht_gefunden"})
        origin = self._origin()
        if not origin:
            return self._send(403, {"ok": False, "error": "origin"})
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            return self._send(415, {"ok": False, "error": "format"}, origin)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 < n <= MAX_BODY:
            return self._send(413, {"ok": False, "error": "zu_gross"}, origin)
        try:
            form = json.loads(self.rfile.read(n).decode("utf-8"))
            APP.submit(form, client_ip(self))
        except (ValueError, TypeError, RecursionError) as e:  # auch falsche Typen und tiefe Verschachtelung im JSON
            print(f"feedback: abgelehnt (format, {type(e).__name__})", file=sys.stderr, flush=True)
            return self._send(400, {"ok": False, "error": "format"}, origin)
        except Rejected as e:
            print(f"feedback: abgelehnt ({e.code})", file=sys.stderr, flush=True)
            return self._send(e.status, {"ok": False, "error": e.code}, origin)
        print("feedback: verarbeitet", file=sys.stderr, flush=True)
        self._send(200, {"ok": True}, origin)

    def log_message(self, fmt, *args):  # kein Zugriffsprotokoll: keine IPs, keine Pfade mit Inhalt
        pass


def main():
    global APP
    APP = Feedback()
    if not (SMTP_HOST and SMTP_USER and SMTP_PASS):
        print("Warnung: SMTP_HOST/SMTP_USER/SMTP_PASS fehlen, Versand schlaegt fehl", file=sys.stderr, flush=True)
    srv = ThreadingHTTPServer(("", PORT), Handler)
    srv.daemon_threads = True
    print(f"feedback: Port {PORT}, Empfaenger fest {MAIL_TO}, Origins {sorted(ORIGINS)}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
