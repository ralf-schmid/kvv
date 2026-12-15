#!/usr/bin/env python3
"""Collector: fragt den KVV-Abfahrtsmonitor (EFA JSON) fuer Joehlingen ab.

- Rohantwort jedes Abrufs wird komprimiert archiviert (Beweissicherung).
- Schienen-Abfahrten werden als Beobachtung (obs) in SQLite gespeichert.
- Naechtlich wird der Soll-Fahrplan des Folgetags gezogen (useRealtime=0),
  damit auch Fahrten erkannt werden, die nie in der Echtzeit-Liste auftauchten.
- Heartbeat-Datei fuer den Docker-Healthcheck.
"""
import gzip
import json
import logging
import os
import random
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import datetime as dt

import common as c

POLL_SEC = int(os.environ.get("POLL_SEC", "60"))
FAST_POLL_SEC = int(os.environ.get("FAST_POLL_SEC", "30"))   # kurz vor Abfahrten
FAST_WINDOW_MIN = int(os.environ.get("FAST_WINDOW_MIN", "12"))
LIMIT = int(os.environ.get("LIMIT", "40"))
SOLL_HOUR = int(os.environ.get("SOLL_HOUR", "3"))
RAW_KEEP_DAYS = int(os.environ.get("RAW_KEEP_DAYS", "120"))
SOLL_RETRY_SEC = 30 * 60  # nach fehlgeschlagenem Soll-Snapshot nicht bei jedem Poll erneut blaettern

log = logging.getLogger("collector")
STOP = False


def _sig(*_):
    global STOP
    STOP = True


def build_url(realtime=True, limit=LIMIT, date=None, time_hhmm=None):
    p = {
        "outputFormat": "JSON",
        "coordOutputFormat": "WGS84[dd.ddddd]",
        "depType": "stopEvents",
        "locationServerActive": "1",
        "mode": "direct",
        "name_dm": c.STOP_ID,
        "type_dm": "stop",
        "useOnlyStops": "1",
        "useRealtime": "1" if realtime else "0",
        "limit": str(limit),
    }
    if date:
        p["itdDate"] = date
        p["itdTime"] = time_hhmm or "0000"
        p["itdDateTimeDepArr"] = "dep"
    return c.BASE_URL + "?" + urllib.parse.urlencode(p, safe="[]")


def fetch(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": c.USER_AGENT})
    t0 = time.time()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        return r.status, body, int((time.time() - t0) * 1000)


def archive_raw(ts, status, body):
    """Eine Zeile pro Abruf, tageweise .jsonl.gz (angehaengte gzip-Mitglieder sind gueltig)."""
    day = dt.datetime.fromtimestamp(ts, c.TZ).strftime("%Y-%m-%d")
    d = os.path.join(c.DATA_DIR, "raw")
    os.makedirs(d, exist_ok=True)
    line = json.dumps({"ts": ts, "http": status, "body": body.decode("utf-8", "replace")}, ensure_ascii=False)
    with gzip.open(os.path.join(d, f"{day}.jsonl.gz"), "ab") as f:
        f.write((line + "\n").encode("utf-8"))


def prune_raw():
    d = os.path.join(c.DATA_DIR, "raw")
    if not os.path.isdir(d):
        return
    limit = time.time() - RAW_KEEP_DAYS * 86400
    for fn in os.listdir(d):
        p = os.path.join(d, fn)
        if os.path.getmtime(p) < limit:
            os.remove(p)


def store_poll(con, ts, ok, http, dur, n, err, obs=(), notices=(), statuses=()):
    cur = con.execute(
        "INSERT INTO polls(ts,ok,http_status,duration_ms,n_dep,err) VALUES (?,?,?,?,?,?)",
        (ts, ok, http, dur, n, err),
    )
    pid = cur.lastrowid
    con.executemany(
        "INSERT INTO obs(poll_id,ts,trip_key,soll,real,delay_min,status,cancelled,line,direction,"
        "dirc,train_num,platform,mot,has_rt) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            (pid, o["ts"], o["trip_key"], o["soll"], o["real"], o["delay_min"], o["status"],
             o["cancelled"], o["line"], o["direction"], o["dirc"], o["train_num"], o["platform"],
             o["mot"], o["has_rt"])
            for o in obs
        ],
    )
    for iid, subj, sub, text in notices:
        con.execute(
            "INSERT INTO notices(info_id,subject,subtitle,text,first_seen,last_seen) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(info_id) DO UPDATE SET last_seen=excluded.last_seen",
            (iid, subj, sub, text, ts, ts),
        )
    for st, line, delay in statuses:
        con.execute(
            "INSERT INTO status_seen(status,n,first_seen,example) VALUES (?,1,?,?) "
            "ON CONFLICT(status) DO UPDATE SET n=n+1",
            (str(st), ts, f"{line} delay={delay}"),
        )
    con.commit()


