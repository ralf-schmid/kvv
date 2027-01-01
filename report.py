#!/usr/bin/env python3
"""Wochenbericht: wertet die Beobachtungen aus und schreibt HTML + CSV (optional Mail).

Aufruf:
  python report.py                       # letzte 7 Tage bis heute 00:00
  python report.py --from 2026-12-16 --to 2027-01-03   # [from, to) lokale Tage
  python report.py --mail                # zusaetzlich per SMTP versenden (ENV SMTP_*)
"""
import argparse
import csv
import datetime as dt
import html
import json
import os
import smtplib
import ssl
import statistics
import time
from collections import Counter, defaultdict
from email.message import EmailMessage

import common as c
import ticker

CLASSIFY_VERSION = 6   # bei jeder Aenderung an classify/build erhoehen -> Gold-Layer rechnet neu (6: RE 45 zaehlt zur Linie RB45)
SCHWELLE = 4           # ab so vielen Minuten gilt eine Fahrt als verspaetet (Standard; die Weboberflaeche bietet auch 3 und 6)
MARGIN_SEC = 3 * 3600  # Polls vor/nach dem Zeitraum fuer die Lueckenpruefung an den Raendern
Z95 = 1.959964         # 95-%-Konfidenzniveau
MIN_TAGE = 5           # darunter laesst sich die Streuung zwischen den Tagen nicht sinnvoll schaetzen
GAP_SEC = 150          # Abstand zwischen zwei erfolgreichen Abrufen, ab dem eine Messluecke gilt
VANISH_SEC = 120       # Fahrt verschwindet >2 Min vor (Prognose-)Abfahrt aus der Liste
OFFSETS = [30, 15, 10, 5, 2]  # Minuten vor Soll-Abfahrt fuer die Prognose-Entwicklung
WINDOWS = [  # (Label, von_min, bis_min) in Minuten seit Mitternacht
    ("05:00-08:30 Morgen", 5 * 60, 8 * 60 + 30),
    ("11:30-14:30 Mittag", 11 * 60 + 30, 14 * 60 + 30),
    ("14:30-18:30 Nachmittag", 14 * 60 + 30, 18 * 60 + 30),
    ("18:30-24:00 Abend", 18 * 60 + 30, 24 * 60),
]
WD = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
CANC = ("Ausfall (gemeldet)", "verschwunden", "nie gelistet")


def window_of(epoch):
    d = dt.datetime.fromtimestamp(epoch, c.TZ)
    m = d.hour * 60 + d.minute
    for lab, a, b in WINDOWS:
        if a <= m < b:
            return lab
    return "00:00-05:00 / 08:30-11:30 Rest"


def load_ferien():
    p = os.path.join(c.DATA_DIR, "ferien.txt")
    out = []
    if os.path.exists(p):
        for ln in open(p, encoding="utf-8"):
            ln = ln.split("#")[0].strip()
            if ".." in ln:
                a, b = ln.split("..")
                out.append((dt.date.fromisoformat(a.strip()), dt.date.fromisoformat(b.strip())))
    return out


def is_school_day(d, ferien):
    if d.weekday() >= 5:
        return False
    return not any(a <= d <= b for a, b in ferien)


def percentile(vals, p):
    if not vals:
        return None
    s = sorted(vals)
    k = (len(s) - 1) * p
    f, cc = int(k), min(int(k) + 1, len(s) - 1)
    return s[f] + (s[cc] - s[f]) * (k - f)


def wilson(k, n, z=Z95):
    """Wilson-Konfidenzintervall fuer den Anteil k/n in Prozent: (unten, oben) oder None."""
    if not n:
        return None
    p = k / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / den
    return (100 * max(0.0, mid - half), 100 * min(1.0, mid + half))


def t95(df):
    """t-Quantil fuer 95 % (Cornish-Fisher-Reihe, ab 4 Freiheitsgraden auf 0,01 genau)."""
    z = Z95
    return (z + (z**3 + z) / (4 * df) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * df**2)
            + (3 * z**7 + 19 * z**5 + 17 * z**3 - 15 * z) / (384 * df**3))


def wilson_tage(days):
    """95-%-KI aus ganzen Tagen statt einzelnen Fahrten. days: Liste (Treffer, Fahrten) je Tag.

    Die Streuung zwischen den Tagen ergibt den Design-Effekt; Wilson rechnet dann mit entsprechend weniger
    Fahrten und dem t-Quantil der Tage. Nie schmaler als wilson(). None unter MIN_TAGE Tagen.
    """
    days = [(k, n) for k, n in days if n]
    m, n = len(days), sum(n for _, n in days)
    if m < MIN_TAGE:
        return None
    p = sum(k for k, _ in days) / n
    var = m / (m - 1) * sum((k - p * nd) ** 2 for k, nd in days) / n**2
    binom = p * (1 - p) / n
    n_eff = n / max(1.0, var / binom if binom else 1.0)
    return wilson(p * n_eff, n_eff, t95(m - 1))


def find_gaps(polls, t0, t1):
    """polls: Liste (ts, ok). Gibt Luecken [(von,bis)] zurueck, inkl. Rand und Fehl-Polls."""
    ok_ts = [ts for ts, ok in polls if ok]
    gaps = []
    prev = t0
    for ts in ok_ts:
        if ts - prev > GAP_SEC:
            gaps.append((prev, ts))
        prev = ts
    if t1 - prev > GAP_SEC:
        gaps.append((prev, t1))
    return gaps


def overlaps(gaps, a, b):
    return any(g0 < b and g1 > a for g0, g1 in gaps)


