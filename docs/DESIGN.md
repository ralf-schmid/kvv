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
- **Verkehrsmeldungen der AVG als zweite Quelle, getrennt von der Messung:** Die Detailseiten nennen Ursache und Zugnummern. Zuordnung über Zugnummer (gleiches Format wie `trainNum`), die Messung bleibt allein maßgeblich für die Einstufung. Eigener Container `bahn-ticker`, damit ein langsamer Abruf von avg.info nie Messlücken im Collector erzeugt; eigene Rohdatei `raw/ticker/`, weil zwei Prozesse nicht sicher an dieselbe gzip-Datei anhängen.

## Datenarchitektur
- **Schichten (Medallion):** Rohdaten `data/raw/*.jsonl.gz` und `data/raw/ticker/*.jsonl.gz` (Bronze, append-only, unveränderlich, Schema-on-Read) → `polls`/`obs`/`soll`/`notices` und `ticker_polls`/`avg_notices`/`avg_notice_trains` (Silver, je Abruf geparst, Meldungen je Textfassung) → `trips`/`trip_days` (Gold, je Fahrt klassifiziert und mit AVG-Meldung annotiert, Partition = Tag).
- **Rohdaten als Quelle der Wahrheit (Kappa-Prinzip):** Jede abgeleitete Sicht lässt sich aus dem unveränderlichen Log neu berechnen. `collector.ingest` ist der einzige Weg Rohdaten → DB, im Livebetrieb wie im Replay. Soll-Seiten werden mit `kind="soll"` mitarchiviert.
- **Idempotente Partitionen:** `gold.materialize` löscht und schreibt einen Tag komplett. Neu gerechnet wird, wenn die Partition fehlt, noch offen ist (bis 06:00 des Folgetags) oder `CLASSIFY_VERSION` sich geändert hat. Test: Tagespartitionen ergeben exakt dasselbe wie eine Rechnung über den Gesamtzeitraum.
- **Eine Logik für alles:** Bericht, Gold-Layer und Replay rufen `report.build`/`classify`. Die Weboberfläche aggregiert im Browser (OLAP-artig: Slice nach Richtung/Linie/Tagesart/Zeitfenster, Drill-down Tag → Fahrt), mit derselben Formel wie `agg_row`.
- **Datenqualität als Kennzahl:** Vollständigkeit (Messabdeckung je Tag, Soll vorhanden), Konsistenz (Replay), Aktualität (vorläufig/endgültig) stehen im Bericht und in der Oberfläche.
- **Statistik:** Quoten mit Wilson-Intervall (gut auch bei kleinen n und Anteilen nahe 0). Grenze: Fahrten eines Störungstags sind nicht unabhängig, das Intervall ist dann zu schmal; im Bericht offen benannt.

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
| Baustellen/SEV | als „Schlechtleistung“ gewertet | Verkehrsmeldungen der AVG mit Ursache je Ausfall (Abschnitt 8), Hinweise der Fahrplanauskunft (Abschnitt 9) |
| AVG-Meldungsseite ist HTML ohne API | Umbau bricht den Parser | unbekannte Struktur = Fehl-Abruf, nie „keine Meldung“; Abrufquote im Bericht; Fixture-Tests mit echten Seiten |
| Ursache per Stichwort | Fehlzuordnung (z. B. „Willy-Brandt-Platz“ als Brand) | Zeile „Grund:“ hat Vorrang, Wortgrenzen, Originalbetreff steht daneben; Tests mit Gegenbeispielen |
| Zugnummer in Meldung = Teilausfall woanders | Ausfall in Jöhlingen unterstellt | Meldung ändert nie die Einstufung; „gefahren trotz Meldung“ wird gesondert gezählt |
| Lange Bauphasen-Meldung (Wochen) | pauschale Zuordnung jedes Ausfalls der Linie | Linien-Zuordnung nur bis 30 Std. Gültigkeit und nur für Meldungen ohne eigene Zugliste |
| Trip-Key aus Soll- und Echtzeit-Abfrage weicht ab | falsches „nie gelistet“ plus Doppelfahrt | eindeutige Zuordnung über Soll-Zeit/Linie/Richtung (`match_unkeyed`), Anzahl im Bericht |
| Soll-Snapshot fehlt für einen Tag | „nie gelistet“ an dem Tag blind | Tag wird unter Datenqualität genannt; Ausfallzahl dort als Untergrenze bezeichnet |
| Wochenbericht-Termin verpasst (NAS aus) | Bericht fehlt | `run_reports.py` holt ihn beim Start nach |

## Review 15.12.2026 (behobene Fehler)
- **Messlücke bei verspäteter Fahrt zählte als Ausfall:** Die Lückenprüfung für `verschwunden` lief um die Soll-Zeit statt um die prognostizierte Abfahrt. Bei +8 Min und 3 Min Lücke kurz nach Soll wurde ein gefahrener Zug als `verschwunden` gezählt. Jetzt: Fenster [Prognose −15 Min, Prognose +1 Min]. Abgesichert durch einen Sweep-Test (`tests/test_classify.py`).
- **Zurückgenommene Ausfallmeldung zählte als Ausfall:** Jetzt zählt der letzte Stand; Vorlauf ab Beginn der letzten, bis zur Abfahrt bestehenden Meldung.
- **Soll-Snapshot nach Fehler:** wurde bei jedem Poll erneut versucht; jetzt höchstens alle 30 Min.

