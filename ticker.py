#!/usr/bin/env python3
"""Verkehrsmeldungen der AVG (avg.info) archivieren und den gemessenen Fahrten zuordnen.

Die Seite loescht abgelaufene Meldungen. Was nicht archiviert ist, ist weg. Darum:
- Liste alle TICKER_LIST_SEC (15 Min) abrufen, Detailseite bei neuer oder geaenderter Meldung
  und stuendlich, solange die Meldung gilt (die AVG aktualisiert den Text, z. B. die Zugliste).
- Jede Antwort unveraendert nach data/raw/ticker/YYYY-MM-DD.jsonl.gz (eigene Datei, damit sich
  Collector und Ticker beim Anhaengen nicht in die Quere kommen). replay.py spielt sie nach.
- Tabellen: ticker_polls (Abdeckung), avg_notices (je Meldung und Textfassung), avg_notice_trains.

Zuordnung (annotate): Meldung und Messung bleiben getrennt. Eine Meldung aendert nie die
Kategorie einer Fahrt, sie liefert nur Ursache laut AVG und den Vorlauf der Meldung.
"""
import bisect
import datetime as dt
import gzip
import hashlib
import json
import logging
import os
import re
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from html import unescape
from html.parser import HTMLParser

import common as c

LIST_URL = os.environ.get("AVG_TICKER_URL", "https://www.avg.info/fahrplan/verkehrsmeldungen.html")
LIST_SEC = int(os.environ.get("TICKER_LIST_SEC", "900"))
DETAIL_REFRESH_SEC = int(os.environ.get("TICKER_DETAIL_REFRESH_SEC", "3600"))      # kurze Meldungen (Stoerung des Tages)
DETAIL_REFRESH_LONG_SEC = int(os.environ.get("TICKER_DETAIL_REFRESH_LONG_SEC", "86400"))  # Bauphasen ueber Wochen
MARKER = "ixkvvticker_list"     # TYPO3-Plugin der Seite; fehlt er, hat sich die Seite geaendert
TRAIN_MARGIN_SEC = 3 * 3600     # Zug-Zuordnung: Gueltigkeit +-3 h (Zeiten der Meldung gelten an anderen Halten)
LINE_MAX_SPAN_SEC = 30 * 3600   # Linien-Zuordnung nur fuer kurze Meldungen (Stoerung des Tages, keine Bauphasen)
COVER_SEC = 3600                # Meldungslage gilt als bekannt, wenn die Liste +-1 h um die Abfahrt abgerufen wurde

# Betreiber DB statt AVG: kein Abgleich mit AVG-Meldungen, Grund aus der Fahrplanauskunft (obs.grund)
DB_LINES = ("RB", "RE")  # shortcut: nach Linie, in Joehlingen stimmt das mit dem Feld operator ueberein; bei Betreiberwechsel anpassen

log = logging.getLogger("ticker")
STOP = False

# Ursache laut AVG, per Stichwort. Reihenfolge = Vorrang. Der Originaltext steht immer daneben.
CAUSES = [
    ("Personal (AVG)", r"Fahrpersonal|Personal(?:mangel|engp|ausf|knapp)|Engp[aä]sse?n? beim Personal|Krankenstand|Krankheitsf[aä]ll"),
    ("Fahrzeug (AVG)", r"Fahrzeug(?:st[oö]rung|mangel|engp|ausfall|schaden|defekt)|Fahrzeugen|technische[rn]? (?:St[oö]rung|Defekt) am (?:Zug|Fahrzeug)|defekte[ns]? (?:Zug|Fahrzeug)"),
    ("Streik", r"\bStreik|Warnstreik|Arbeitskampf"),
    ("extern (Einsatz, Wetter, Unfall)", r"Notarzt|Polizei|Feuerwehr|Rettungs|Unwetter|\bSturm|Gewitter|Hochwasser|\bSchnee|Gl[aä]tte|\bEis\b"
                                         r"|\bBaum\b|B[aä]ume|Personen im Gleis|Personenunfall|Unfall|Notfall|Vandalismus|Kabeldiebstahl|brand\b|Tiere? im Gleis|Fremdeinwirkung"),
    ("Infrastruktur/Bau", r"Stellwerk|Signal|Weiche|Oberleitung|Fahrleitung|Bahn[uü]bergang|Bauarbeiten|Bauma[sß]+nahme|Gleisarbeiten|Baustelle"
                          r"|InfraGO|DB Netz|Streckensperrung|gesperrt|Gleisschaden|Schienenbruch|Infrastruktur|St[oö]rung an der Strecke"),
]
UNKNOWN_CAUSE = "ohne Angabe"
LINE_RE = re.compile(r"(?<![A-Za-z0-9])(S\d{1,2}|RE ?\d{1,3}|RB ?\d{1,3})(?![0-9])")
TRAIN_RE = re.compile(r"^(?:(?:S|RE|RB) ?\d{1,3}\s+)?(\d{4,6})\s+(.+?)\s*\((\d{1,2})[:.](\d{2})\s*Uhr\)\s*[–—-]\s*(.+?)\s*\((\d{1,2})[:.](\d{2})\s*Uhr\)")
TRAIN_LIKE = re.compile(r"^(?:(?:S|RE|RB) ?\d{1,3}\s+)?\d{4,6}\s")
DATE_RE = re.compile(r"Von (\d{2})\.(\d{2})\.(\d{4}) (\d{1,2}):(\d{2}) Uhr bis (\d{2})\.(\d{2})\.(\d{4}) (\d{1,2}):(\d{2}) Uhr")


