#!/usr/bin/env python3
"""Erzeugt grafana/kvv-dashboard.json (Import in Grafana: Dashboards -> New -> Import).

Datenquelle: InfluxDB (Flux), Bucket "kvv", befuellt von metrics.py. Quoten werden aus Summen der
Zaehler gerechnet (nicht als Mittel von Tagesquoten), wie report.agg_row ueber einen Zeitraum.
"""
import json
import os

DS = {"type": "influxdb", "uid": "${ds}"}
HEAD = 'import "timezone"\noption location = timezone.location(name: "Europe/Berlin")\n'
SRC = 'from(bucket: "${bucket}")\n  |> range(start: v.timeRangeStart, stop: v.timeRangeStop)\n'
TAG = '  |> filter(fn: (r) => r._measurement == "kvv_tag" and r.richtung == "${richtung}")\n'
BLUE = ["#84b9f3", "#257de0", "#0e3d7e"]  # wie das Dashboard: 4-5 Min, >=6 Min, Ausfall
_id = [0]


def nid():
    _id[0] += 1
    return _id[0]


def fields(*names):
    return "  |> filter(fn: (r) => " + " or ".join(f'r._field == "{n}"' for n in names) + ")\n"


def target(query, ref="A"):
    imports = [ln for ln in query.splitlines() if ln.startswith("import ")]
    body = "\n".join(ln for ln in query.splitlines() if not ln.startswith("import ")) + "\n"
    return {"datasource": DS, "query": "".join(i + "\n" for i in imports) + HEAD + body, "refId": ref}


def ratio_stat(title, num, den, desc, unit="percent", factor=100.0, decimals=1, thresholds=None):
    q = (SRC + TAG + fields(num, den) + "  |> map(fn: (r) => ({r with _value: float(v: r._value)}))\n"
         "  |> sum()\n  |> group(columns: [\"_measurement\"])\n"
         f'  |> pivot(rowKey: ["_measurement"], columnKey: ["_field"], valueColumn: "_value")\n'
         f"  |> filter(fn: (r) => r.{den} > 0.0)\n"
         f'  |> map(fn: (r) => ({{_time: now(), "{title}": {factor} * float(v: r.{num}) / float(v: r.{den})}}))\n')
    return stat(title, [target(q)], desc, unit, decimals, thresholds)


def sum_stat(title, query_filter, desc, unit="none"):
    q = SRC + query_filter + '  |> sum()\n  |> group()\n  |> sum()\n  |> map(fn: (r) => ({_time: now(), _value: r._value}))\n'
    return stat(title, [target(q)], desc, unit, 0)


def stat(title, targets, desc, unit="percent", decimals=1, thresholds=None):
    steps = thresholds or [{"color": "text", "value": None}]
    return {"type": "stat", "title": title, "description": desc, "datasource": DS, "targets": targets,
            "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "color": {"mode": "thresholds"},
                                         "thresholds": {"mode": "absolute", "steps": steps}}, "overrides": []},
            "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                        "colorMode": "value", "graphMode": "none", "textMode": "value", "justifyMode": "center",
                        "orientation": "auto", "wideLayout": True, "showPercentChange": False}}


def bars_ts(title, targets, desc, unit="percent", stacked=True, overrides=None, decimals=1, interval="1d"):
    return {"type": "timeseries", "title": title, "description": desc, "datasource": DS, "targets": targets,
            "interval": interval,
            "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "min": 0,
                                         "custom": {"drawStyle": "bars", "fillOpacity": 85, "lineWidth": 0,
                                                    "barAlignment": 1, "barWidthFactor": 0.8,  # rechts vom Zeitstempel (Tagesbeginn)
                                                    "stacking": {"mode": "normal" if stacked else "none", "group": "A"},
                                                    "showPoints": "never", "spanNulls": False}},
                            "overrides": overrides or []},
            "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                        "tooltip": {"mode": "multi", "sort": "none"}}}