def classify(trip, obs, gaps):
    """Ergebnis-Dict je Fahrt. obs: Beobachtungen der Fahrt, nach ts sortiert.

    Massgeblich ist der letzte Stand: Eine Ausfallmeldung, die das System spaeter
    zuruecknimmt, zaehlt nicht als Ausfall. Ob der Collector lief, wird im Fenster
    vor der *prognostizierten* Abfahrt geprueft (bei Verspaetung liegt sie nach Soll).
    """
    soll = trip["soll"]
    r = dict(trip)
    r.update(state="", final_delay=None, cancel_lead_min=None, first_cancel_ts=None, esc={}, note="")
    if not obs:
        healthy = not overlaps(gaps, soll - 15 * 60, soll + 60)
        r["state"] = "nie gelistet" if healthy else "unklar (Messluecke)"
        r["note"] = "nur im Soll-Fahrplan; nie in der Echtzeitliste"
        return r
    last = obs[-1]
    if last["cancelled"]:
        i = len(obs) - 1
        while i > 0 and obs[i - 1]["cancelled"]:
            i -= 1
        r["state"] = "Ausfall (gemeldet)"
        r["first_cancel_ts"] = obs[i]["ts"]
        r["cancel_lead_min"] = round((soll - obs[i]["ts"]) / 60, 1)
        r["grund"] = next((o["grund"] for o in reversed(obs[i:]) if o.get("grund")), None)
    else:
        if any(o["cancelled"] for o in obs):
            r["note"] = "zwischenzeitlich als Ausfall gemeldet, Meldung zurueckgenommen; "
        dep = last["real"] or soll
        if last["ts"] >= dep - VANISH_SEC:
            if not last["has_rt"]:
                r["state"] = "ohne Echtzeit"
                r["note"] += "Prognose = Soll, keine Echtzeitdaten"
            else:
                r["state"] = "gefahren"
                r["final_delay"] = last["delay_min"] if last["delay_min"] is not None else 0
        else:
            healthy = not overlaps(gaps, dep - 15 * 60, dep + 60)
            r["state"] = "verschwunden" if healthy else "unklar (Messluecke)"
            r["note"] += f"zuletzt gesehen {round((dep - last['ts']) / 60, 1)} Min vor Abfahrt"
            r["last_seen_min_before"] = round((dep - last["ts"]) / 60, 1)
            r["last_hint"] = last.get("grund") if healthy else None
    r["note"] = r["note"].rstrip("; ")
    # Prognose-Entwicklung
    for off in OFFSETS:
        cand = [o for o in obs if o["ts"] <= soll - off * 60]
        if cand:
            o = cand[-1]
            r["esc"][off] = "X" if o["cancelled"] else o["delay_min"]
    r["n_obs"] = len(obs)
    return r


def agg_row(rows, ab=SCHWELLE):
    """Kennzahlen einer Auswahl; verspaetet = ab `ab` Minuten (Spiegel: agg in dashboard.html)."""
    n = len(rows)
    driven = [x for x in rows if x["state"] == "gefahren"]
    canc = [x for x in rows if x["state"] in CANC]
    unclear = [x for x in rows if x["state"].startswith("unklar") or x["state"] == "ohne Echtzeit"]
    reported = sum(1 for x in canc if x["state"] == "Ausfall (gemeldet)")
    base = n - len(unclear)
    d = [x["final_delay"] for x in driven if x["final_delay"] is not None]
    late = sum(1 for v in d if v >= ab)
    late6 = sum(1 for v in d if v >= 6)
    pct = lambda a, b: (100.0 * a / b) if b else None
    tage = defaultdict(lambda: [0, 0, 0, 0, 0])  # je Tag: gewertet, gefahren, Ausfall, verspaetet, >=6
    for x in driven + canc:
        v = x["final_delay"] if x["state"] == "gefahren" else None
        for i, hit in enumerate((True, x["state"] == "gefahren", x["state"] in CANC, v is not None and v >= ab, v is not None and v >= 6)):
            tage[x.get("day")][i] += hit
    ci_tage = lambda k, n: wilson_tage([(k(t), t[n]) for t in tage.values()])
    return dict(
        n=n, gewertet=base, gefahren=len(driven), ausfall=len(canc), ausfall_gemeldet=reported,
        unklar=len(unclear),
        ausfall_pct=pct(len(canc), base), ausfall_ci=wilson(len(canc), base),
        spaet=late, spaet_pct=pct(late, len(driven)), spaet_ci=wilson(late, len(driven)),
        ab6=late6, ab6_pct=pct(late6, len(driven)), ab6_ci=wilson(late6, len(driven)),
        avg=(statistics.mean(d) if d else None), p90=percentile(d, 0.9), max=(max(d) if d else None),
        problem_pct=pct(len(canc) + late, base), problem_ci=wilson(len(canc) + late, base),
        ausfall_ci_tage=ci_tage(lambda t: t[2], 0), spaet_ci_tage=ci_tage(lambda t: t[3], 1),
        ab6_ci_tage=ci_tage(lambda t: t[4], 1), problem_ci_tage=ci_tage(lambda t: t[2] + t[3], 0),
    )


