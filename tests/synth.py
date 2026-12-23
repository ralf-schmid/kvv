"""Synthetische EFA-Antworten fuer Tests, eingespielt ueber den echten Livepfad
(archive_raw -> ingest bzw. store_soll_page), damit Replay und Gold-Layer pruefbar sind."""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import collector as col  # noqa: E402
import common as c  # noqa: E402

MIN = 60


def tp(epoch):
    d = dt.datetime.fromtimestamp(epoch, c.TZ)
    return dict(year=str(d.year), month=str(d.month), day=str(d.day), hour=str(d.hour), minute=str(d.minute))


def efa(soll, real, train, dirc, status="MONITORED", line="S4", mot="1", delay=None, hints=()):
    sl = dict(number=line, motType=mot, direction="Ziel " + dirc, trainNum=train,
              realtime="1" if real else "0", liErgRiProj=dict(direction=dirc))
    if hints:
        sl["hints"] = [dict(content=h) for h in hints]
    if delay is not None:
        sl["delay"] = str(delay)
    it = dict(stopID=c.STOP_ID, dateTime=tp(soll), servingLine=sl, platformName="1")
    if real:
        it["realDateTime"] = tp(real)
    if status:
        it["realtimeTripStatus"] = status
    return it


def trip(soll, train, dirc="H", delay=0, vanish_min=None, cancel_from=None, line="S4", hints=()):
    """vanish_min: verschwindet so viele Min vor Prognose; cancel_from: ab so vielen Min vor Soll als Ausfall."""
    return dict(soll=int(soll), train=train, dirc=dirc, delay=delay, vanish_min=vanish_min, cancel_from=cancel_from, line=line, hints=hints)


def body_at(ts, trips):
    deps = []
    for t in trips:
        dep = t["soll"] + t["delay"] * MIN
        if not (t["soll"] - 150 * MIN <= ts <= dep):
            continue
        if t["vanish_min"] is not None and ts > dep - t["vanish_min"] * MIN:
            continue
        if t["cancel_from"] is not None and ts >= t["soll"] - t["cancel_from"] * MIN:
            deps.append(efa(t["soll"], None, t["train"], t["dirc"], status="TRIP_CANCELLED", delay=-9999, line=t["line"], hints=t["hints"]))
        else:
            deps.append(efa(t["soll"], dep, t["train"], t["dirc"], delay=t["delay"], line=t["line"], hints=t["hints"]))
    deps.append(efa(ts + 9 * MIN, ts + 9 * MIN, None, "H", line="159", mot="6"))  # Bus, wird gefiltert
    return json.dumps({"departureList": deps}).encode("utf-8")


def run(con, raw_dir, trips, t_start, t_end, gaps=(), step=60):
    ts = int(t_start)
    while ts < t_end:
        if any(a <= ts < b for a, b in gaps):
            col.store_poll(con, ts, 0, None, None, 0, "simulierter Ausfall")
        else:
            body = body_at(ts, trips)
            col.archive_raw(ts, 200, body, raw_dir=raw_dir)
            col.ingest(con, ts, 200, body)
        ts += step
    con.commit()


def soll_snapshot(con, raw_dir, day, trips, fetched, archive=True):
    a = int(dt.datetime(day.year, day.month, day.day, tzinfo=c.TZ).timestamp())
    deps = [efa(t["soll"], None, t["train"], t["dirc"], status=None, line=t["line"]) for t in trips if a <= t["soll"] < a + 86400]
    body = json.dumps({"departureList": deps}).encode("utf-8")
    if archive:
        col.archive_raw(fetched, 200, body, kind="soll", day=day.isoformat(), raw_dir=raw_dir)
    col.store_soll_page(con, body, day, fetched)
    con.commit()


# ------------------------------------------------------------ Verkehrsmeldungen der AVG (ticker.py)

def _de(epoch):
    return dt.datetime.fromtimestamp(epoch, c.TZ).strftime("%d.%m.%Y %H:%M")


def notice(nid, vf, vt, subject, text="", trains=(), show_from=None, show_to=None):
    """trains: [(zugnr, von, "HH:MM", nach, "HH:MM")]. show_*: wann die Meldung auf der Seite steht."""
    return dict(id=str(nid), vf=int(vf), vt=int(vt), subject=subject, text=text, trains=list(trains),
                show_from=vf if show_from is None else show_from, show_to=vt if show_to is None else show_to)


def ticker_list_html(notices):
    blocks = "".join(
        f"""<div class="ix_kvv_ticker_list" validFrom='{n["vf"]}' validTo='{n["vt"]}' ontop="0">
 <span class="date">Von {_de(n["vf"])} Uhr bis {_de(n["vt"])} Uhr</span>
 <h3 class="ticker_subject"> {n["subject"]} </h3><p>{n["text"][:60]}</p>
 <p class="link"><a class="internal-link" href="/fahrplan/verkehrsmeldungen.html?tx_ixkvvticker_list%5Baction%5D=detail&amp;tx_ixkvvticker_list%5Bcontroller%5D=Ticker&amp;tx_ixkvvticker_list%5BdetailID%5D={n["id"]}">Detail</a></p>
</div>""" for n in notices)
    return (f'<html><body><nav>Menue</nav><div class="frame frame-type-ixkvvticker_list">{blocks}</div>'
            f'<!--TYPO3SEARCH_end--><script nonce="x{len(notices)}"></script></body></html>').encode("utf-8")


def ticker_detail_html(n):
    trains = "".join(f"<p>{z} {a} ({ta} Uhr) – {b} ({tb} Uhr)</p>" for z, a, ta, b, tb in n["trains"])
    return (f'<html><body><div class="frame frame-type-ixkvvticker_list"><div class="ix_kvv_ticker"><div class="ticker-detail">'
            f'<span class="date">Von {_de(n["vf"])} Uhr bis {_de(n["vt"])} Uhr</span><h2>{n["subject"]}</h2>'
            f'<p>{n["text"]}</p><p>&nbsp;</p>{trains}<p class="backlink"><a href="#">Zurück</a></p>'
            f'</div></div></div><!--TYPO3SEARCH_end--></body></html>').encode("utf-8")


def ticker_fetch(notices, clock):
    """Fake-fetch fuer ticker.poll: zeigt die Meldungen, die zum Zeitpunkt clock[0] auf der Seite stehen."""
    import ticker
    def fetch(url):
        vis = [n for n in notices if n["show_from"] <= clock[0] <= n["show_to"]]
        if url == ticker.LIST_URL:
            return 200, ticker_list_html(vis)
        for n in vis:
            if url == ticker.detail_url(n["id"]):
                return 200, ticker_detail_html(n)
        return 404, b"nicht gefunden"
    return fetch


def ticker_run(con, raw_dir, notices, t_start, t_end, step=900, state=None):
    """Meldungsseite wie der Ticker-Dienst abrufen (Livepfad inkl. Archiv unter raw_dir/ticker)."""
    import ticker
    state = {} if state is None else state
    clock = [int(t_start)]
    fetch = ticker_fetch(notices, clock)
    while clock[0] < t_end:
        ticker.poll(con, state, now=clock[0], fetch=fetch, rdir=os.path.join(raw_dir, "ticker"), pause=0)
        clock[0] += step
    return state