def color(name, c):
    return {"matcher": {"id": "byName", "options": name},
            "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}


def barchart(title, query, xfield, desc, unit="percent", decimals=1, horizontal=False, overrides=None):
    return {"type": "barchart", "title": title, "description": desc, "datasource": DS, "targets": [target(query)],
            "fieldConfig": {"defaults": {"unit": unit, "decimals": decimals, "min": 0,
                                         "color": {"mode": "fixed", "fixedColor": BLUE[1]},
                                         "custom": {"fillOpacity": 85, "lineWidth": 0}},
                            # Beschriftung ist Text: sonst haengt Grafana an die Stunde "7" die Einheit ("7%")
                            "overrides": (overrides or []) + [{"matcher": {"id": "byName", "options": xfield},
                                                               "properties": [{"id": "unit", "value": "string"}]}]},
            "options": {"xField": xfield, "orientation": "horizontal" if horizontal else "vertical",
                        "showValue": "never", "barWidth": 0.8, "groupWidth": 0.7, "stacking": "none",
                        "legend": {"showLegend": False, "displayMode": "list", "placement": "bottom"},
                        "tooltip": {"mode": "single"}, "xTickLabelRotation": 0, "xTickLabelSpacing": 0}}


def row(title, collapsed=False):
    return {"type": "row", "title": title, "collapsed": collapsed, "panels": []}


def by_field_ratio(meas, key, label_expr, desc_title, desc, extra_filter="", alle=()):
    """Quote problem/gewertet gruppiert nach einem Feld (stunde, wochentag) ueber den Zeitraum.

    alle: Werte, die auch ohne gewertete Fahrten auf der Achse stehen, dann als Luecke (null), nicht als 0 %."""
    quote = '100.0 * float(v: r.p) / float(v: r.g)'
    q = (SRC + f'  |> filter(fn: (r) => r._measurement == "{meas}" and r.richtung == "${{richtung}}")\n'
         + extra_filter
         + '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n')
    if alle:
        rows = ", ".join(f"{{{key}: {v}, gewertet: 0, problem: 0}}" for v in alle)
        q = ('import "array"\nimport "internal/debug"\n'
             + f'daten = {q}  |> keep(columns: ["{key}", "gewertet", "problem"])\n'
             + f'union(tables: [daten, array.from(rows: [{rows}])])\n')
        quote = f'if r.g > 0 then {quote} else debug.null(type: "float")'
    q = (q
         + f'  |> group(columns: ["{key}"])\n'
         + '  |> reduce(identity: {g: 0, p: 0}, fn: (r, accumulator) => ({g: accumulator.g + r.gewertet, p: accumulator.p + r.problem}))\n'
         + '  |> group()\n'
         + f'  |> sort(columns: ["{key}"])\n'
         + ('' if alle else '  |> filter(fn: (r) => r.g > 0)\n')
         + f'  |> map(fn: (r) => ({{label: {label_expr}, "Ausfall oder ≥4 Min": {quote}, "Fahrten": r.g}}))\n')
    p = barchart(desc_title, q, "label", desc,
                 overrides=[{"matcher": {"id": "byName", "options": "Fahrten"},
                             "properties": [{"id": "custom.hideFrom", "value": {"viz": True, "legend": True, "tooltip": False}},
                                            {"id": "unit", "value": "none"}, {"id": "decimals", "value": 0}]}])
    return p


def build():
    _id[0] = 0
    P = []  # (panel, w, h)

    # ---------------------------------------------------------- Puenktlichkeit
    P.append((row("Pünktlichkeit – ${richtung:text}"), 24, 1))
    P.append((ratio_stat("Ausfall oder ≥4 Min", "problem", "gewertet",
                         "Anteil an den gewerteten Fahrten (ohne „unklar“) im Zeitraum. Gleiche Rechnung wie Bericht und Dashboard."), 4, 4))
    P.append((ratio_stat("Ausfallquote", "ausfall", "gewertet",
                         "Ausfall gemeldet, verschwunden oder nie gelistet, Anteil an den gewerteten Fahrten."), 4, 4))
    P.append((ratio_stat("≥4 Min verspätet", "spaet", "gefahren",
                         "Anteil an den gefahrenen Fahrten, letzte Prognose vor Abfahrt (keine gemessene Ist-Zeit)."), 4, 4))
    P.append((ratio_stat("Ø Verspätung", "verspaetung_summe", "verspaetung_n",
                         "Mittel der letzten Prognose aller gefahrenen Fahrten.", unit="m", factor=1.0), 4, 4))
    P.append((sum_stat("Fahrten gewertet", TAG + fields("gewertet"),
                       "Fahrten mit lückenloser Messung. Unklare Fahrten zählen nie als Ausfall."), 4, 4))
    q = (SRC + '  |> filter(fn: (r) => r._measurement == "kvv_betrieb" and r._field == "abdeckung")\n'
         '  |> mean()\n  |> map(fn: (r) => ({_time: now(), "Messabdeckung": r._value}))\n')
    P.append((stat("Abdeckung Ø", [target(q)], "Anteil der Zeit ohne Messlücke, Mittel der Tage.", "percent", 1,
                   [{"color": "red", "value": None}, {"color": "orange", "value": 90}, {"color": "green", "value": 98}]), 4, 4))

    q = (SRC + TAG + fields("gewertet", "ausfall", "spaet", "ab6")
         + '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
         + '  |> filter(fn: (r) => r.gewertet > 0)\n'
         + '  |> map(fn: (r) => ({_time: r._time,\n'
         + '      "Verspätung 4–5 Min": 100.0 * float(v: r.spaet - r.ab6) / float(v: r.gewertet),\n'
         + '      "ab 6 Min": 100.0 * float(v: r.ab6) / float(v: r.gewertet),\n'
         + '      "Ausfall": 100.0 * float(v: r.ausfall) / float(v: r.gewertet)}))\n')
    p = bars_ts("Probleme je Tag", [target(q)],
                "Anteil an den gewerteten Fahrten je Tag, gestapelt wie im Dashboard.",
                overrides=[color("Verspätung 4–5 Min", BLUE[0]), color("ab 6 Min", BLUE[1]), color("Ausfall", BLUE[2])])
    # Flux liefert die Spalten in wechselnder Reihenfolge; ohne Vorgabe wechselt der Stapel die Farben
    p["transformations"] = [{"id": "organize", "options": {
        "indexByName": {"Verspätung 4–5 Min": 0, "ab 6 Min": 1, "Ausfall": 2}, "excludeByName": {}, "renameByName": {}}}]
    P.append((p, 14, 9))

    q = (SRC + TAG + fields("gewertet", "problem")
         + '  |> aggregateWindow(every: 1w, offset: 4d, fn: sum, createEmpty: false, timeSrc: "_start")\n'
         + '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
         + '  |> filter(fn: (r) => r.gewertet > 0)\n'
         + '  |> map(fn: (r) => {\n'
         + '      n = float(v: r.gewertet)\n      p = float(v: r.problem) / n\n      z = 1.959964\n'
         + '      d = 1.0 + z * z / n\n      m = (p + z * z / (2.0 * n)) / d\n'
         + '      h = z * math.sqrt(x: p * (1.0 - p) / n + z * z / (4.0 * n * n)) / d\n'
         + '      return {_time: r._time, "Quote": 100.0 * p, "KI unten": 100.0 * (m - h), "KI oben": 100.0 * (m + h)}\n'
         + '    })\n')
    q = 'import "math"\n' + q
    wk = {"type": "timeseries", "title": "Wochentrend: Ausfall oder ≥4 Min (95-%-KI nach Wilson)",
          "description": "Woche ab Montag. Band = 95-%-Konfidenzintervall nach Wilson; breites Band = wenige Fahrten.",
          "datasource": DS, "targets": [target(q)],
          "fieldConfig": {"defaults": {"unit": "percent", "decimals": 1, "min": 0,
                                       "color": {"mode": "fixed", "fixedColor": BLUE[1]},
                                       "custom": {"drawStyle": "line", "lineWidth": 2, "showPoints": "always",
                                                  "pointSize": 6, "fillOpacity": 0}},
                          "overrides": [
                              {"matcher": {"id": "byName", "options": "KI unten"},
                               "properties": [{"id": "custom.lineWidth", "value": 0}, {"id": "custom.showPoints", "value": "never"},
                                              {"id": "custom.hideFrom", "value": {"legend": True, "tooltip": False, "viz": False}}]},
                              {"matcher": {"id": "byName", "options": "KI oben"},
                               "properties": [{"id": "custom.lineWidth", "value": 0}, {"id": "custom.showPoints", "value": "never"},
                                              {"id": "custom.fillBelowTo", "value": "KI unten"},
                                              {"id": "custom.fillOpacity", "value": 18},
                                              {"id": "custom.hideFrom", "value": {"legend": True, "tooltip": False, "viz": False}}]}]},
          "options": {"legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
                      "tooltip": {"mode": "multi", "sort": "none"}}}
    P.append((wk, 10, 9))

    P.append((by_field_ratio("kvv_stunde", "stunde", 'string(v: r.stunde)', "Wann es hakt: je Abfahrtsstunde",
                             "Ausfall oder ≥4 Min je Abfahrtsstunde über den Zeitraum. Wenige Fahrten je Stunde = unsicher (Fahrten im Tooltip). Kein Balken = 0 % oder keine gewertete Fahrt.",
                             alle=range(24)), 12, 8))
    P.append((by_field_ratio("kvv_stunde", "wochentag",
                             'if r.wochentag == 0 then "Mo" else if r.wochentag == 1 then "Di" else if r.wochentag == 2 then "Mi" '
                             'else if r.wochentag == 3 then "Do" else if r.wochentag == 4 then "Fr" else if r.wochentag == 5 then "Sa" else "So"',
                             "… und je Wochentag", "Ausfall oder ≥4 Min je Wochentag über den Zeitraum."), 6, 8))
    q = (SRC + '  |> filter(fn: (r) => r._measurement == "kvv_ursache" and r._field == "ausfall")\n'
         '  |> group(columns: ["ursache"])\n  |> sum()\n  |> group()\n  |> filter(fn: (r) => r._value > 0)\n  |> sort(columns: ["_value"], desc: true)\n'
         '  |> map(fn: (r) => ({Ursache: r.ursache, "Ausfälle": r._value}))\n')
    P.append((barchart("Ausfälle nach Ursache laut AVG", q, "Ursache",
                       "Gemessene Ausfälle (alle Richtungen) mit zugeordneter AVG-Meldung, Ursache per Stichwort; "
                       "dazu Ausfälle ohne Meldung und getrennt die der DB-Züge. Meldungen ändern nie die Einstufung einer Fahrt.",
                       unit="none", decimals=0, horizontal=True), 6, 8))

    # ---------------------------------------------------------- Messung
    P.append((row("Messung und Datenqualität"), 24, 1))
    def betrieb(label, ok, total, ref):
        return target(SRC + '  |> filter(fn: (r) => r._measurement == "kvv_betrieb")\n' + fields(ok, total)
                      + '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
                      + f'  |> filter(fn: (r) => r.{total} > 0)\n'
                      + f'  |> map(fn: (r) => ({{_time: r._time, "{label}": 100.0 * float(v: r.{ok}) / float(v: r.{total})}}))\n', ref)
    cov = target(SRC + '  |> filter(fn: (r) => r._measurement == "kvv_betrieb")\n' + fields("abdeckung", "abrufe")
                 + '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
                 + '  |> filter(fn: (r) => r.abrufe > 0)\n'
                 + '  |> map(fn: (r) => ({_time: r._time, "Messabdeckung": r.abdeckung}))\n', "A")
    targets = [cov, betrieb("KVV-Abrufe erfolgreich", "abrufe_ok", "abrufe", "B"),
               betrieb("AVG-Abrufe erfolgreich", "avg_abrufe_ok", "avg_abrufe", "C")]
    ts = bars_ts("Messabdeckung und Abrufe je Tag", targets,
                 "Abdeckung = Zeit ohne Messlücke. Unter 95 % sind Tageswerte mit Vorsicht zu lesen.", stacked=False)
    ts["fieldConfig"]["defaults"]["custom"].update(drawStyle="line", lineWidth=2, fillOpacity=0, showPoints="always", pointSize=4)
    ts["fieldConfig"]["defaults"]["max"] = 100
    P.append((ts, 13, 7))
    q = (SRC + TAG + fields("soll", "gewertet", "unklar", "ausfall", "ausfall_gemeldet")
         + '  |> group(columns: ["_field"])\n  |> sum()\n  |> group()\n'
         + '  |> pivot(rowKey: ["_start"], columnKey: ["_field"], valueColumn: "_value")\n'
         + '  |> map(fn: (r) => ({"Soll-Fahrten": r.soll, "gewertet": r.gewertet, "unklar": r.unklar, '
           '"Ausfälle": r.ausfall, "gemeldet": r.ausfall_gemeldet}))\n')
    P.append(({"type": "table", "title": "Summen im Zeitraum", "datasource": DS, "targets": [target(q)],
               "description": "„davon gemeldet“ = vom System bestätigte Ausfälle; verschwunden/nie gelistet sind sehr wahrscheinlich, aber nicht bestätigt.",
               "fieldConfig": {"defaults": {"custom": {"align": "center", "minWidth": 50}}, "overrides": []},
               "transformations": [{"id": "organize", "options": {"indexByName": {
                   "Soll-Fahrten": 0, "gewertet": 1, "unklar": 2, "Ausfälle": 3, "gemeldet": 4}}}],
               "options": {"showHeader": True, "cellHeight": "md"}}, 11, 7))

    # ---------------------------------------------------------- Webseite
    P.append((row("Öffentliche Seite www.ralf-schmid.de/kvv"), 24, 1))
    web = '  |> filter(fn: (r) => r._measurement == "kvv_web")\n'
    fb = '  |> filter(fn: (r) => r._measurement == "kvv_feedback")\n'
    P.append((sum_stat("Aufrufe", web + fields("aufrufe"), "Seitenaufrufe ohne Bots und Monitoring."), 4, 4))
    P.append((sum_stat("Besucher", web + fields("besucher"),
                       "Summe der Tage. Geschätzt: verschiedene Besucher je Tag (gekürzte IP + Browser, täglich neuer Zufallswert), über die Tage summiert. "
                       "Wer an zwei Tagen kommt, zählt zweimal; Besucher hinter derselben Firmen-/Mobilfunk-IP können zusammenfallen."), 4, 4))
    P.append((sum_stat("Datenabrufe", web + fields("datenabrufe"), "Abrufe von data.json durch Besucher (lädt nach jedem Seitenaufruf)."), 4, 4))
    P.append((sum_stat("Rückmeldungen", fb + fields("sent"), "Über das Formular zugestellte Nachrichten."), 4, 4))
    P.append((sum_stat("Abgewehrt", fb + fields("abgelehnt", "honeypot"),
                       "Abgelehnte Formular-Sendungen (zu schnell, Token, Grenzen …) plus Bot-Lockfeld-Treffer."), 4, 4))
    P.append((sum_stat("Bots/Monitoring", web + fields("bots"), "Zugriffe von Bots, Vorschau-Diensten und eigener Überwachung (nicht in Aufrufen)."), 4, 4))

    q = SRC + web + fields("aufrufe", "besucher") + '  |> map(fn: (r) => ({r with _field: if r._field == "aufrufe" then "Aufrufe" else "Besucher"}))\n'
    P.append((bars_ts("Aufrufe und Besucher je Tag", [target(q)], "Ohne Bots.", unit="none", stacked=False, decimals=0,
                      overrides=[color("Aufrufe", BLUE[1]), color("Besucher", BLUE[0])]), 12, 8))
    q = (SRC + '  |> filter(fn: (r) => r._measurement == "kvv_web_stunde")\n'
         + '  |> pivot(rowKey: ["_time"], columnKey: ["_field"], valueColumn: "_value")\n'
         + '  |> group(columns: ["stunde"])\n  |> reduce(identity: {n: 0}, fn: (r, accumulator) => ({n: accumulator.n + r.aufrufe}))\n'
         + '  |> group()\n  |> sort(columns: ["stunde"])\n'
         + '  |> map(fn: (r) => ({label: string(v: r.stunde), Aufrufe: r.n}))\n')
    P.append((barchart("Wann wird geschaut? Aufrufe je Tageszeit", q, "label", "Summe der Aufrufe je Stunde über den Zeitraum.",
                       unit="none", decimals=0), 12, 8))
    q = (SRC + web + fields("mobil", "desktop", "tablet") + '  |> group(columns: ["_field"])\n  |> sum()\n'
         + '  |> map(fn: (r) => ({_time: now(), _field: if r._field == "mobil" then "Smartphone" else if r._field == "tablet" then "Tablet" else "Computer", _value: r._value}))\n')
    pie = {"type": "piechart", "title": "Geräte", "datasource": DS, "targets": [target(q)],
           "description": "Grob aus dem Browser-Kennzeichen geschätzt.",
           "fieldConfig": {"defaults": {"unit": "none", "color": {"mode": "palette-classic"}}, "overrides": [
               color("Smartphone", BLUE[1]), color("Computer", BLUE[2]), color("Tablet", BLUE[0])]},
           "options": {"pieType": "donut", "displayLabels": ["percent"],
                       "legend": {"displayMode": "table", "placement": "right", "showLegend": True, "values": ["value", "percent"]},
                       "reduceOptions": {"calcs": ["sum"], "fields": "", "values": False}, "tooltip": {"mode": "single"}}}
    P.append((pie, 6, 8))
    q = (SRC + '  |> filter(fn: (r) => r._measurement == "kvv_web_ref" and r._field == "aufrufe")\n'
         + '  |> group(columns: ["quelle"])\n  |> sum()\n  |> group()\n  |> sort(columns: ["_value"], desc: true)\n  |> limit(n: 10)\n'
         + '  |> map(fn: (r) => ({Herkunft: r.quelle, Aufrufe: r._value}))\n')
    P.append((barchart("Woher kommen die Besucher?", q, "Herkunft",
                       "Hostname der verweisenden Seite (Top 10); „direkt“ = Link getippt, Lesezeichen, Messenger oder eigene Seite.",
                       unit="none", decimals=0, horizontal=True), 8, 8))
    q = (SRC + fb + fields("sent_idee", "sent_lob", "sent_hinweis", "sent_sonstiges")
         + '  |> map(fn: (r) => ({r with _field: if r._field == "sent_idee" then "Idee / Wunsch" else if r._field == "sent_lob" then "Lob" '
           'else if r._field == "sent_hinweis" then "Hinweis / Fehler" else "Sonstiges"}))\n')
    P.append((bars_ts("Rückmeldungen je Tag nach Art", [target(q)], "Zugestellte Nachrichten; Inhalte liegen nur im Postfach.",
                      unit="none", decimals=0,
                      overrides=[color("Idee / Wunsch", BLUE[1]), color("Lob", "#3fb27f"), color("Hinweis / Fehler", "#f2a33a"),
                                 color("Sonstiges", "#9c9c9c")]), 10, 8))

    # Layout: Panels zeilenweise auffuellen
    x = y = rowh = 0
    panels = []
    for p, w, h in P:
        if x + w > 24:
            x, y = 0, y + rowh
            rowh = 0
        p["id"] = nid()
        p["gridPos"] = {"x": x, "y": y, "w": w, "h": h}
        panels.append(p)
        x += w
        rowh = max(rowh, h)
        if p["type"] == "row":
            x, y, rowh = 0, y + h, 0
    return {
        "title": "Bahn Jöhlingen – Pünktlichkeit und Nutzung",
        "uid": "kvv-joehlingen",
        "tags": ["kvv", "bahn"],
        "timezone": "Europe/Berlin",
        "editable": True,
        "graphTooltip": 1,
        "schemaVersion": 41,
        "version": 1,
        "time": {"from": "now-28d/d", "to": "now/d"},  # bis Tagesende, sonst fehlt vom heutigen Balken ein Teil
        "timepicker": {"refresh_intervals": ["15m", "1h", "6h"]},
        "refresh": "1h",
        "description": "Quelle: metrics.py (Repo kvv). Gleiche Klassifikation wie Wochenbericht und Dashboard.",
        "links": [
            {"title": "Öffentliche Seite", "type": "link", "url": "https://www.ralf-schmid.de/kvv/", "targetBlank": True, "icon": "external link"},
            {"title": "Dashboard im LAN", "type": "link", "url": "http://nas.fritz.box:8091/", "targetBlank": True, "icon": "dashboard"}],
        "templating": {"list": [
            {"name": "ds", "label": "Datenquelle", "type": "datasource", "query": "influxdb", "regex": "",
             "current": {}, "hide": 0, "refresh": 1, "options": []},
            {"name": "bucket", "type": "constant", "query": "kvv", "hide": 2,
             "current": {"text": "kvv", "value": "kvv"}, "options": [{"text": "kvv", "value": "kvv", "selected": True}]},
            {"name": "richtung", "label": "Richtung", "type": "custom", "hide": 0,
             "query": "beide Richtungen : alle, Richtung Karlsruhe : H, Richtung Bretten/Heilbronn : R",
             "current": {"text": "beide Richtungen", "value": "alle"},
             "options": [{"text": t, "value": v, "selected": v == "alle"} for v, t in
                         (("alle", "beide Richtungen"), ("H", "Richtung Karlsruhe"), ("R", "Richtung Bretten/Heilbronn"))]},
        ]},
        "annotations": {"list": []},
        "panels": panels,
    }


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    out = os.path.join(here, "kvv-dashboard.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(build(), f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("geschrieben:", out)


if __name__ == "__main__":
    main()