def avg_row(rows):
    """Gemessene Ausfaelle der AVG gegen ihre Verkehrsmeldungen, Zuege der DB getrennt (Spiegel: avgAgg in dashboard.html)."""
    lv = lambda x: (x.get("avg") or {}).get("level")
    canc = [x for x in rows if x["state"] in CANC and lv(x) != "DB"]
    db = [x for x in rows if x["state"] in CANC and lv(x) == "DB"]
    hit = [x for x in canc if lv(x) in ("Zug", "Linie")]
    return dict(
        ausfall=len(canc), mit_meldung=len(hit), zug=sum(1 for x in hit if lv(x) == "Zug"),
        linie=sum(1 for x in hit if lv(x) == "Linie"), ohne=sum(1 for x in canc if lv(x) == "keine"),
        unbekannt=sum(1 for x in canc if lv(x) == "keine Daten"),
        nachher=sum(1 for x in hit if x["avg"]["lead_min"] < 0),
        kurz=sum(1 for x in hit if 0 <= x["avg"]["lead_min"] < 60),
        ursachen=dict(Counter(x["avg"]["cause"] for x in hit).most_common()),
        gefahren_trotz=sum(1 for x in rows if x["state"] == "gefahren" and lv(x) == "Zug"),
        db=len(db), db_gruende=dict(Counter(x["avg"].get("grund") or "kein Grund genannt" for x in db).most_common()),
    )


def avg_label(a):
    """Kurztext einer Zuordnung fuer Tabellen (gleich im Dashboard)."""
    if not a:
        return "Meldungslage unbekannt"
    if a["level"] == "DB":
        return f"DB: {a.get('grund') or 'keine Angabe'}"
    kvv = f" · KVV: {a['grund']}" if a.get("grund") else ""
    if a["level"] in ("keine", "keine Daten"):
        return ("keine Meldung" if a["level"] == "keine" else "Meldungslage unbekannt") + kvv
    lead = a["lead_min"]
    dur = lambda m: f"{round(m / 60)} Std." if m >= 120 else f"{m} Min"
    when = (f"{'≥' if a.get('lead_ge') else ''}{dur(lead)} vorher" if lead >= 0 else f"{dur(-lead)} nach Abfahrt")
    return f"{a['cause']} · {'Zugnummer' if a['level'] == 'Zug' else 'nur Linie'} · {when}{kvv}"


def fmt(v, nd=1, suffix=""):
    if v is None:
        return "–"
    return f"{v:.{nd}f}".replace(".", ",") + suffix


def fmt_ci(ci):
    return "–" if ci is None else f"{fmt(ci[0])}–{fmt(ci[1])} %"


def tbl(headers, rows, cls=""):
    h = "".join(f"<th>{html.escape(str(x))}</th>" for x in headers)
    b = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in r) + "</tr>" for r in rows
    )
    return f'<table class="{cls}"><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>'


def agg_table(groups, label_name):
    hdr = [label_name, "Fahrten", "gewertet", "Ausfall", "davon gemeldet", "Ausfall %", "95-%-KI", f"≥{SCHWELLE} Min", f"≥{SCHWELLE} Min %",
           "95-%-KI", "≥6 Min", "≥6 Min %", "Ø Verspät. (Min)", "P90", "Max", "unklar"]
    rows = []
    for k, rr in groups:
        a = agg_row(rr)
        rows.append([k, a["n"], a["gewertet"], a["ausfall"], a["ausfall_gemeldet"], fmt(a["ausfall_pct"], 1, " %"), fmt_ci(a["ausfall_ci"]),
                     a["spaet"], fmt(a["spaet_pct"], 1, " %"), fmt_ci(a["spaet_ci"]), a["ab6"], fmt(a["ab6_pct"], 1, " %"), fmt(a["avg"]),
                     fmt(a["p90"], 0), fmt(a["max"], 0), a["unklar"]])
    return tbl(hdr, rows)


def ts_str(ts):
    return dt.datetime.fromtimestamp(ts, c.TZ).strftime("%d.%m. %H:%M")


def match_unkeyed(soll, obs):
    """Soll-Fahrten ohne Beobachtung mit Echtzeit-Fahrten gleicher Soll-Zeit, Richtung und Linie verbinden.

    Schutz gegen abweichende Trip-Keys (z. B. Zugnummer fehlt in einer der beiden Abfragen):
    sonst entstuende ein falsches "nie gelistet" plus eine doppelte Fahrt. Nur eindeutige Treffer.
    Aendert soll/obs in place, gibt die Zahl der Zuordnungen zurueck.
    """
    norm = lambda t: ((t["line"] or "").replace(" ", ""), t["dirc"], t["soll"])
    extra = defaultdict(list)
    for k, t in soll.items():
        if t.get("extra_not_in_soll"):
            extra[norm(t)].append(k)
    n = 0
    for k, t in list(soll.items()):
        if t.get("extra_not_in_soll") or k in obs:
            continue
        cand = extra.get(norm(t), [])
        if len(cand) == 1:
            obs[k] = obs.pop(cand[0])
            t["train_num"] = t.get("train_num") or soll[cand[0]]["train_num"]
            del soll[cand[0]]
            cand.clear()
            n += 1
    return n


def day_start(d):
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=c.TZ).timestamp())