def poll_once(con):
    ts = int(time.time())
    try:
        status, body, dur = fetch(build_url())
        archive_raw(ts, status, body)
        j = json.loads(body.decode("utf-8", "replace"))
        obs, notices, statuses = c.parse_departures(j, ts)
        store_poll(con, ts, 1, status, dur, len(obs), None, obs, notices, statuses)
        return obs
    except Exception as e:  # Lueckenlosigkeit: Fehler werden als Fehl-Poll protokolliert
        log.warning("poll fehlgeschlagen: %s", e)
        code = getattr(e, "code", None)
        store_poll(con, ts, 0, code, None, 0, str(e)[:300])
        return []


def snapshot_soll(con, day):
    """Soll-Fahrplan eines Tages (dt.date) ziehen; blaettert per Zeit vorwaerts."""
    ymd = day.strftime("%Y%m%d")
    start = dt.datetime(day.year, day.month, day.day, tzinfo=c.TZ)
    end_epoch = int((start + dt.timedelta(days=1)).timestamp())
    cur_time = "0000"
    seen = set()
    n_new = 0
    for _ in range(40):
        status, body, _ = fetch(build_url(realtime=False, limit=100, date=ymd, time_hhmm=cur_time), timeout=30)
        j = json.loads(body.decode("utf-8", "replace"))
        obs, _, _ = c.parse_departures(j, 0)
        if not obs:
            break
        last = max(o["soll"] for o in obs)
        for o in obs:
            if o["soll"] >= end_epoch or o["trip_key"] in seen:
                continue
            seen.add(o["trip_key"])
            con.execute(
                "INSERT OR REPLACE INTO soll(trip_key,soll,line,direction,dirc,train_num,mot,fetched) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (o["trip_key"], o["soll"], o["line"], o["direction"], o["dirc"], o["train_num"],
                 o["mot"], int(time.time())),
            )
            n_new += 1
        if last >= end_epoch:
            break
        nxt = dt.datetime.fromtimestamp(last, c.TZ) + dt.timedelta(minutes=1)
        if nxt.date() != day:
            break
        cur_time = nxt.strftime("%H%M")
        time.sleep(1)
    con.commit()
    log.info("Soll-Snapshot %s: %d Fahrten", ymd, n_new)
    return n_new


def heartbeat():
    with open(os.path.join(c.DATA_DIR, "heartbeat"), "w") as f:
        f.write(str(int(time.time())))


def next_interval(obs):
    now = time.time()
    for o in obs:
        t = o["real"] or o["soll"]
        if 0 <= t - now <= FAST_WINDOW_MIN * 60:
            return FAST_POLL_SEC
    return POLL_SEC


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    signal.signal(signal.SIGTERM, _sig)
    signal.signal(signal.SIGINT, _sig)
    con = c.connect()
    last_soll_day = None
    # Beim Start: heute und morgen Soll sicherstellen
    for off in (0, 1):
        d = (dt.datetime.now(c.TZ) + dt.timedelta(days=off)).date()
        try:
            snapshot_soll(con, d)
        except Exception as e:
            log.warning("Soll-Snapshot %s fehlgeschlagen: %s", d, e)
    last_soll_day = dt.datetime.now(c.TZ).date()
    last_soll_try = 0
    while not STOP:
        t0 = time.time()
        obs = poll_once(con)
        heartbeat()
        now = dt.datetime.now(c.TZ)
        if now.hour >= SOLL_HOUR and last_soll_day != now.date() and time.time() - last_soll_try >= SOLL_RETRY_SEC:
            last_soll_try = time.time()
            try:
                snapshot_soll(con, (now + dt.timedelta(days=1)).date())
                prune_raw()
                last_soll_day = now.date()
            except Exception as e:
                log.warning("Soll-Snapshot fehlgeschlagen: %s", e)
        interval = next_interval(obs) + random.uniform(-2, 2)
        sleep = max(5, interval - (time.time() - t0))
        end = time.time() + sleep
        while not STOP and time.time() < end:
            time.sleep(0.5)
    log.info("beendet")


if __name__ == "__main__":
    sys.exit(main())
