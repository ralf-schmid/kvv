# Design, Entscheidungen, Schwächen, Roadmap

## Ziel
Belastbare, nachprüfbare Statistik zu Verspätungen und Ausfällen der Bahn in Jöhlingen für qualifizierte Beschwerden (AVG, Gemeinde Walzbachtal, Landkreis Karlsruhe, Verkehrsministerium BW). Betroffen: Schulweg und Freizeitwege (Schülerkarte). Zeitraum: mehrere Wochen, Wochenbericht.

Anti-Ziele: Messlücken als Ausfälle auszugeben; Behauptungen, die der Betreiber als Messfehler abtun kann; personenbezogene Daten.

## Entscheidungen
- **Datenquelle:** EFA-JSON (`XSLT_DM_REQUEST`) des KVV, dieselbe Quelle wie der Abfahrtsmonitor, aber strukturiert statt HTML-Scraping. Live am 15.12.2026 geprüft: liefert Soll (`dateTime`), Prognose (`realDateTime`), `delay`, `realtimeTripStatus`, `trainNum`, Richtung (`liErgRiProj.direction`: `H` = Karlsruhe, `R` = Bretten/Heilbronn).
- **Fahrt-ID:** `trainNum|Soll-Epoch`. Die Liniennamen wechseln (`RB45` vs. `RE 45`), Zugnummern nicht.
- **Rohdaten unverändert archivieren** (jsonl.gz je Tag): jede Zahl im Bericht lässt sich nachrechnen.
- **Soll-Fahrplan aus demselben System** (`useRealtime=0` mit Datum) statt GTFS: gleiche IDs und Zeiten wie die Echtzeit, keine Zuordnungsfehler. Damit werden früh gestrichene Fahrten erkannt, die nie in der Echtzeitliste auftauchen.
- **Messlücken sind erstklassig:** Fahrten im Lückenfenster werden `unklar`, nie `Ausfall`.
- **Nur Schiene** (S4, RB/RE 45); Busse werden gefiltert, aber roh archiviert.
- **Nur Standard-Bibliothek:** wenig Wartung, kein Dependency-Risiko auf dem NAS.

## Verworfene Alternativen
- HTML-Scraping des Abfahrtsmonitors (brüchig, kein Status).
- Nur GTFS-Soll/GTFS-RT: für KVV war keine bestätigte Echtzeit-Quelle auffindbar.
- Manuelles Protokoll: nicht lückenlos, angreifbar.
- Zweite Haltestelle Jöhlingen West: redundant laut Nutzer (gerade Strecke, 500 m).

## Schwächen und Gegenmaßnahmen
| Schwäche | Folge | Gegenmaßnahme |
|---|---|---|
| Prognose ≠ Ist-Abfahrt | Betreiber kann Genauigkeit anzweifeln | Methodik im Bericht offenlegen; Stichproben mit Fotos; Meldungen der Töchter |
| Ausfälle verschwinden aus der Liste | Verwechslung mit „abgefahren“ | `verschwunden`-Regel (>2 Min vor Abfahrt), Soll-Abgleich, getrennte Kategorien |
| Inoffizieller Endpunkt | kann sich ändern/gesperrt werden | `probe.py`, Rohdaten, Wechsel auf MobiData-BW-API vorbereitet |
| NAS-Ausfall/Neustart | Datenlücke | Heartbeat/Healthcheck, Lücken im Bericht ausgewiesen, optional zweiter Collector auf VPS |
| Unbekanntes Ausfall-Flag | Ausfälle fallen unter `verschwunden` | `status_seen` auswerten, nach erstem Ausfall Parser prüfen |
| Fahrplanwechsel 13.12.2026 | Vergleich mit Vorperioden schwierig | Soll wird täglich neu gezogen; Zeitraum vor/nach Wechsel getrennt betrachten |
| Baustellen/SEV | als „Schlechtleistung“ gewertet | Hinweise des Betreibers werden im Bericht (Abschnitt 8) mit ausgegeben |

## Roadmap (offen)
1. Nach 1–2 Tagen Livedaten: Status-Werte prüfen, Klassifikation ggf. anpassen.
2. Grafana-Dashboard auf SQLite/Postgres (bestehender Stack).
3. Meldeweg für Clara/Emma (Ein-Klick via Telegram/n8n) als unabhängige Gegenprobe.
4. Informationsfreiheitsanfrage (LIFG BW) an NVBW/AVG nach offiziellen Pünktlichkeits- und Ausfalldaten der S4 für Jöhlingen, als Vergleichswert.
5. Zweiter Collector (VPS) gegen Lücken; optional Wechsel der Quelle auf MobiData-BW-EFA-JSON.
6. PDF-Export des Berichts, Mail-Verteiler (nach manueller Prüfung der ersten Berichte).