def build(con, d0, d1, school_only=False, now=None):
    """Klassifiziert alle Fahrten mit Soll in [d0, d1). Ergebnis haengt nur von DB-Inhalt und now ab."""
    now = int(time.time()) if now is None else now
    t0, t1 = day_start(d0), day_start(d1)
    mots = tuple(c.RAIL_MOT)
    q = ",".join("?" * len(mots))
    # Nur abgeschlossene Fahrten werten (5 Min Puffer), sonst wuerden kuenftige Fahrten als "nie gelistet" zaehlen
    t1 = max(t0, min(t1, now - 300))
    soll = {r[0]: dict(trip_key=r[0], soll=r[1], line=r[2], direction=r[3], dirc=r[4], train_num=r[5], mot=r[6])
            for r in con.execute(
                f"SELECT trip_key,soll,line,direction,dirc,train_num,mot FROM soll WHERE soll>=? AND soll<? AND mot IN ({q})",
                (t0, t1) + mots)}
    obs = defaultdict(list)
    cols = "trip_key,ts,soll,real,delay_min,status,cancelled,line,direction,dirc,train_num,platform,mot,has_rt,grund"
    for r in con.execute(f"SELECT {cols} FROM obs WHERE soll>=? AND soll<? ORDER BY ts", (t0, t1)):
        o = dict(zip(cols.split(","), r))
        obs[o["trip_key"]].append(o)
        if o["trip_key"] not in soll:
            soll[o["trip_key"]] = dict(trip_key=o["trip_key"], soll=o["soll"], line=o["line"],
                                       direction=o["direction"], dirc=o["dirc"], train_num=o["train_num"],
                                       mot=o["mot"], extra_not_in_soll=True)
    merged = match_unkeyed(soll, obs)
    days = []
    d = d0
    while day_start(d) < t1:
        days.append(d)
        d += dt.timedelta(days=1)
    soll_days = {dt.datetime.fromtimestamp(t, c.TZ).date() for t, in con.execute(
        "SELECT soll FROM soll WHERE soll>=? AND soll<?", (t0, t1))}
    no_soll_days = [d for d in days if d not in soll_days]
    # Luecken mit Rand bestimmen: eine Luecke ueber Mitternacht/Wochengrenze muss fuer Fahrten
    # kurz nach t0 bzw. verspaetete Fahrten kurz vor t1 sichtbar sein (Tages- == Wochenergebnis).
    p0, p1 = t0 - MARGIN_SEC, max(t0, min(t1 + MARGIN_SEC, now))
    polls = [(r[0], r[1]) for r in con.execute("SELECT ts,ok FROM polls WHERE ts>=? AND ts<? ORDER BY ts", (p0, p1))]
    all_gaps = find_gaps(polls, p0, p1)
    gaps = [(max(a, t0), min(b, t1)) for a, b in all_gaps if a < t1 and b > t0]
    coverage = 100 - 100.0 * sum(b - a for a, b in gaps) / (t1 - t0) if t1 > t0 else None
    res = [classify(t, obs.get(k, []), all_gaps) for k, t in sorted(soll.items(), key=lambda kv: kv[1]["soll"])]
    ferien = load_ferien()
    for r in res:
        day = dt.datetime.fromtimestamp(r["soll"], c.TZ).date()
        r["day"] = day
        r["school"] = is_school_day(day, ferien)
        r["window"] = window_of(r["soll"])
        r["richtung"] = c.richtung_label(r["dirc"])
        r["linie"] = c.linie(r["line"])
    ticker.annotate(con, res, t0, t1)
    if school_only:
        res = [r for r in res if r["school"]]
    notices = con.execute(
        "SELECT subject,subtitle,first_seen,last_seen FROM notices WHERE last_seen>=? AND first_seen<? ORDER BY first_seen",
        (t0, t1)).fetchall()
    statuses = con.execute("SELECT status,n,example FROM status_seen ORDER BY n DESC").fetchall()
    lines = sorted({r["linie"] for r in res if r["linie"]})
    avg_notices = ticker.notices_for(con, t0, t1, lines)
    tp = con.execute("SELECT COUNT(*), SUM(ok) FROM ticker_polls WHERE kind='list' AND ts>=? AND ts<?", (t0, t1)).fetchone()
    return dict(t0=t0, t1=t1, res=res, gaps=gaps, coverage=coverage, polls=polls, notices=notices, statuses=statuses, ferien=ferien,
                merged=merged, no_soll_days=no_soll_days, avg_notices=avg_notices,
                ticker_polls=dict(n=tp[0] or 0, ok=tp[1] or 0))


