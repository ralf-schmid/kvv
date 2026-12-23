"""Gemeinsame Funktionen: Konfiguration, Datenbank, Parser fuer EFA-JSON (KVV)."""
import os
import re
import sqlite3
import datetime as dt
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Berlin")

STOP_ID = os.environ.get("STOP_ID", "7001531")  # Joehlingen
DATA_DIR = os.environ.get("DATA_DIR", "/data")
BASE_URL = os.environ.get(
    "BASE_URL", "https://projekte.kvv-efa.de/sl3-alone/XSLT_DM_REQUEST"
)
USER_AGENT = os.environ.get(
    "USER_AGENT", "bahn-monitor/1.0 (privat; Messung Puenktlichkeit Joehlingen)"
)
# motType: 0 Zug, 1 S-Bahn, 2 U-Bahn, 3 Stadtbahn, 4 Tram, 13 Zug Nahverkehr,
# 14-16 Fernverkehr, 17 SEV (Schienenersatzverkehr). Busse (5,6,7) bleiben draussen.
# Erster voll gemessener Tag (JJJJ-MM-TT); frueher liegende Tage zeigen Dashboard und Veroeffentlichung nicht
MESSBEGINN = os.environ.get("MESSBEGINN", "")
RAIL_MOT = set(os.environ.get("RAIL_MOT", "0,1,2,3,4,13,14,15,16,17").split(","))

DB_PATH = os.path.join(DATA_DIR, "bahn.sqlite")

SCHEMA = """
CREATE TABLE IF NOT EXISTS polls (
  id INTEGER PRIMARY KEY, ts INTEGER NOT NULL, ok INTEGER NOT NULL,
  http_status INTEGER, duration_ms INTEGER, n_dep INTEGER, err TEXT);
CREATE INDEX IF NOT EXISTS ix_polls_ts ON polls(ts);

CREATE TABLE IF NOT EXISTS obs (
  poll_id INTEGER NOT NULL, ts INTEGER NOT NULL, trip_key TEXT NOT NULL,
  soll INTEGER NOT NULL, real INTEGER, delay_min INTEGER, status TEXT,
  cancelled INTEGER NOT NULL DEFAULT 0, line TEXT, direction TEXT, dirc TEXT,
  train_num TEXT, platform TEXT, mot TEXT, has_rt INTEGER NOT NULL DEFAULT 0, grund TEXT);
CREATE INDEX IF NOT EXISTS ix_obs_trip ON obs(trip_key, ts);
CREATE INDEX IF NOT EXISTS ix_obs_soll ON obs(soll);

CREATE TABLE IF NOT EXISTS soll (
  trip_key TEXT PRIMARY KEY, soll INTEGER NOT NULL, line TEXT, direction TEXT,
  dirc TEXT, train_num TEXT, mot TEXT, fetched INTEGER);
CREATE INDEX IF NOT EXISTS ix_soll_soll ON soll(soll);

CREATE TABLE IF NOT EXISTS notices (
  info_id TEXT PRIMARY KEY, subject TEXT, subtitle TEXT, text TEXT,
  first_seen INTEGER, last_seen INTEGER);

CREATE TABLE IF NOT EXISTS status_seen (
  status TEXT PRIMARY KEY, n INTEGER, first_seen INTEGER, example TEXT);

-- Gold-Layer: klassifizierte Fahrten, je Tag als Partition neu berechenbar (gold.py)
CREATE TABLE IF NOT EXISTS trips (
  day TEXT NOT NULL, trip_key TEXT NOT NULL, soll INTEGER NOT NULL, line TEXT, dirc TEXT,
  direction TEXT, train_num TEXT, state TEXT NOT NULL, final_delay INTEGER,
  cancel_lead_min REAL, esc TEXT, note TEXT, avg TEXT, PRIMARY KEY (day, trip_key));
CREATE TABLE IF NOT EXISTS trip_days (
  day TEXT PRIMARY KEY, computed_at INTEGER, version INTEGER, final INTEGER,
  n INTEGER, coverage REAL, has_soll INTEGER);

-- Verkehrsmeldungen der AVG (ticker.py): Abrufe, Meldungen je Textfassung, Zuglisten
CREATE TABLE IF NOT EXISTS ticker_polls (
  ts INTEGER NOT NULL, kind TEXT NOT NULL, notice_id TEXT, ok INTEGER NOT NULL,
  http_status INTEGER, n INTEGER, err TEXT);
CREATE INDEX IF NOT EXISTS ix_ticker_polls_ts ON ticker_polls(kind, ts);
CREATE TABLE IF NOT EXISTS avg_notices (
  notice_id TEXT NOT NULL, source TEXT NOT NULL, version TEXT NOT NULL,
  valid_from INTEGER, valid_to INTEGER, subject TEXT, text TEXT, lines TEXT, cause TEXT,
  unparsed INTEGER NOT NULL DEFAULT 0, first_seen INTEGER, last_seen INTEGER,
  PRIMARY KEY (notice_id, source, version));
CREATE TABLE IF NOT EXISTS avg_notice_trains (
  notice_id TEXT NOT NULL, version TEXT NOT NULL, train_num TEXT NOT NULL,
  from_stop TEXT, from_time TEXT, to_stop TEXT, to_time TEXT,
  PRIMARY KEY (notice_id, version, train_num, from_time));
CREATE INDEX IF NOT EXISTS ix_avg_trains_num ON avg_notice_trains(train_num);
"""