## Review 2 (behobene Fehler)
- **Messlücke über Mitternacht/Wochengrenze zählte als Ausfall:** Die Lückensuche begann am Zeitraumanfang und unterstellte dort einen erfolgreichen Abruf. Eine Lücke von 23:30 bis 00:20 machte eine Fahrt um 00:05 zu `verschwunden`, ebenso eine verspätete Fahrt kurz vor Wochenende. Jetzt werden Abrufe 3 h vor und nach dem Zeitraum einbezogen (`MARGIN_SEC`). Folge: Wochen- und Tagesrechnung liefern identische Ergebnisse.
- **Nachrechnung war unvollständig:** Soll-Fahrpläne wurden nicht roh archiviert, „nie gelistet“ war damit nicht aus Rohdaten belegbar. Jetzt archiviert.
- **DB-Fehler beim Speichern** wurden als fehlgeschlagener Abruf verbucht (falsche Messlücke). Jetzt geloggt; die Rohdaten sind gesichert und per Replay nachtragbar.

## Erweiterung 16.12.2026: Verkehrsmeldungen der AVG
- `ticker.py` archiviert avg.info/fahrplan/verkehrsmeldungen.html (Liste 15 Min, Details bei Änderung, kurze Meldungen stündlich, lange täglich). Live geprüft: 10 Meldungen, Zuglisten und Ursachen korrekt gelesen.
- Zuordnung `Zug` > `Linie` > `keine` > `keine Daten` (Regeln im README). `CLASSIFY_VERSION` 3, neue Spalte `trips.avg` (Migration in `common.connect`).
- Beim Testen gefunden und behoben: Eine Meldung mit Zugliste wurde über die Linie auf andere Züge übertragen; Stichwort „Brand“ traf „Willy-Brandt-Platz“.
- Offen: Ob die Fahrplanauskunft (`lineInfos`, Tabelle `notices`) dieselben Meldungen trägt, lässt sich mit den Rohdaten auf der NAS prüfen; ein Abgleich beider Quellen wäre eine weitere Gegenprobe.

## Erweiterung 19.12.2026: Mögliche Erstattungsfälle (KVV-Garantie)
- **Ziel:** Fahrgästen zeigen, für welche Fahrten ein Antrag auf die KVV-Mobilitäts- und Pünktlichkeitsgarantie (§ 19 Beförderungsbedingungen, ab 30 Min am Ziel) denkbar ist. Nur in der öffentlichen Fassung.
- **Regel (`web.claims`):** gelistet werden Verspätungen ab 30 Min und Ausfälle mit mindestens 30 Min Wartezeit bis zur nächsten gefahrenen Bahn gleicher Richtung. Gezählt wird nur ab 30 Min Wartezeit und ohne unklare Fahrt dazwischen. Die Einstufung (`classify`) bleibt unverändert, der Wochenbericht auch.
- **Formular:** Das KVV-Formular nimmt keine Werte per URL an (getestet 19.12.2026). Daher Kopierfelder und Link. Verworfen: PDF im Browser füllen, weil Name und IBAN dann auf unserer Seite eingegeben würden.
- **Grenzen:** gemessen wird in Jöhlingen, nicht am Ziel; Halte der nächsten Bahn sind nicht berücksichtigt. Regeln und Beträge stehen fest im HTML und müssen bei neuen KVV-Bedingungen von Hand angepasst werden.
- **Offen:** Garantie für das D-Ticket JugendBW und Frist beim Deutschlandticket beim KVV erfragen.

## Roadmap (offen)
1. Nach 1–2 Tagen Livedaten: Status-Werte prüfen, Klassifikation ggf. anpassen.
2. Grafana-Dashboard auf SQLite/Postgres (bestehender Stack) – durch `web.py` weitgehend abgedeckt.
3. Meldeweg für Clara/Emma (Ein-Klick via Telegram/n8n) als unabhängige Gegenprobe – zurückgestellt.
4. Informationsfreiheitsanfrage (LIFG BW) an NVBW/AVG nach offiziellen Pünktlichkeits- und Ausfalldaten der S4 für Jöhlingen, als Vergleichswert.
5. Zweiter Collector (VPS) gegen Lücken; optional Wechsel der Quelle auf MobiData-BW-EFA-JSON.
6. PDF-Export des Berichts, Mail-Verteiler (nach manueller Prüfung der ersten Berichte).
7. Integritätsnachweis der Rohdaten: SHA-256 je Tagesdatei nach Tagesende, Hash-Liste extern hinterlegen (z. B. RFC-3161-Zeitstempel oder Mail an sich selbst). Macht „Daten nachträglich verändert“ widerlegbar.
8. ~~Wilson-KI~~, ~~Rohdaten 730 Tage~~, ~~Replay~~, ~~Weboberfläche~~: umgesetzt.
9. Cluster-robuste Unsicherheit: Bootstrap über Tage (Tage statt Fahrten ziehen) als zweites Intervall neben Wilson.
10. Vorher/Nachher-Vergleich um Fahrplanwechsel oder Baustellen (Zeitraum A vs. B mit Test auf Unterschied der Quoten).
11. Weboberfläche auf der NAS: „Lade Daten …“ und Fehlermeldungen verschwinden, sobald während des Ladens oder nach einem Ladefehler Richtung, Linie, Farbschema oder Fensterbreite wechseln (`renderAll` schreibt die Kopfzeile aus den alten Daten neu). Nach erfolgreichem Laden stimmt die Anzeige wieder; nach einem Ladefehler bleiben die alten Daten ohne Hinweis stehen. Die öffentliche Fassung lädt nur einmal und ist nicht betroffen. Beim Beheben zuerst einen Test in `e2e/dashboard.spec.js` ergänzen.