def _sig(*_):
    global STOP
    STOP = True


def cause_of(text):
    """Ursache laut AVG. Eine Zeile "Grund: ..." (Baustellenmeldungen) hat Vorrang vor dem uebrigen Text."""
    grund = [ln for ln in (text or "").split("\n") if ln.strip().lower().startswith("grund:")]
    for part in (grund, [text or ""]):
        for label, pat in CAUSES:
            if any(re.search(pat, x, re.I) for x in part):
                return label
    return UNKNOWN_CAUSE


def lines_of(text):
    return sorted({m.group(1).replace(" ", "") for m in LINE_RE.finditer(text or "")})


def detail_url(nid):
    q = {"tx_ixkvvticker_list[action]": "detail", "tx_ixkvvticker_list[controller]": "Ticker",
         "tx_ixkvvticker_list[detailID]": str(nid)}
    return LIST_URL + "?" + urllib.parse.urlencode(q)


class _Blocks(HTMLParser):
    """Sammelt die Meldungsbloecke (Liste: div.ix_kvv_ticker_list, Detail: div.ticker-detail)."""

    def __init__(self, cls):
        super().__init__(convert_charrefs=True)
        self.cls, self.items, self.cur, self.depth, self.field, self.buf = cls, [], None, 0, None, []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if self.cur is None:
            if tag == "div" and self.cls in (a.get("class") or "").split():
                self.cur = dict(attrs=a, subject="", paras=[], date="", href="")
                self.depth = 1
            return
        if tag == "div":
            self.depth += 1
        if tag == "a" and "detailID" in (a.get("href") or ""):
            self.cur["href"] = a["href"]
        cls = (a.get("class") or "").split()
        if tag in ("h2", "h3"):
            self._start("subject")
        elif tag == "span" and "date" in cls:
            self._start("date")
        elif tag == "p" and not ({"link", "backlink"} & set(cls)):
            self._start("para")
        elif tag == "br" and self.field:
            self.buf.append("\n")

    def _start(self, f):
        self.field, self.buf = f, []

    def handle_endtag(self, tag):
        if self.cur is None:
            return
        if self.field and ((self.field == "subject" and tag in ("h2", "h3")) or (self.field == "date" and tag == "span")
                           or (self.field == "para" and tag == "p")):
            txt = re.sub(r"[ \t\r\f\v\xa0]+", " ", "".join(self.buf)).strip()
            if self.field == "para":
                if txt:
                    self.cur["paras"].append(txt)
            else:
                self.cur[self.field] = txt
            self.field = None
        if tag == "div":
            self.depth -= 1
            if self.depth == 0:
                self.items.append(self.cur)
                self.cur = None

    def handle_data(self, data):
        if self.cur is not None and self.field:
            self.buf.append(data)


def _parse_date(s):
    m = DATE_RE.search(s or "")
    if not m:
        return None, None
    g = [int(x) for x in m.groups()]
    a = dt.datetime(g[2], g[1], g[0], g[3], g[4], tzinfo=c.TZ)
    b = dt.datetime(g[7], g[6], g[5], g[8], g[9], tzinfo=c.TZ)
    return int(a.timestamp()), int(b.timestamp())


def _version(*parts):
    return hashlib.sha1("\x1f".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:12]


_CACHE = {}


def _region(page):
    """Nur der Ticker-Bereich der Seite (ohne Navigation, Nonces usw.). ValueError bei unbekannter Struktur."""
    i = page.find(MARKER)
    if i < 0:
        raise ValueError("Seitenstruktur unbekannt (Ticker-Plugin nicht gefunden)")
    j = page.find("TYPO3SEARCH_end", i)
    return page[i:j] if j > 0 else page[i:]