# Spalten, die nach der ersten Inbetriebnahme dazukamen (CREATE TABLE IF NOT EXISTS ergaenzt sie nicht)
MIGRATIONS = [("trips", "avg", "TEXT"), ("obs", "grund", "TEXT")]


def connect(path=None):
    path = path or DB_PATH
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    con = sqlite3.connect(path, timeout=30)
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    for table, col, typ in MIGRATIONS:
        if col not in {r[1] for r in con.execute(f"PRAGMA table_info({table})")}:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    return con


def to_epoch(d):
    """EFA-Zeitobjekt {'year','month','day','hour','minute'} -> Epoch (Europe/Berlin)."""
    if not d:
        return None
    naive = dt.datetime(
        int(d["year"]), int(d["month"]), int(d["day"]), int(d["hour"]), int(d["minute"])
    )
    return int(naive.replace(tzinfo=TZ).timestamp())


def linie(name):
    """Linienname fuer Auswertung und Anzeige. Der RE 45 heisst seit 13.12.2026 RB 45; die Auskunft nennt beide Namen."""
    s = (name or "").replace(" ", "")
    return "RB45" if s == "RE45" else s


def _as_list(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def _is_cancelled(status, item):
    """TRIP_CANCELLED = ganze Fahrt, DEPARTURE_CANCELLED (nur in realtimeStatus) = Halt hier entfaellt.

    delay=-9999 allein zaehlt nicht: kam in den Rohdaten nur zusammen mit einem der beiden Kennzeichen vor."""
    if "CANCEL" in f"{status} {item.get('realtimeStatus')}".upper():
        return True
    for a in _as_list(item.get("attrs")):
        if "CANCEL" in str(a.get("name", "")).upper() or "CANCEL" in str(a.get("value", "")).upper():
            return True
    return False


# Hinweise der Auskunft sind reiner Text ohne Typ: Ausstattung, Einlasshinweise und Platzhalter sind kein Grund
KEIN_GRUND = re.compile(r"Klimaanlage|WLAN|Stufenlos|Niederflur|Fahrrad|Rollstuhl|barrierefrei|Fahrtziel|nähere Informationen", re.I)


def _grund(sl):
    """Grund laut Fahrplanauskunft im Wortlaut, z. B. "Kurzfristiger Personalausfall"; None, wenn keiner genannt ist."""
    texte = [str(h.get("content") or "").strip() for h in _as_list(sl.get("hints"))]
    return "; ".join(t for t in texte if t and not KEIN_GRUND.search(t)) or None


def parse_departures(j, poll_ts):
    """EFA-JSON -> (Liste Beobachtungen nur Schiene, Liste Hinweise, Liste aller Status-Strings)."""
    obs, notices, statuses = [], [], []
    for it in _as_list(j.get("departureList")):
        sl = it.get("servingLine") or {}
        mot = str(sl.get("motType", ""))
        status = it.get("realtimeTripStatus")
        statuses.append((status, sl.get("number"), sl.get("delay")))
        # Hinweise (Stoerungs-/Baustellenmeldungen) immer mitnehmen
        li = it.get("lineInfos")
        if li:
            for info in _as_list(li.get("lineInfo") if isinstance(li, dict) else li):
                t = info.get("infoText") or {}
                iid = next(
                    (p.get("value") for p in _as_list(t.get("paramList")) if p.get("name") == "infoID"),
                    None,
                )
                if iid:
                    notices.append(
                        (iid, t.get("subject"), t.get("subtitle"), t.get("htmlText") or t.get("content"))
                    )
        if mot not in RAIL_MOT:
            continue
        soll = to_epoch(it.get("dateTime"))
        real = to_epoch(it.get("realDateTime"))
        if soll is None:
            continue
        has_rt = 1 if (real is not None and str(sl.get("realtime", "0")) == "1") else 0
        delay_raw = sl.get("delay")
        cancelled = _is_cancelled(status, it)
        if real is not None:
            delay_min = int(round((real - soll) / 60))
        elif delay_raw not in (None, "", "-9999"):
            delay_min = int(delay_raw)
        else:
            delay_min = None
        proj = sl.get("liErgRiProj") or {}
        dirc = proj.get("direction")  # H = Richtung Karlsruhe, R = Richtung Bretten/Heilbronn
        train = sl.get("trainNum")
        line = sl.get("number")
        key = f"{train}|{soll}" if train else f"{line}|{dirc}|{soll}"
        obs.append(
            dict(
                ts=poll_ts, trip_key=key, soll=soll, real=real, delay_min=delay_min,
                status=status, cancelled=1 if cancelled else 0, line=line,
                direction=sl.get("direction"), dirc=dirc, train_num=train,
                platform=it.get("platformName") or it.get("platform") or "", mot=mot,
                has_rt=has_rt, grund=_grund(sl),
            )
        )
    return obs, notices, statuses


def richtung_label(dirc, direction=""):
    if dirc == "H":
        return "Richtung Karlsruhe"
    if dirc == "R":
        return "Richtung Bretten/Heilbronn"
    return "unbekannt"
