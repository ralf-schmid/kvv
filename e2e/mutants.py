"""Prueft die Pruefer: baut je Anforderung einen Fehler in eine Kopie der Seite ein. Jeder muss den passenden Test rot machen.
Die Animation wird stellvertretend an #chHour geprueft.

  python mutants.py
"""
import concurrent.futures
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = open(os.path.join(HERE, "..", "web", "dashboard.html"), encoding="utf-8").read()

MUTANTS = [  # (Name, Projekt, Test, alt, neu)
    ("Dunkelmodus fehlt", "desktop-dark", "Darstellung", "@media (prefers-color-scheme: dark){", "@media (prefers-color-scheme: none){"),
    ("Diagramm ragt am Handy hinaus", "mobile-light", "Darstellung", ".chart{width:100%;", ".chart{width:460px;"),
    ("Ueberschrift zu breit ohne DIN", "mobile-light", "Ersatzschrift", "clamp(48px,16.8vw,120px)", "clamp(64px,21vw,120px)"),
    ("Wochentage ohne Beschriftung", "desktop-light", "Achsen", "rows, \"wd\", k => WD[k])", "rows, \"wd\", k => \"\")"),
    ("y-Achse ohne Zahlen", "desktop-light", "Achsen", "    t.textContent = (Number.isInteger(v)", "    if (0) t.textContent = (Number.isInteger(v)"),
    ("leere Stunden zusammengeschoben", "desktop-light", "Stunden ohne", "(_, i) => ({k: k0 + i, a: agg(g.get(k0 + i) || [])}))",
     "(_, i) => ({k: k0 + i, a: agg(g.get(k0 + i) || [])})).filter(b => b.a.n)"),
    ("Grenze > statt >= Schwelle", "desktop-light", "Werte in", "d.filter(v => v >= S).length", "d.filter(v => v > S).length"),
    ("Balken falsch skaliert", "desktop-light", "Werte in", "(H - B - T) * b.a.prob_pct / max", "(H - B - T) * b.a.prob_pct / max * .95"),
    ("Animation nur einmal", "desktop-light", "#chHour", "if (!isIntersecting) t.classList.remove(\"seen\");", "if (!isIntersecting) ;"),
    ("Animation ohne Uebergang", "desktop-light", "#chHour", ".seen .grow{transition:", ".seen .grow{x-transition:"),
    ("Standard 3 statt 4 Min", "desktop-light", "Schwelle", "setLimit(4);", "setLimit(3);"),
    ("Link oeffnet Bereich nicht", "desktop-light", "Klappbereiche", "f.open = true; sec.scrollIntoView();", "sec.scrollIntoView();"),
    ("CSV ohne das Wort Richtung", "desktop-light", "CSV-Export", "r.zug, DIR[r.dirc] || \"\", r.ziel", "r.zug, (DIR[r.dirc] || \"\").replace(\"Richtung \", \"\"), r.ziel"),
    ("Prognose ohne Verspaetung", "desktop-light", "Fahrtenliste", "addMin(r.t, r.delay) + (r.delay", "r.t + (r.delay"),
    ("Pfeil wieder hinten", "desktop-light", "Pfeil", "justify-self:center;grid-area:1/1;", "justify-self:center;grid-area:1/3;"),
    ("Problemquote als Kernzahl", "desktop-light", "Werte in", "fmt(100 - Number(a.prob_pct.toFixed(1)))", "fmt(a.prob_pct)"),
    ("Intervall nicht umgedreht", "desktop-light", "Intervall", "rest(a.prob_ct)", "a.prob_ct"),
    ("Speichern ohne Haken", "desktop-light", "erst mit Haken", "  if (!on) return;\n", ""),
    ("JavaScript-Fehler", "desktop-light", "keine Fehler", "function hideTipX", None),
    ("aeltere Antwort gewinnt", "desktop-light", "überschreibt die neuere", "    if (no !== loadNo) return;\n", ""),
    ("Collector steht seit 25 Min", "desktop-light", "neueste Daten", None, None),
]


def run(i):
    name, project, grep, old, new = MUTANTS[i]
    env = dict(os.environ, E2E_PORT=str(8110 + i), E2E_RUN=f"mutant-{i}")
    if name == "Collector steht seit 25 Min":
        env["E2E_STALE_MIN"] = "25"
    else:
        if new is None:
            old, new = "/* ---------- Ablauf ---------- */", "setTimeout(() => { throw new Error('Mutant'); }, 100);"
        assert PAGE.count(old) == 1, f"{name}: Stelle nicht (eindeutig) gefunden, Mutant anpassen"
        f = tempfile.NamedTemporaryFile("w", suffix=".html", delete=False, encoding="utf-8")
        f.write(PAGE.replace(old, new))
        f.close()
        env["E2E_PAGE"] = f.name
    r = subprocess.run(["npx", "playwright", "test", f"--project={project}", "-g", grep, "--workers=1", "--reporter=line"],
                       cwd=HERE, env=env, capture_output=True, text=True)
    why = next((l.strip() for l in r.stdout.splitlines() if "Error:" in l), "")
    return name, r.returncode == 1 and " failed" in r.stdout and bool(why), why or r.stdout[-300:]


if __name__ == "__main__":
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        res = list(ex.map(run, range(len(MUTANTS))))
    for name, caught, why in res:
        print("erkannt " if caught else "ENTGANGEN", name, "|", why[:150])
    sys.exit(not all(c for _, c, _ in res))