def _cached(kind, page, fn):
    """Unveraenderte Seiten nicht erneut parsen (Replay ueber Monate: ~100 gleiche Listen pro Tag)."""
    reg = _region(page)
    key = (kind, hashlib.sha1(reg.encode("utf-8")).hexdigest())
    if key not in _CACHE:
        if len(_CACHE) > 512:
            _CACHE.clear()
        _CACHE[key] = fn(reg)
    return json.loads(json.dumps(_CACHE[key]))  # Kopie: Aufrufer duerfen das Ergebnis aendern


def parse_list(page):
    """Listenseite -> [dict(id, valid_from, valid_to, subject, text)]. ValueError bei unbekannter Struktur."""
    return _cached("list", page, _parse_list)


def parse_detail(page):
    """Detailseite -> dict(valid_from, valid_to, subject, text, trains, unparsed). ValueError bei unbekannter Struktur."""
    return _cached("detail", page, _parse_detail)


def _parse_list(page):
    p = _Blocks("ix_kvv_ticker_list")
    p.feed(page)
    out = []
    for it in p.items:
        m = re.search(r"detailID(?:%5D|\])=(\d+)", unescape(it["href"]))
        vf, vt = it["attrs"].get("validfrom"), it["attrs"].get("validto")
        if not m:
            raise ValueError("Meldung ohne Detail-ID")
        if not (vf and vf.isdigit() and vt and vt.isdigit()):
            vf, vt = _parse_date(it["date"])
        out.append(dict(id=m.group(1), valid_from=int(vf) if vf else None, valid_to=int(vt) if vt else None,
                        subject=it["subject"], text="\n".join(it["paras"])))
    return out


def _parse_detail(page):
    p = _Blocks("ticker-detail")
    p.feed(page)
    if len(p.items) != 1:
        raise ValueError(f"{len(p.items)} Detailbloecke statt 1")
    it = p.items[0]
    vf, vt = _parse_date(it["date"])
    trains, unparsed = [], 0
    for para in it["paras"]:
        for ln in para.split("\n"):
            ln = ln.strip()
            m = TRAIN_RE.match(ln)
            if m:
                g = m.groups()
                trains.append(dict(train_num=g[0], from_stop=g[1].strip(), from_time=f"{int(g[2]):02d}:{g[3]}",
                                   to_stop=g[4].strip(), to_time=f"{int(g[5]):02d}:{g[6]}"))
            elif TRAIN_LIKE.match(ln):
                unparsed += 1
    return dict(valid_from=vf, valid_to=vt, subject=it["subject"], text="\n".join(it["paras"]),
                trains=trains, unparsed=unparsed)


def _poll_row(con, ts, kind, nid, ok, http, n, err):
    con.execute("INSERT INTO ticker_polls(ts,kind,notice_id,ok,http_status,n,err) VALUES (?,?,?,?,?,?,?)",
                (ts, kind, nid, ok, http, n, err))


def _upsert_notice(con, nid, source, ts, vf, vt, subject, text, extra=0):
    ver = _version(subject, text, vf, vt)
    con.execute(
        "INSERT INTO avg_notices(notice_id,source,version,valid_from,valid_to,subject,text,lines,cause,unparsed,first_seen,last_seen) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(notice_id,source,version) DO UPDATE SET "
        "first_seen=MIN(first_seen,excluded.first_seen), last_seen=MAX(last_seen,excluded.last_seen)",
        (nid, source, ver, vf, vt, subject, text, ",".join(lines_of(f"{subject}\n{text}")),
         cause_of(f"{subject}\n{text}"), extra, ts, ts))
    return ver


def ingest_list(con, ts, status, body):
    """Rohantwort der Liste -> DB. Einziger Pfad fuer Livebetrieb und Replay. Gibt Meldungen zurueck."""
    try:
        if status != 200:
            raise ValueError(f"HTTP {status}")
        items = parse_list(body.decode("utf-8", "replace"))
    except ValueError as e:
        _poll_row(con, ts, "list", None, 0, status, 0, str(e)[:300])
        con.commit()
        return None
    for it in items:
        it["version"] = _upsert_notice(con, it["id"], "list", ts, it["valid_from"], it["valid_to"], it["subject"], it["text"])
    _poll_row(con, ts, "list", None, 1, status, len(items), None)
    con.commit()
    return items