def write_outputs(data, d0, d1, outdir):
    res, gaps = data["res"], data["gaps"]
    os.makedirs(outdir, exist_ok=True)
    tag = f"{d0.isoformat()}_{d1.isoformat()}"
    # CSV
    csv_path = os.path.join(outdir, f"fahrten_{tag}.csv")
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["Datum", "Wochentag", "Soll", "Linie", "Zugnr", "Richtung", "Ziel", "Ergebnis",
                    "Verspaetung_Min", "Ausfall_Vorlauf_Min", "Prognose_T-30", "T-15", "T-10", "T-5", "T-2",
                    "Schultag", "Hinweis", "AVG_Meldung_ID", "AVG_Bezug", "AVG_Ursache", "AVG_Vorlauf_Min", "KVV_Grund"])
        for r in res:
            w.writerow([r["day"].isoformat(), WD[r["day"].weekday()], dt.datetime.fromtimestamp(r["soll"], c.TZ).strftime("%H:%M"),
                        r["linie"], r["train_num"], r["richtung"], r["direction"], r["state"],
                        "" if r["final_delay"] is None else r["final_delay"],
                        "" if r["cancel_lead_min"] is None else str(r["cancel_lead_min"]).replace(".", ","),
                        *[r["esc"].get(o, "") for o in OFFSETS], "ja" if r["school"] else "nein", r["note"],
                        r["avg"].get("id", ""), r["avg"]["level"], r["avg"].get("cause", ""),
                        "" if "lead_min" not in r["avg"] else ("≥" if r["avg"]["lead_ge"] else "") + str(r["avg"]["lead_min"]),
                        r["avg"].get("grund") or ""])
    # Aggregationen
    def groups_by(keyfn, rows=res, order=None):
        g = defaultdict(list)
        for r in rows:
            g[keyfn(r)].append(r)
        keys = order or sorted(g)
        return [(k, g[k]) for k in keys if k in g]

    overall = agg_row(res)
    school_rows = [r for r in res if r["school"]]
    parts = []
    parts.append(f"<h1>Pünktlichkeit der Bahn in Jöhlingen</h1><p class='sub'>Zeitraum {d0.strftime('%d.%m.%Y')} bis {(d1 - dt.timedelta(days=1)).strftime('%d.%m.%Y')} · Haltestelle Jöhlingen (KVV-ID {c.STOP_ID}) · Quelle: KVV-Fahrplanauskunft (EFA), Abruf alle 30–60 Sekunden</p>")
    gap_total = sum(b - a for a, b in gaps)
    def kis(k):
        t = overall[f"{k}_ci_tage"]
        return "95-%-KI " + fmt_ci(overall[f"{k}_ci"]) + (f"<br>nach Tagen {fmt_ci(t)}" if t else "")
    parts.append("<div class='kpis'>" + "".join(
        f"<div class='kpi'><div class='v'>{v}</div><div class='l'>{l}</div><div class='ci'>{ci}</div></div>" for v, l, ci in [
            (overall["n"], "Soll-Fahrten (Schiene)", ""),
            (fmt(overall["ausfall_pct"], 1, " %"), "Ausfallquote", kis("ausfall")),
            (fmt(overall["spaet_pct"], 1, " %"), f"gefahren mit ≥{SCHWELLE} Min Verspätung", kis("spaet")),
            (fmt(overall["ab6_pct"], 1, " %"), "gefahren mit ≥6 Min Verspätung", kis("ab6")),
            (fmt(overall["problem_pct"], 1, " %"), f"Ausfall oder ≥{SCHWELLE} Min", kis("problem")),
            (fmt(data["coverage"], 1, " %"), "Messabdeckung", "")]) + "</div>")
    parts.append("<h2>1. Gesamt</h2>" + agg_table([("Alle Tage", res), ("Nur Schultage (Mo–Fr, ohne Ferien)", school_rows)], "Auswahl"))
    parts.append("<p>Ausfall oder Verspätung je nach Maßstab: " + ", ".join(
        f"ab {m} Min {fmt(agg_row(res, m)['problem_pct'], 1, ' %')}" for m in (3, 4, 6)) + " der gewerteten Fahrten.</p>")
    parts.append("<h2>2. Nach Linie und Richtung</h2>" + agg_table(groups_by(lambda r: f"{r['linie']} · {r['richtung']}"), "Linie · Richtung"))
    parts.append("<h2>3. Nach Tageszeit (nur Schultage)</h2>" + agg_table(
        groups_by(lambda r: f"{r['window']} · {r['richtung']}", school_rows), "Zeitfenster · Richtung"))
    parts.append("<h2>4. Nach Tag</h2>" + agg_table(
        [(f"{WD[k.weekday()]} {k.strftime('%d.%m.')}", v) for k, v in groups_by(lambda r: r["day"])], "Tag"))

    # Kurzfristige Verschlechterung
    esc_rows = []
    worse = 0
    comparable = 0
    for r in res:
        if r["state"] == "gefahren" and isinstance(r["esc"].get(10), int):
            comparable += 1
            if r["final_delay"] - r["esc"][10] >= 2:
                worse += 1
                esc_rows.append(r)
    late_canc = [r for r in res if r["state"] == "Ausfall (gemeldet)"]
    leads = [r["cancel_lead_min"] for r in late_canc if r["cancel_lead_min"] is not None]
    parts.append("<h2>5. Kurzfristige Änderungen (Fahrgast kann nicht reagieren)</h2>")
    parts.append(f"<p>Bei <b>{worse}</b> von {comparable} vergleichbaren Fahrten stieg die Verspätung in den letzten 10 Minuten vor Abfahrt um mindestens 2 Minuten gegenüber der Prognose zehn Minuten vorher.</p>")
    if leads:
        parts.append(f"<p>Gemeldete Ausfälle: <b>{len(leads)}</b>. Vorlauf der Ausfallmeldung vor der Soll-Abfahrt: Median {fmt(statistics.median(leads),0)} Min, Minimum {fmt(min(leads),0)} Min; <b>{sum(1 for v in leads if v < 15)}</b> Ausfälle wurden weniger als 15 Minuten vorher gemeldet, <b>{sum(1 for v in leads if v < 5)}</b> weniger als 5 Minuten vorher.</p>")
    esc_rows.sort(key=lambda r: -(r["final_delay"] - r["esc"][10]))
    parts.append(tbl(["Datum", "Soll", "Linie", "Richtung", "Prognose T-30", "T-15", "T-10", "T-5", "T-2", "endgültig"],
                     [[ts_str(r["soll"])[:6], ts_str(r["soll"])[7:], r["linie"], r["richtung"],
                       *[r["esc"].get(o, "–") for o in OFFSETS], f"{r['final_delay']} Min"] for r in esc_rows[:15]]))

    # Ausfaelle
    bad = [r for r in res if r["state"] in ("Ausfall (gemeldet)", "verschwunden", "nie gelistet")]
    parts.append("<h2>6. Ausfälle im Detail</h2>")
    parts.append(tbl(["Datum", "Soll", "Linie", "Zugnr", "Richtung", "Ziel", "Erkennung", "Ausfallmeldung vor Abfahrt",
                      "Meldung der AVG / Grund laut KVV", "Schultag"],
                     [[ts_str(r["soll"])[:6], ts_str(r["soll"])[7:], r["linie"], r["train_num"] or "", r["richtung"], r["direction"],
                       r["state"], ("–" if r["cancel_lead_min"] is None else f"{fmt(r['cancel_lead_min'],0)} Min"),
                       avg_label(r["avg"]), "ja" if r["school"] else "nein"] for r in bad]) if bad else "<p>Keine.</p>")
    # Top Verspaetungen
    top = sorted([r for r in res if r["state"] == "gefahren" and r["final_delay"]], key=lambda r: -r["final_delay"])[:20]
    parts.append("<h2>7. Die 20 größten Verspätungen</h2>" + tbl(
        ["Datum", "Soll", "Linie", "Richtung", "Verspätung", "Schultag"],
        [[ts_str(r["soll"])[:6], ts_str(r["soll"])[7:], r["linie"], r["richtung"], f"{r['final_delay']} Min",
          "ja" if r["school"] else "nein"] for r in top]))
    # Verkehrsmeldungen der AVG
    av = avg_row(res)
    parts.append("<h2>8. Verkehrsmeldungen der AVG</h2>")
    parts.append(f"<p>Von <b>{av['ausfall']}</b> gemessenen Ausfällen der AVG (S4) ließ sich bei <b>{av['mit_meldung']}</b> eine Verkehrsmeldung der AVG zuordnen "
                 f"({av['zug']} über die Zugnummer, {av['linie']} nur über die Linie). Bei <b>{av['ohne']}</b> Ausfällen gab es keine Meldung, obwohl die Meldungsseite "
                 f"in der Stunde um die Abfahrt abgerufen wurde. Bei {av['unbekannt']} ist die Meldungslage unbekannt (Seite nicht abgerufen, z. B. vor Beginn der Archivierung). "
                 f"{av['nachher']} Meldungen erschienen erst nach der Abfahrt, {av['kurz']} weniger als eine Stunde vorher.</p>")
    if av["ursachen"]:
        parts.append(tbl(["Ursache laut AVG", "Ausfälle"], [[k, v] for k, v in av["ursachen"].items()]))
    if av["db"]:
        parts.append(f"<p><b>Züge der DB (RB 45): {av['db']} Ausfälle.</b> Sie werden nicht mit den Meldungen der AVG abgeglichen. "
                     "Der Grund ist der Hinweis der KVV-Fahrplanauskunft zum ausgefallenen Zug, im Wortlaut.</p>")
        parts.append(tbl(["Grund laut Fahrplanauskunft (DB-Züge)", "Ausfälle"], [[k, v] for k, v in av["db_gruende"].items()]))
    if av["gefahren_trotz"]:
        one = av["gefahren_trotz"] == 1
        parts.append(f"<p class='small'>{av['gefahren_trotz']} {'Fahrt stand' if one else 'Fahrten standen'} in einer Ausfallmeldung der AVG, "
                     f"{'wurde' if one else 'wurden'} in Jöhlingen aber bedient "
                     f"(Teilausfall auf einem anderen Abschnitt oder Meldung überholt). {'Sie zählt' if one else 'Sie zählen'} als gefahren.</p>")
    if data.get("avg_notices"):
        parts.append(tbl(["gültig von", "bis", "Meldung", "Ursache laut AVG", "erstmals erfasst"],
                         [[ts_str(n["vf"]), ts_str(n["vt"]), n["subject"], n["cause"], ts_str(n["first"])] for n in data["avg_notices"]]))
    # Betriebliche Hinweise
    sec = 8
    if data["notices"]:
        sec += 1
        parts.append(f"<h2>{sec}. Hinweise in der Fahrplanauskunft</h2><p>Baustellen und angekündigte Einschränkungen sind kein Messfehler, aber für die Einordnung wichtig.</p>")
        seen = set()
        rows = []
        for subj, sub, f, l in data["notices"]:
            if (subj, sub) in seen:
                continue
            seen.add((subj, sub))
            rows.append([subj or "", sub or "", ts_str(f), ts_str(l)])
        parts.append(tbl(["Betrifft", "Meldung", "erstmals gesehen", "zuletzt gesehen"], rows))
    # Messluecken
    parts.append(f"<h2>{sec + 1}. Datenqualität</h2>")
    tp = data.get("ticker_polls") or dict(n=0, ok=0)
    parts.append(f"<p>Verkehrsmeldungen der AVG: {tp['ok']} von {tp['n']} Abrufen der Meldungsseite erfolgreich (Ziel: alle 15 Minuten).</p>")
    rp = data.get("replay")
    if rp:
        if rp["ok"]:
            parts.append(f"<p><b>Nachrechnung aus Rohdaten:</b> Datenbank aus {rp['polls']} archivierten Abrufen neu aufgebaut, alle {rp['trips']} Fahrten identisch klassifiziert, Messlücken identisch.</p>")
        else:
            parts.append(f"<p><b>Nachrechnung aus Rohdaten: Abweichungen.</b> {rp['n_diffs']} Fahrten anders klassifiziert, Messlücken {'gleich' if rp['gaps_equal'] else 'verschieden'}"
                         + (f", Rohdaten fehlen für {', '.join(rp['missing_raw'])}" if rp["missing_raw"] else "") + ". Bericht vor Weitergabe prüfen.</p>")
        if rp.get("soll_from_db"):
            parts.append(f"<p class='small'>Für {', '.join(rp['soll_from_db'])} liegt der Soll-Fahrplan nicht als Rohdaten vor (vor Einführung der Soll-Archivierung); er wurde für die Nachrechnung aus der Datenbank übernommen.</p>")
    if data.get("no_soll_days"):
        parts.append("<p><b>Ohne Soll-Fahrplan:</b> " + ", ".join(f"{WD[d.weekday()]} {d.strftime('%d.%m.')}" for d in data["no_soll_days"])
                     + " – an diesen Tagen fehlt der Abgleich mit dem Fahrplan; Fahrten, die nie in der Echtzeitliste standen, sind dort nicht erfasst. Die Ausfallzahl ist für diese Tage eine Untergrenze.</p>")
    if data.get("merged"):
        parts.append(f"<p>Zuordnung ohne Zugnummer: {data['merged']} Fahrt(en) wurden über Soll-Zeit, Linie und Richtung statt über die Zugnummer zugeordnet.</p>")
    if gaps:
        parts.append(f"<p>{len(gaps)} Messlücken (>{GAP_SEC} s ohne erfolgreichen Abruf), zusammen {fmt(gap_total/60,0)} Min. Fahrten, deren Abfahrtsfenster in eine Lücke fällt, werden als <i>unklar</i> geführt und nicht als Ausfall gezählt.</p>")
        parts.append(tbl(["von", "bis", "Dauer"], [[ts_str(a), ts_str(b), f"{fmt((b-a)/60,0)} Min"] for a, b in gaps[:50]]))
    else:
        parts.append("<p>Keine Messlücken im Zeitraum.</p>")
    parts.append("<h2>Methodik und Grenzen</h2><ul>"
                 "<li>Erfasst werden alle Schienenfahrten, die laut Fahrplan in Jöhlingen halten (S4, RB 45). Busse sind nicht enthalten. Jöhlingen West liegt rund 500 m entfernt auf gerader Strecke und wird nicht separat erfasst.</li>"
                 "<li>Die Verspätung ist die <b>letzte Echtzeit-Prognose</b> des KVV-Systems kurz vor der Abfahrt, nicht eine gemessene Ist-Abfahrt. Abweichungen von wenigen Minuten sind möglich.</li>"
                 "<li><b>Ausfall (gemeldet)</b>: Das System kennzeichnet die Fahrt oder ihren Halt in Jöhlingen als ausgefallen (auf anderen Abschnitten kann der Zug gefahren sein). <b>verschwunden</b>: Die Fahrt war in der Echtzeitliste und verschwand mehr als 2 Minuten vor ihrer Abfahrt ohne Ausfallkennzeichnung, obwohl der Abruf in den 15 Minuten vor der prognostizierten Abfahrt lückenlos lief. <b>nie gelistet</b>: Fahrt steht im Soll-Fahrplan, war aber nie in der Echtzeitliste. Die beiden letzten Kategorien sind sehr wahrscheinlich Ausfälle, aber nicht ausdrücklich bestätigt; die Spalte „davon gemeldet“ zeigt die vom System bestätigten Ausfälle getrennt.</li>"
                 "<li>Maßgeblich ist der letzte Stand vor der Abfahrt: Nimmt das System eine Ausfallmeldung zurück und die Fahrt findet statt, zählt sie als gefahren. Der Meldevorlauf eines Ausfalls zählt ab der Meldung, die bis zur Abfahrt bestehen blieb.</li>"
                 "<li><b>95-%-KI</b>: Wilson-Konfidenzintervall der Quote. Es unterstellt unabhängige Fahrten. Störungen treffen aber oft mehrere Fahrten eines Tages gemeinsam; die tatsächliche Unsicherheit ist dann größer als das Intervall. Ab 5 Messtagen steht deshalb bei den Kennzahlen oben ein zweites, vorsichtigeres Intervall („nach Tagen“): Es rechnet mit der Streuung zwischen den Tagen (Design-Effekt, t-Verteilung) und ist nie schmaler als das erste. Bei wenigen Fahrten sind die Intervalle entsprechend breit.</li>"
                 "<li><b>Verkehrsmeldungen der AVG</b> (avg.info) werden alle 15 Minuten archiviert und den Fahrten über Zugnummer und Gültigkeitszeitraum (±3 Std.) zugeordnet, sonst über die Linie (nur Meldungen bis 30 Std. Gültigkeit). Die Meldung ändert nie die Einstufung einer Fahrt. Die <b>Ursache</b> ist die Angabe der AVG, per Stichwort in Gruppen eingeteilt; der Originaltext liegt vor. Eine Meldung zu einer Zugnummer kann einen Teilausfall auf einem anderen Abschnitt betreffen. Der Vorlauf zählt ab dem ersten Abruf, der die Meldung enthielt (bis zu 15 Min später als veröffentlicht); „≥“ heißt, die Meldung bestand schon vor Beginn der Archivierung.</li>"
                 "<li><b>Züge der DB</b> (RB 45) sind davon getrennt: Die AVG betreibt sie nicht, eine fehlende AVG-Meldung sagt dort nichts aus. Als Grund steht der letzte Hinweis, den die KVV-Fahrplanauskunft zum ausgefallenen Zug nennt, unverändert im Wortlaut. Verschwundene und nie gelistete Fahrten haben keinen solchen Hinweis.</li>"
                 "<li><b>Hinweis des KVV bei der S4:</b> Nennt die Fahrplanauskunft zu einem ausgefallenen Zug selbst einen Grund, steht er im Wortlaut als „KVV: …“ neben der Meldung der AVG. Bei verschwundenen Zügen ist es der letzte Hinweis vor dem Verschwinden: Er beschreibt die Störung davor und belegt nicht die Ursache des Ausfalls. Beide Angaben können sich widersprechen, vor allem wenn die AVG-Meldung nur über die Linie zugeordnet ist.</li>"
                 "<li>Als <b>verspätet</b> zählt eine Fahrt ab 4 Min, pünktlich ist sie also bis 3:59 Min. So messen laut NVBW-Qualitätsbericht (2. Halbjahr 2024) die meisten Verkehrsverträge im Nahverkehr Baden-Württembergs. Für die Linien in Jöhlingen nennt der Bericht den Wert nicht ausdrücklich, und er misst die Ankunft, hier zählt die prognostizierte Abfahrt. Die Deutsche Bahn wertet erst ab 6 Min als verspätet. Berichte vor dem 23.12.2026 rechneten mit 3 Min. Die Prognose liegt minutengenau vor.</li>"
                 "<li><b>RB45:</b> Der frühere RE 45 heißt seit dem Fahrplanwechsel am 13.12.2026 RB 45. Die Fahrplanauskunft führt einzelne Züge weiter als „RE 45“; hier zählen beide als RB45. In den Rohdaten steht der Name unverändert.</li>"
                 "<li>Rohdaten jedes Abrufs (komprimiert) liegen für Nachprüfungen vor. Jede Fahrt steht einzeln in der beigefügten CSV-Datei.</li></ul>")
    if data["statuses"]:
        parts.append("<p class='small'>Beobachtete Status-Werte: " + ", ".join(f"{html.escape(str(s))} ({n})" for s, n, _ in data["statuses"]) + "</p>")
    css = ("body{font-family:system-ui,Segoe UI,Arial,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#1c2330}"
           "h1{font-size:26px;margin-bottom:2px}h2{font-size:18px;margin:28px 0 8px;border-bottom:1px solid #d5d9e0;padding-bottom:4px}"
           ".sub{color:#5a6475;margin-top:0}.kpis{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}"
           ".kpi{flex:1 1 150px;border:1px solid #d5d9e0;border-radius:8px;padding:10px 12px}.kpi .v{font-size:24px;font-weight:650}"
           ".kpi .l{font-size:12px;color:#5a6475}.kpi .ci{font-size:11px;color:#5a6475;font-variant-numeric:tabular-nums}table{border-collapse:collapse;width:100%;font-size:13px;margin:8px 0}"
           "th,td{border:1px solid #d5d9e0;padding:4px 7px;text-align:left}th{background:#f3f5f8}.small{font-size:12px;color:#5a6475}"
           "@media print{body{margin:0;max-width:none}}")
    doc = f"<!doctype html><html lang='de'><head><meta charset='utf-8'><title>Pünktlichkeit Jöhlingen {tag}</title><style>{css}</style></head><body>{''.join(parts)}</body></html>"
    html_path = os.path.join(outdir, f"bericht_{tag}.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(doc)
    summary = dict(zeitraum=[d0.isoformat(), d1.isoformat()], gesamt=overall)
    with open(os.path.join(outdir, f"summary_{tag}.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=1, ensure_ascii=False, default=str)
    return html_path, csv_path, overall


def send_mail(html_path, csv_path, subject):
    host = os.environ["SMTP_HOST"]
    msg = EmailMessage()
    msg["From"] = os.environ["MAIL_FROM"]
    msg["To"] = os.environ["MAIL_TO"]
    msg["Subject"] = subject
    msg.set_content("Anbei der wöchentliche Bericht zur Pünktlichkeit der Bahn in Jöhlingen (HTML-Bericht und Einzelfahrten als CSV).")
    for p, mt in ((html_path, "html"), (csv_path, "csv")):
        with open(p, "rb") as f:
            msg.add_attachment(f.read(), maintype="text", subtype=mt, filename=os.path.basename(p))
    with smtplib.SMTP(host, int(os.environ.get("SMTP_PORT", "587"))) as s:
        s.starttls(context=ssl.create_default_context())  # ohne context prueft Python das Zertifikat nicht
        if os.environ.get("SMTP_USER"):
            s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASS"])
        s.send_message(msg)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="d0")
    ap.add_argument("--to", dest="d1")
    ap.add_argument("--mail", action="store_true")
    ap.add_argument("--verify", action="store_true", help="Bericht aus den Rohdaten nachrechnen (replay.py)")
    a = ap.parse_args()
    today = dt.datetime.now(c.TZ).date()
    d1 = dt.date.fromisoformat(a.d1) if a.d1 else today
    d0 = dt.date.fromisoformat(a.d0) if a.d0 else d1 - dt.timedelta(days=7)
    con = c.connect()
    now = int(time.time())
    data = build(con, d0, d1, now=now)
    if a.verify:
        import replay
        data["replay"] = replay.verify(con, d0, d1, now=now)
        print("Replay:", "identisch" if data["replay"]["ok"] else f"ABWEICHUNG {data['replay']}")
    h, cs, overall = write_outputs(data, d0, d1, os.path.join(c.DATA_DIR, "reports"))
    print(f"Bericht: {h}\nCSV: {cs}\nGesamt: {overall}")
    if a.mail and data.get("replay") and not data["replay"]["ok"]:
        print("Kein Mailversand: Nachrechnung aus Rohdaten weicht ab.")
        return 2
    if a.mail:
        send_mail(h, cs, f"Pünktlichkeit Bahn Jöhlingen {d0:%d.%m.}–{(d1 - dt.timedelta(days=1)):%d.%m.%Y}")


if __name__ == "__main__":
    raise SystemExit(main())
