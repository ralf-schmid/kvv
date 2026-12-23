# Grafana-Auswertung (metrics.py)

`bahn-metrics` schreibt alle 15 Min Tageswerte in den InfluxDB-Bucket `kvv` der NAS. Das Dashboard
`grafana/kvv-dashboard.json` (UID `kvv-joehlingen`) liest sie per Flux. Die Inhalte rechnet `metrics.py`
mit `gold` und `report.agg_row`/`avg_row`, also mit derselben Klassifikation wie Wochenbericht und
Web-Dashboard. Quoten über Zeiträume entstehen in Grafana aus Summen der Zähler, nicht als Mittel von
Tagesquoten. Gegenprobe mit synthetischen Daten: Grafana und `report.agg_row` liefern identische Werte.

## Inhalt des Dashboards

| Bereich | Panels |
|---|---|
| Pünktlichkeit (Filter Richtung) | Ausfall oder ≥4 Min, Ausfallquote, ≥4 Min, Ø Verspätung, gewertete Fahrten, Abdeckung · Probleme je Tag (gestapelt) · Wochentrend mit Wilson-KI · je Abfahrtsstunde · je Wochentag · Ausfälle nach Ursache laut AVG |
| Messung | Abdeckung und Erfolgsquote der KVV- und AVG-Abrufe je Tag · Summen (Soll, gewertet, unklar, Ausfälle, gemeldet) |
| Öffentliche Seite | Aufrufe, Besucher, Datenabrufe, Rückmeldungen, Abgewehrt, Bots · Aufrufe/Besucher je Tag · Aufrufe je Tageszeit · Geräte · Herkunft (Top 10) · Rückmeldungen je Art |

## Datenquellen

1. **kvv-DB** auf der NAS (`data/bahn.sqlite`): beim Start alles ab Messbeginn, danach die letzten 3 Tage je Lauf.
2. **nginx-Log** der öffentlichen Seite (Repo `ralf-schmid.de`, nur `/kvv/` und `/kvv/data.json`):
   eine Datei je UTC-Tag im Volume `kvvlog` des Containers `container1` (Stack `webseite`).
   Darin nur gekürzte IP (IPv4 /24, IPv6 /48), User-Agent und Referrer-Host. `metrics.py` holt die Dateien
   per FTPS, übernimmt neue Zeilen in `data/nutzung.sqlite` (ohne IP und User-Agent, nur Gerät, Bot-Kennung,
   Herkunfts-Host und Tages-Hash) und löscht auf dem Server alles älter als gestern.
   Besucher = verschiedene Hashes je Tag; der Zufallswert je Tag wird nach zwei Tagen gelöscht.
3. **Feedback-Zähler**: `GET https://kontakt.ralf-schmid.de/api/stats` mit Bearer-Token, nur Anzahlen je Tag.

## Einrichtung (einmalig)

1. **InfluxDB** (`http://nas.fritz.box:8086`, Org `home`): Bucket `kvv` anlegen (Retention unbegrenzt),
   Token nur mit *Write* auf `kvv` erzeugen → `.env` der kvv-Box: `KVV_INFLUX_TOKEN=…`.
   Für Grafana einen Lese-Token auf `kvv` (oder die bestehende Flux-Datenquelle, falls deren Token alle Buckets liest).
2. **Grafana**: Datenquelle InfluxDB, Query Language *Flux*, URL `http://influxdb:8086`, Org `home`.
   Dashboard importieren: Dashboards → New → Import → `grafana/kvv-dashboard.json` → Datenquelle wählen.
3. **dtadmin, Stack `webseite`**: in `container1` ein Volume `kvvlog` auf `/var/log/kvv` mounten,
   FTP-User `kvvlog` mit Startverzeichnis `/webseite/container1/kvvlog` anlegen →
   `.env`: `KVV_LOG_FTP_USER=ralfschm_kvvlog`, `KVV_LOG_FTP_PASS=…`. Neues Website-Image (nginx-Änderung) deployen.
4. **Feedback-Container**: `STATS_TOKEN` (zufällig) und `STATS_FILE=/data/stats.json` mit Volume auf `/data`
   setzen → `.env`: `KVV_FEEDBACK_STATS_URL=https://kontakt.ralf-schmid.de/api/stats`, `KVV_FEEDBACK_STATS_TOKEN=…`.
5. `docker compose up -d --build metrics`, Log prüfen: `sudo docker logs bahn-metrics --tail 5`
   (`metrics: N Punkte geschrieben (…)`).

Jeder Teil läuft für sich: ohne FTP-Zugang fehlen nur die Nutzungszahlen, ohne Stats-Token nur die Feedback-Zahlen.

## Prüfen ohne InfluxDB

```bash
docker compose run --rm metrics python metrics.py --dry-run | head
```

## Dashboard ändern

`grafana/build_dashboard.py` bearbeiten, `python grafana/build_dashboard.py` ausführen, JSON neu importieren
(gleiche UID überschreibt). Nicht das JSON von Hand pflegen.