def ingest_detail(con, ts, status, body, nid):
    try:
        if status != 200:
            raise ValueError(f"HTTP {status}")
        d = parse_detail(body.decode("utf-8", "replace"))
    except ValueError as e:
        _poll_row(con, ts, "detail", str(nid), 0, status, 0, str(e)[:300])
        con.commit()
        return None
    ver = _upsert_notice(con, str(nid), "detail", ts, d["valid_from"], d["valid_to"], d["subject"], d["text"], d["unparsed"])
    con.executemany(
        "INSERT OR IGNORE INTO avg_notice_trains(notice_id,version,train_num,from_stop,from_time,to_stop,to_time) VALUES (?,?,?,?,?,?,?)",
        [(str(nid), ver, t["train_num"], t["from_stop"], t["from_time"], t["to_stop"], t["to_time"]) for t in d["trains"]])
    _poll_row(con, ts, "detail", str(nid), 1, status, len(d["trains"]), None)
    con.commit()
    return d


def raw_dir():
    return os.path.join(c.DATA_DIR, "raw", "ticker")


def archive(ts, status, body, kind, nid=None, rdir=None):
    d = rdir or raw_dir()
    os.makedirs(d, exist_ok=True)
    rec = {"ts": ts, "http": status, "kind": kind, "body": body.decode("utf-8", "replace")}
    if nid is not None:
        rec["notice_id"] = str(nid)
    fn = dt.datetime.fromtimestamp(ts, c.TZ).strftime("%Y-%m-%d")
    with gzip.open(os.path.join(d, f"{fn}.jsonl.gz"), "ab") as f:
        f.write((json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8"))


def load_record(con, rec):
    """Eine archivierte Zeile nachspielen (replay.py)."""
    body = rec["body"].encode("utf-8")
    if rec.get("kind") == "ticker_list":
        ingest_list(con, rec["ts"], rec.get("http"), body)
    elif rec.get("kind") == "ticker_detail":
        ingest_detail(con, rec["ts"], rec.get("http"), body, rec["notice_id"])


def _fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": c.USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""


def poll(con, state, now=None, fetch=_fetch, rdir=None, pause=1.0):
    """Ein Durchlauf: Liste holen, Details fuer neue/geaenderte/faellige Meldungen. state merkt sich je ID (Version, Zeit)."""
    ts = int(time.time()) if now is None else now
    try:
        status, body = fetch(LIST_URL)
    except Exception as e:  # Netzfehler: als Fehl-Abruf protokollieren, Abdeckung zeigt die Luecke
        _poll_row(con, ts, "list", None, 0, None, 0, str(e)[:300])
        con.commit()
        log.warning("Liste fehlgeschlagen: %s", e)
        return 0
    archive(ts, status, body, "ticker_list", rdir=rdir)
    items = ingest_list(con, ts, status, body)
    if items is None:
        log.warning("Liste nicht auswertbar (HTTP %s)", status)
        return 0
    n = 0
    for it in items:
        prev = state.get(it["id"])
        current = it["valid_to"] is None or it["valid_to"] >= ts
        short = it["valid_from"] is not None and it["valid_to"] is not None and it["valid_to"] - it["valid_from"] <= LINE_MAX_SPAN_SEC
        every = DETAIL_REFRESH_SEC if short else DETAIL_REFRESH_LONG_SEC
        due = prev is None or prev[0] != it["version"] or (current and ts - prev[1] >= every)
        if not due:
            continue
        if n and pause:
            time.sleep(pause)
        t = int(time.time()) if now is None else now
        try:
            st, b = fetch(detail_url(it["id"]))
        except Exception as e:
            _poll_row(con, t, "detail", it["id"], 0, None, 0, str(e)[:300])
            con.commit()
            continue
        archive(t, st, b, "ticker_detail", it["id"], rdir=rdir)
        if ingest_detail(con, t, st, b, it["id"]) is not None:
            state[it["id"]] = (it["version"], t)
        n += 1
    return n


# ---------------------------------------------------------------- Zuordnung zu Fahrten

def load_index(con, t0, t1):
    """Meldungen, Zuglisten und Abdeckung rund um [t0, t1) fuer annotate()."""
    lo, hi = t0 - LINE_MAX_SPAN_SEC - TRAIN_MARGIN_SEC, t1 + TRAIN_MARGIN_SEC
    polls = [r[0] for r in con.execute(
        "SELECT ts FROM ticker_polls WHERE kind='list' AND ok=1 AND ts>=? AND ts<? ORDER BY ts", (t0 - COVER_SEC, t1 + COVER_SEC))]
    start = con.execute("SELECT MIN(ts) FROM ticker_polls WHERE kind='list' AND ok=1").fetchone()[0]
    trains, listed = {}, set()
    for nid, num, vf, vt, cause, subj, first in con.execute(
            "SELECT t.notice_id, t.train_num, n.valid_from, n.valid_to, n.cause, n.subject, MIN(n.first_seen) "
            "FROM avg_notice_trains t JOIN avg_notices n ON n.notice_id=t.notice_id AND n.version=t.version AND n.source='detail' "
            "WHERE n.valid_to>=? AND n.valid_from<? GROUP BY t.notice_id, t.train_num, n.valid_from, n.valid_to",
            (lo, hi)):
        trains.setdefault(num, []).append(dict(id=nid, vf=vf, vt=vt, cause=cause, subject=subj, first=first))
        listed.add(nid)
    # je Meldung die juengste Fassung (Detail vor Liste), erstes Auftauchen ueber alle Fassungen
    notices = {}
    for nid, source, vf, vt, lines, cause, subj, first, last in con.execute(
            "SELECT notice_id, source, valid_from, valid_to, lines, cause, subject, first_seen, last_seen FROM avg_notices "
            "WHERE valid_to>=? AND valid_from<? ORDER BY notice_id, source='detail', last_seen", (lo, hi)):
        n = notices.setdefault(nid, dict(id=nid, first=first))
        n["first"] = min(n["first"], first)
        n.update(vf=vf, vt=vt, lines={c.linie(x) for x in (lines or "").split(",") if x}, cause=cause, subject=subj, listed=nid in listed)
    return dict(polls=polls, trains=trains, notices=list(notices.values()), start=start)


def _covered(polls, t):
    i = bisect.bisect_left(polls, t - COVER_SEC)
    return i < len(polls) and polls[i] <= t + COVER_SEC


def match(trip, idx):
    """Meldung zu einer Fahrt. trip: dict mit soll, train_num, linie. Ergebnis: dict mit level Zug|Linie|keine|keine Daten|DB.

    grund = Hinweis der KVV-Auskunft im Wortlaut; bei verschwundenen S4-Zuegen der letzte vor dem Verschwinden."""
    if str(trip.get("linie") or "").startswith(DB_LINES):
        return dict(level="DB", grund=trip.get("grund"))
    grund = trip.get("grund") or trip.get("last_hint")
    kvv = dict(grund=grund) if grund else {}
    soll = trip["soll"]
    hits = [n for n in idx["trains"].get(str(trip.get("train_num") or ""), [])
            if n["vf"] is not None and n["vf"] - TRAIN_MARGIN_SEC <= soll <= n["vt"] + TRAIN_MARGIN_SEC]
    level = "Zug"
    if not hits:
        level = "Linie"
        # Meldungen mit Zugliste nennen die betroffenen Zuege selbst: nicht auf andere Zuege der Linie uebertragen
        hits = [n for n in idx["notices"] if trip.get("linie") in n["lines"] and n["vf"] is not None and not n["listed"]
                and n["vt"] - n["vf"] <= LINE_MAX_SPAN_SEC and n["vf"] - COVER_SEC <= soll <= n["vt"]]
    if not hits:
        return dict(level="keine" if _covered(idx["polls"], soll) else "keine Daten", **kvv)
    h = min(hits, key=lambda n: (n["first"], n["id"]))
    # Schon beim ersten Abruf ueberhaupt vorhanden: die Meldung kann aelter sein, Vorlauf ist eine Untergrenze
    lead_ge = idx.get("start") is not None and h["first"] <= idx["start"]
    return dict(level=level, id=h["id"], cause=h["cause"], subject=h["subject"],
                lead_min=round((soll - h["first"]) / 60), lead_ge=lead_ge, span_h=round((h["vt"] - h["vf"]) / 3600, 1),
                n=len({x["id"] for x in hits}), **kvv)


def annotate(con, res, t0, t1):
    idx = load_index(con, t0, t1)
    for r in res:
        r["avg"] = match(r, idx)
    return idx


def notices_for(con, t0, t1, lines):
    """Meldungen (juengste Fassung) zu den Linien, die im Zeitraum gelten. Fuer Bericht und Dashboard."""
    idx = load_index(con, t0, t1)
    out = [n for n in idx["notices"] if n["lines"] & set(lines) and n["vt"] >= t0 and n["vf"] < t1]
    return sorted(out, key=lambda n: (n["vf"], n["id"]))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    con = c.connect()
    state = {}
    while not STOP:
        t0 = time.time()
        try:
            n = poll(con, state)
            log.info("Verkehrsmeldungen abgerufen, %d Detailseiten", n)
        except Exception as e:  # nie abstuerzen; der naechste Lauf versucht es erneut
            log.exception("Durchlauf fehlgeschlagen: %s", e)
        end = t0 + LIST_SEC
        while not STOP and time.time() < end:
            time.sleep(1)
    log.info("beendet")


if __name__ == "__main__":
    sys.exit(main())
