const { test, expect } = require("@playwright/test");
const { execFileSync } = require("child_process");
const path = require("path");

const CHARTS = ["chDaily", "chWeek", "chHour", "chWd", "chHeat", "chHist", "chLead", "chPlan"];
const GROWING = ["chDaily", "chHour", "chWd", "chHist", "chLead"];  // Balken; chWeek und chHeat sind bewusst ohne Animation
const WD = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
const pct = v => v == null ? "–" : v.toFixed(1).replace(".", ",") + " %";
const ontime = problem => pct(100 - Number(problem.toFixed(1)));  // Gegenwert, damit beide Zahlen zusammen 100 ergeben

let SOLL;
const soll = () => SOLL ??= JSON.parse(execFileSync("python3", [path.join(__dirname, "expected.py"), process.env.SOURCE], { encoding: "utf8" }));

async function open(page) {
  await page.goto("");
  await expect(page.locator("#root")).toHaveClass(/ready/, { timeout: 20_000 });
}
/* Seite mit allen Bereichen offen; ein geschlossener Bereich zeichnet erst beim Oeffnen in richtiger Breite */
async function openAll(page) {
  await open(page);
  await page.evaluate(async () => { document.querySelectorAll(".fold").forEach(f => f.open = true); await new Promise(r => setTimeout(r, 200)); });
}
async function setRange(page, von, bis) {
  // erst die Daten, dann der Umschalter: genau ein Abruf (mehrere parallele koennen sich auf der NAS ueberholen)
  await page.evaluate(([a, b]) => { document.querySelector("#fFrom").value = a; document.querySelector("#fTo").value = b; }, [von, bis]);
  await page.selectOption("#fRange", "custom");
  const de = d => d.split("-").reverse().join(".");
  await expect(page.locator("#sub")).toContainText(`${de(von)} bis ${de(bis)}`);
}
/* Geometrie eines Diagramms in SVG-Einheiten; Werte werden an den Zahlen der y-Achse abgelesen, wie ein Leser es taete */
const readChart = (page, id) => page.evaluate(id => {
  const svg = document.querySelector(`#${id} svg`);
  const ticks = [...svg.querySelectorAll("text.tick")].map(t => ({ s: t.textContent, x: +t.getAttribute("x"), y: +t.getAttribute("y"), a: t.getAttribute("text-anchor") }));
  const ys = ticks.filter(t => t.a === "end" && /^[\d.,]+( %)?$/.test(t.s)).map(t => ({ v: parseFloat(t.s.replace(",", ".")), y: t.y - 3.5, s: t.s }));
  const [lo, hi] = [ys[0], ys[ys.length - 1]];
  const value = y => lo && hi ? lo.v + (lo.y - y) / (lo.y - hi.y) * (hi.v - lo.v) : null;
  const bars = [...svg.querySelectorAll(".grow")].map(p => {
    const b = p.getBBox();
    return p.getAttribute("d") ? { cx: b.x + b.width / 2, w: b.width, top: value(b.y), h: b.height } : { empty: true };
  });
  const dots = [...svg.querySelectorAll("circle")].map(c => ({ cx: +c.getAttribute("cx"), v: value(+c.getAttribute("cy")) }));
  return { ys: ys.map(y => y.s), max: hi?.v, xs: ticks.filter(t => t.a === "middle"), bars, dots, all: [...svg.querySelectorAll("text")].map(t => t.textContent) };
}, id);
const tableRows = (page, id) => page.evaluate(id => [...document.querySelectorAll(`#${id} tbody tr`)].map(r => [...r.cells].map(c => c.textContent)), id);

test("Darstellung: alle Diagramme sichtbar, kein Querscrollen, Farbschema greift, Text lesbar", async ({ page, colorScheme }, info) => {
  await openAll(page);
  const look = () => page.evaluate(ids => {
    const lum = c => { const [r, g, b] = c.match(/[\d.]+/g).map(Number).map(v => (v /= 255) <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4); return .2126 * r + .7152 * g + .0722 * b; };
    const bg = e => { for (; e; e = e.parentElement) { const c = getComputedStyle(e).backgroundColor; if (c !== "rgba(0, 0, 0, 0)" && c !== "transparent") return lum(c); } return 1; };
    const contrast = (e, prop) => { const a = lum(getComputedStyle(e)[prop]), b = bg(e.closest("svg")?.parentElement || e); return (Math.max(a, b) + .05) / (Math.min(a, b) + .05); };
    return {
      page: bg(document.querySelector("main")), width: document.documentElement.scrollWidth,
      charts: ids.map(id => { const r = document.querySelector(`#${id} svg`)?.getBoundingClientRect(); return { id, w: r?.width || 0, h: r?.height || 0, l: r?.left, r: r?.right }; }),
      worst: Math.min(...[...document.querySelectorAll("svg text.tick, svg text.lbl")].map(e => contrast(e, "fill")), ...[...document.querySelectorAll("main p, main td, main dt, main dd")].filter(e => e.offsetParent).map(e => contrast(e, "color"))),
    };
  }, CHARTS);
  const a = await look();
  // gegen die Geraetebreite, nicht innerWidth: am Handy waechst innerWidth mit dem Ueberlauf mit
  expect(a.width, "Seite scrollt seitlich").toBeLessThanOrEqual(info.project.use.viewport.width);
  for (const c of a.charts) {
    expect(c.w, `${c.id} Breite`).toBeGreaterThan(200);
    expect(c.h, `${c.id} Höhe`).toBeGreaterThan(60);
    expect(c.l, `${c.id} links abgeschnitten`).toBeGreaterThanOrEqual(0);
    expect(c.r, `${c.id} rechts abgeschnitten`).toBeLessThanOrEqual(info.project.use.viewport.width);
  }
  colorScheme === "dark" ? expect(a.page).toBeLessThan(.1) : expect(a.page).toBeGreaterThan(.8);
  expect(a.worst, "kleinster Textkontrast (WCAG AA: 4,5)").toBeGreaterThanOrEqual(4.5);

  // Bild erst, wenn alle Kennzahlen fertig hochgezaehlt haben, und ohne halb gewachsene Balken
  for (const g of await page.locator("#kpis > *").all()) { await g.scrollIntoViewIfNeeded(); await expect(g).toHaveClass(/seen/); }
  await page.waitForFunction(() => [...document.querySelectorAll("#kpis > *")].every(g => !g.counting));
  await page.emulateMedia({ reducedMotion: "reduce", colorScheme });
  const share = await page.evaluate(() => [...document.querySelectorAll("#kpis .parts dd")].reduce((n, d) => n + parseFloat(d.firstChild.data.replace(",", ".")), 0));
  expect(Math.abs(share - 100), "Anteile im Bild ergeben 100 %").toBeLessThan(.3);
  const shot = `shots/${process.env.E2E_RUN}/${info.project.name}.png`;
  await page.screenshot({ path: path.join(__dirname, shot), fullPage: true });
  await info.attach("seite", { path: path.join(__dirname, shot), contentType: "image/png" });

  await page.click(`[data-theme-set=${colorScheme === "dark" ? "light" : "dark"}]`);  // Schalter schlaegt System
  const b = await look();
  colorScheme === "dark" ? expect(b.page).toBeGreaterThan(.8) : expect(b.page).toBeLessThan(.1);
});

test("Breite Ersatzschrift (Geräte ohne DIN) sprengt die Seite nicht", async ({ page }, info) => {
  await open(page);
  await page.addStyleTag({ content: "*{font-family:Verdana,'DejaVu Sans',sans-serif!important}" });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(info.project.use.viewport.width);
});

test("Schwelle: 4 Min voreingestellt, 3 und 6 rechnen wie der Bericht", async ({ page }) => {
  const { von, bis, sample: s } = soll();
  await openAll(page);
  await setRange(page, von, bis);
  await expect(page.locator("[data-limit][aria-pressed=true]")).toHaveText("ab 4 Min");
  for (const m of [4, 3, 6]) {
    await page.click(`[data-limit="${m}"]`);
    await expect(page.locator("#kpis .big")).toHaveText(ontime(s.limits[m]));
    await expect(page.locator("#kpis .say")).toContainText(`weniger als ${m} Minuten zu spät. Die übrigen ${pct(s.limits[m])}`);
    await expect(page.locator("#lgPlan")).toContainText(`unter ${m} Min`);
    await expect(page.locator("#tbDaily thead th")).toHaveCount(m < 6 ? 11 : 10);
    await expect(page.locator("#kpis .parts > div")).toHaveCount(m < 6 ? 4 : 3);
  }
});

/* Feste Fahrten statt der Messung: Sonderfaelle, die sonst nicht jeden Tag vorkommen */
async function openFixed(page) {
  test.skip(!!process.env.BASE_URL, "nur lokal: die Daten sind nachgestellt");
  const day = "2026-12-16", avg = { level: "keine" };
  const trip = (t, o) => ({ day, t, wd: 2, h: +t.slice(0, 2), win: "Rest", line: "S4", dirc: "H", ziel: "Achern", zug: "1", state: "gefahren", delay: 0, lead: null, esc: [null, null, null, null, null], school: true, note: "", avg, ...o });
  const trips = [
    trip("07:05", { delay: 5, esc: [0, 1, 2, 4, 5], dirc: "R", ziel: "Eppingen", zug: "85551" }),
    trip("08:10", { state: "Ausfall (gemeldet)", delay: null, lead: 12.5, esc: [0, 0, "X", "X", "X"], zug: "85414",
      avg: { level: "Zug", id: 7, cause: "Personal (AVG)", lead_min: 180, lead_ge: true, subject: "S4", grund: "Signal; Weiche" } }),
    trip("09:31", { line: "RB45", state: "ohne Echtzeit", delay: null, note: "Prognose = Soll, keine Echtzeitdaten", zug: "15822", avg: { level: "DB", grund: null } }),
    trip("10:46", { delay: 3, zug: "85429" }),
    trip("23:58", { delay: 7, zug: "85476", school: false }),
  ];
  await page.route("**/api/data*", r => r.fulfill({ json: { meta: { stop_id: "1", von: day, bis: "2026-12-17", offsets: [30, 15, 10, 5, 2], stand: "17.12.2026 00:00", version: 6 },
    days: [{ day, n: 5, coverage: 100, has_soll: 1, final: 1, school: true, wd: 2 }], trips, notices: [], avg_notices: [], claims: [], ticker: { n: 1, ok: 1 } } }));
  await openAll(page);
  await page.selectOption("#fState", "");
}

test("CSV-Export: Spalten und Werte bleiben, wie sie sind", async ({ page }) => {
  await openFixed(page);
  const [d] = await Promise.all([page.waitForEvent("download"), page.click("#btnCsv")]);
  expect(require("fs").readFileSync(await d.path(), "utf8")).toBe("\ufeff" + [
    "Datum;Wochentag;Soll;Linie;Zugnr;Richtung;Ziel;Ergebnis;Verspaetung_Min;Ausfall_Vorlauf_Min;Prognose_T-30;Prognose_T-15;Prognose_T-10;Prognose_T-5;Prognose_T-2;Schultag;Hinweis;AVG_Meldung_ID;AVG_Bezug;AVG_Ursache;AVG_Vorlauf_Min;KVV_Grund",
    "2026-12-16;Mi;07:05;S4;85551;Richtung Bretten/Heilbronn;Eppingen;gefahren;5;;0;1;2;4;5;ja;;;keine;;;",
    '2026-12-16;Mi;08:10;S4;85414;Richtung Karlsruhe;Achern;Ausfall (gemeldet);;12,5;0;0;X;X;X;ja;;7;Zug;Personal (AVG);≥180;"Signal; Weiche"',
    "2026-12-16;Mi;09:31;RB45;15822;Richtung Karlsruhe;Achern;ohne Echtzeit;;;;;;;;ja;Prognose = Soll, keine Echtzeitdaten;;DB;;;",
    "2026-12-16;Mi;10:46;S4;85429;Richtung Karlsruhe;Achern;gefahren;3;;;;;;;ja;;;keine;;;",
    "2026-12-16;Mi;23:58;S4;85476;Richtung Karlsruhe;Achern;gefahren;7;;;;;;;nein;;;keine;;;",
  ].join("\r\n"));
});

test("Fahrtenliste: Prognose neben Soll, ohne Prognose ein Strich, Ergebnis nie nur als Farbe", async ({ page }) => {
  await openFixed(page);
  await expect(page.locator("#tbTrips thead th")).toHaveText([/Datum/, /Soll/, /Letzte Prognose/, /Linie/, /Richtung/, /Ziel/, /Ergebnis/, /Vorlauf/, /Meldung/, /Zug/, "T-30", "T-15", "T-10", "T-5", "T-2", "Hinweis"]);
  expect((await tableRows(page, "tbTrips")).map(r => [r[1], r[2], r[4], r[6], r[9]])).toEqual([
    ["07:05", "07:10 (+5)", "Bretten/Heilbronn", "gefahren", "85551"],
    ["08:10", "–", "Karlsruhe", "Ausfall (gemeldet)", "85414"],
    ["09:31", "–", "Karlsruhe", "ohne Echtzeit", "15822"],
    ["10:46", "10:49 (+3)", "Karlsruhe", "gefahren", "85429"],
    ["23:58", "00:05 (+7)", "Karlsruhe", "gefahren", "85476"],
  ]);
  const tone = () => page.evaluate(() => [...document.querySelectorAll("#tbTrips tbody tr")].map(r => r.cells[2].className));
  expect(await tone()).toEqual(["d3", "", "", "ok", "d6"]);
  await page.click('[data-limit="3"]');
  expect(await tone()).toEqual(["d3", "", "", "d3", "d6"]);
  await page.click("[data-k='Letzte Prognose']");
  expect((await tableRows(page, "tbTrips")).map(r => r[2])).toEqual(["10:49 (+3)", "07:10 (+5)", "00:05 (+7)", "–", "–"]);
});

test("Auswahl merken: erst mit Haken, danach wieder da, zurücksetzbar, Haken weg löscht", async ({ page, baseURL }) => {
  const saved = () => page.evaluate(() => JSON.parse(localStorage.getItem("kvv-auswahl")));
  const state = () => page.evaluate(() => [fRange.value, fDir.value, fLine.value, S, keep.checked, [...document.querySelectorAll(".fold[open]")].map(f => f.parentNode.id).join()]);
  await open(page);
  const range0 = await page.inputValue("#fRange");
  await page.selectOption("#fDir", "H");
  await page.click('[data-limit="6"]');
  expect(await saved(), "ohne Haken nichts speichern").toBeNull();
  await page.reload();
  await open(page);
  expect(await state()).toEqual([range0, "", "", 4, false, "verlauf"]);

  await page.check("#keep");
  await page.selectOption("#fRange", "7");
  await page.selectOption("#fDir", "H");
  await page.selectOption("#fLine", "S4");
  await page.click('[data-limit="6"]');
  await page.locator("#verlauf summary").first().click();
  await page.locator("#fahrten summary").first().click();
  await expect.poll(async () => (await saved()).open).toEqual(["fahrten"]);
  await page.goto("about:blank");
  await open(page);
  expect(await state()).toEqual(["7", "H", "S4", 6, true, "fahrten"]);
  await expect(page.locator("#keepNote")).toContainText("Richtung Karlsruhe, S4, verspätet ab 6 Min");
  expect(await page.evaluate(() => filtered().every(r => r.dirc === "H" && r.line === "S4") && filtered().length > 0)).toBe(true);

  await page.goto("about:blank");
  await page.goto(baseURL + "#methodik");
  await expect(page.locator("#methodik h2"), "Link mit Anker öffnet trotzdem seinen Bereich").toBeInViewport();
  await expect(page.locator("#dqNote")).toBeVisible();

  await page.click("#keepReset");
  await expect(page.locator("#keepReset")).toBeHidden();
  expect((await state()).slice(0, 5)).toEqual([range0, "", "", 4, true]);

  await page.selectOption("#fRange", "custom");
  await expect.poll(async () => (await saved()).pick.fRange, "eigener Zeitraum wird nicht gemerkt").toBeUndefined();
  await page.uncheck("#keep");
  expect(await saved()).toBeNull();
});

test("Auswahl merken: kaputte oder veraltete Einträge stören die Seite nicht", async ({ page }) => {
  await open(page);
  const range0 = await page.inputValue("#fRange");
  for (const v of ["{kaputt", "{}", '{"pick":{"fRange":"5","fLine":"S99","fDir":"X"},"limit":9,"open":[]}']) {
    await page.evaluate(v => localStorage.setItem("kvv-auswahl", v), v);
    await page.reload();
    await open(page);
    expect(await page.evaluate(() => [fRange.value, fDir.value, fLine.value, S]), v).toEqual([range0, "", "", 4]);
    expect(await page.locator("#fLine option").allTextContents()).not.toContain("S99");
  }
});

test("Klappbereiche: Pfeil steht vor dem Titel", async ({ page }) => {
  await open(page);
  expect(await page.evaluate(() => [...document.querySelectorAll(".fold>summary")].filter(s => s.offsetParent).every(s => s.querySelector("h2").getBoundingClientRect().left - s.getBoundingClientRect().left >= 20))).toBe(true);
});

test("Linie: RE 45 erscheint als RB45", async ({ page }) => {
  await open(page);
  expect(await page.locator("#fLine option").allTextContents()).toEqual(["Alle Linien", "RB45", "S4"]);
});

test("Klappbereiche: nur Verlauf offen, Zeile nennt Ergebnis, Tastatur und Anker öffnen", async ({ page, baseURL }) => {
  await open(page);
  const openIds = () => page.evaluate(() => [...document.querySelectorAll(".fold[open]")].map(f => f.parentNode.id));
  expect(await openIds()).toEqual(["verlauf"]);
  for (const id of ["verlauf", "zeiten", "ausfaelle", "fahrten"]) await expect(page.locator("#ans-" + id)).toHaveText(/\d/);
  await page.locator("#zeiten summary").first().focus();
  await page.keyboard.press("Enter");
  await expect(page.locator("#chHour svg")).toBeVisible();
  await expect.poll(() => page.evaluate(() => { const c = document.querySelector("#chHour"); return Math.abs(c.clientWidth - c.querySelector("svg").viewBox.baseVal.width); }), "in richtiger Breite gezeichnet").toBeLessThan(2);
  await page.goto("about:blank");
  await page.goto(baseURL + "#methodik");
  await expect(page.locator("#dqNote")).toBeVisible();
  await expect(page.locator("#methodik h2")).toBeInViewport();
  expect(await openIds()).toEqual(["verlauf", "methodik"]);
});

test("Rückmeldeformular und Blogpost sind erreichbar, Nachricht wird gesendet", async ({ page }) => {
  test.skip(!!process.env.BASE_URL, "nur lokal: das Formular wird mit einem nachgestellten Dienst geprüft");
  const sent = [];
  await page.addInitScript(() => { window.KVV_FEEDBACK = "https://formular.test"; });
  const cors = { "Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "*" };
  await page.route("https://formular.test/**", async r => {
    if (r.request().method() === "OPTIONS") return r.fulfill({ status: 204, headers: cors });
    if (r.request().url().endsWith("/api/challenge")) return r.fulfill({ json: { token: "t", salt: "s", bits: 4 }, headers: cors });
    sent.push(r.request().postDataJSON());
    return r.fulfill({ json: { ok: true }, headers: cors });
  });
  await open(page);
  await expect(page.locator(".foot a[href='https://www.ralf-schmid.de/blog/2026-12-23-bahn-joehlingen/']")).toBeVisible();
  await expect(page.locator("#feedback summary")).toBeVisible();
  await expect(page.locator("#fbForm")).toBeHidden();
  for (const link of ["#navFb", "#fbFootLink"]) {  // zweiter Klick auf denselben Anker muss auch oeffnen
    await page.click(link);
    await expect(page.locator("#fbText"), link).toBeVisible();
    await page.locator("#feedback summary").click();
    await expect(page.locator("#fbForm")).toBeHidden();
  }
  await page.click("#navFb");
  await page.fill("#fbText", "Testnachricht aus dem Browser-Test");
  await page.click("#fbSend");
  await expect(page.locator("#fbDone")).toBeVisible();
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ kind: "idee", text: "Testnachricht aus dem Browser-Test", token: "t" });
});

test("Achsen: alle Beschriftungen da, lesbar, ohne Überlappung", async ({ page, isMobile }) => {
  const { von, bis, sample } = soll();
  await openAll(page);
  await setRange(page, von, bis);
  const day = iso => { const [, m, d] = iso.split("-"); return `${WD[(new Date(iso + "T12:00Z").getUTCDay() + 6) % 7]} ${d}.${m}.`; };
  for (const id of ["chDaily", "chWeek", "chHour", "chWd", "chHist"]) {
    const { ys } = await readChart(page, id);
    expect(ys, `${id} y-Achse`).toHaveLength(5);
    expect(parseFloat(ys[0]), `${id} beginnt bei 0`).toBe(0);
    if (id !== "chHist") for (const y of ys) expect(y, `${id} Einheit`).toMatch(/ %$/);
  }
  const xs = async id => (await readChart(page, id)).xs.map(t => t.s);
  expect((await xs("chDaily")).map(s => s.replace("*", ""))).toEqual(Object.keys(sample.day).sort().map(day));
  expect(await xs("chWeek")).toEqual(Object.keys(sample.week).sort().map(k => "Wo. " + day(k).slice(3)));
  const range = ks => { const n = ks.map(Number), a = Math.min(...n); return Array.from({ length: Math.max(...n) - a + 1 }, (_, i) => a + i); };
  expect(await xs("chWd")).toEqual(range(Object.keys(sample.wd)).map(i => WD[i]));
  // Stunden: am Handy darf gleichmaessig ausgeduennt werden (jede 2.), am Desktop steht jede
  const hours = range(Object.keys(sample.h)).map(String), thin = n => hours.filter((_, i) => i % n === 0);
  for (const id of ["chHour", "chHeat"]) expect(isMobile ? [thin(1), thin(2), thin(3)] : [hours], id).toContainEqual(await xs(id));
  const heat = (await readChart(page, "chHeat")).all;
  for (const w of WD) expect(heat, "Heatmap Wochentag").toContain(w);
  const hist = ["≤0", ...Array.from({ length: 14 }, (_, i) => String(i + 1)), "≥15"];
  expect((await xs("chHist")).filter(Boolean), "Histogramm").toEqual(isMobile ? hist.filter(s => s !== "14") : hist);  // Handy: 14 weicht bewusst „≥15“
  const lead = (await readChart(page, "chLead")).all;
  for (const s of ["< 5 Min", "5–15 Min", "15–60 Min", "≥ 60 Min", "verschwunden", "nie gelistet"]) expect(lead.join("|")).toContain(s);
  const plan = (await readChart(page, "chPlan")).all;
  for (const s of [...Object.keys(sample.day).map(day), "0", "6", "12", "18", "24 Uhr"]) expect(plan, "Bildfahrplan").toContain(s);

  const bad = await page.evaluate(ids => ids.flatMap(id => {
    const ts = [...document.querySelectorAll(`#${id} svg text`)].filter(t => t.textContent).map(t => ({ s: t.textContent, r: t.getBoundingClientRect() }));
    const out = ts.filter(t => t.r.left < 0 || t.r.right > innerWidth || t.r.height < 9).map(t => `${id}: „${t.s}“ abgeschnitten oder zu klein`);
    ts.forEach((a, i) => ts.slice(i + 1).forEach(b => {
      const dx = Math.min(a.r.right, b.r.right) - Math.max(a.r.left, b.r.left), dy = Math.min(a.r.bottom, b.r.bottom) - Math.max(a.r.top, b.r.top);
      if (dx > 1 && dy > 4) out.push(`${id}: „${a.s}“ überlappt „${b.s}“`);
    }));
    return out;
  }), CHARTS);
  expect(bad).toEqual([]);
});

test("Ursachen: Züge der DB getrennt von den AVG-Meldungen, gleich wie im Bericht", async ({ page }) => {
  const { bis, tage } = soll(), a = tage.avg;
  await openAll(page);
  await setRange(page, tage.von, bis);
  await expect(page.locator("#avgNote")).toContainText(`Von ${a.ausfall} gemessenen`);
  await expect(page.locator("#tbDbCause tbody tr")).toHaveCount(Object.keys(a.db_gruende).length);
  for (const [grund, n] of Object.entries(a.db_gruende)) {
    await expect(page.locator("#tbDbCause tbody tr", { hasText: grund }).locator("td").last()).toHaveText(String(n));
  }
  expect(tage.label.some(s => s.includes(" · KVV: ")), "Testdaten enthalten einen KVV-Hinweis zur S4").toBe(true);
  expect(await page.evaluate(() => [...new Set(DATA.trips.filter(r => OUT.has(r.state)).map(r => avgLabel(r.avg)))].sort())).toEqual(tage.label);
});

test("Intervall nach Tagen: gleich wie im Bericht, erst ab 5 Messtagen", async ({ page }) => {
  const { von, bis, tage } = soll();
  await openAll(page);
  await setRange(page, von, bis);
  await expect(page.locator("#kpis")).not.toContainText("nach Tagen");
  await setRange(page, tage.von, bis);
  await expect(page.locator("#kpis .lead .ci")).toContainText(`nach Tagen ${tage.ci[0]}`);
  await expect(page.locator("#kpis .facts dd").first()).toContainText(`nach Tagen ${tage.ci[1]}`);
});

test("Stunden ohne Fahrten bleiben als leere Lücke stehen", async ({ page }) => {
  const { gap } = soll();
  expect(gap, "Quelle enthält keine Auswahl mit Stunden ohne Fahrten").not.toBeNull();
  await openAll(page);
  await setRange(page, gap.day, gap.day);
  await page.selectOption("#fDir", gap.dirc);
  await page.selectOption("#fLine", gap.line);
  const hs = Object.keys(gap.h).map(Number), h0 = Math.min(...hs), n = Math.max(...hs) - h0 + 1;
  const { bars, xs } = await readChart(page, "chHour");
  expect(bars, "ein Platz je Stunde, auch ohne Fahrten").toHaveLength(n);
  const slot = xs.length > 1 ? (xs[1].x - xs[0].x) / (Number(xs[1].s) - Number(xs[0].s)) : null;
  for (let i = 0; i < n; i++) {
    const g = gap.h[h0 + i];
    if (!g || !g.prob) expect(bars[i].empty, `Stunde ${h0 + i}: kein Balken`).toBe(true);
    else expect(bars[i].cx, `Stunde ${h0 + i}: Balken am richtigen Platz`).toBeCloseTo(xs[0].x + i * slot, 0);
  }
  const rows = await tableRows(page, "tbHour");
  const cells = await page.evaluate(() => [...document.querySelectorAll("#chHeat rect")].map(r => r.getAttribute("fill")));
  const wd = (new Date(gap.day + "T12:00Z").getUTCDay() + 6) % 7;
  for (const h of gap.empty) {
    expect(rows[h - h0], `Tabelle Stunde ${h}`).toEqual([String(h), "0", "0", "–", "–"]);
    expect(cells[wd * n + h - h0], `Heatmap Stunde ${h}: leer, nicht 0 %`).toBe("transparent");
  }
});

test("Werte in den Diagrammen stimmen mit der Datenquelle überein", async ({ page }) => {
  const { von, bis, sample: s } = soll();
  await openAll(page);
  await setRange(page, von, bis);
  const near = (got, want, max, what) => expect(Math.abs(got - want), `${what}: gezeichnet ${got?.toFixed(2)}, Quelle ${want.toFixed(2)}`).toBeLessThanOrEqual(max * .006);

  await expect(page.locator("#kpis .big")).toHaveText(ontime(s.total.pct));
  await page.locator("#kpis .facts").scrollIntoViewIfNeeded();
  const fact = i => page.locator("#kpis .facts dd").nth(i);
  await expect(fact(0)).toContainText(pct(s.total.canc_pct));
  await expect(fact(1)).toContainText(s.total.avg.toFixed(1).replace(".", ",") + " Min");
  await expect(fact(2)).toContainText(s.total.n.toLocaleString("de-DE"));

  for (const [id, tb, key] of [["chHour", "tbHour", "h"], ["chWd", "tbWd", "wd"]]) {
    const c = await readChart(page, id), ks = Object.keys(s[key]).map(Number), k0 = Math.min(...ks), rows = await tableRows(page, tb);
    expect(c.bars.length).toBe(Math.max(...ks) - k0 + 1);
    c.bars.forEach((b, i) => {
      const e = s[key][k0 + i] || { base: 0, prob: 0, pct: null };
      near(b.empty ? 0 : b.top, e.pct || 0, c.max, `${id} ${k0 + i}`);
      expect(rows[i].slice(1, 4), `${tb} ${k0 + i}`).toEqual([String(e.base), String(e.prob), pct(e.pct)]);
    });
  }
  const d = await readChart(page, "chDaily"), days = Object.keys(s.day).sort(), dt = await tableRows(page, "tbDaily");
  days.forEach((k, i) => {
    const e = s.day[k], tops = d.bars.filter(b => Math.abs(b.cx - d.xs[i].x) < 2).map(b => b.top);
    near(tops.length ? Math.max(...tops) : 0, e.pct || 0, d.max, `chDaily ${k}`);
    expect(dt[i].slice(1, 6), `tbDaily ${k}`).toEqual([e.n, e.base, e.spaet - e.ab6, e.ab6, e.canc].map(String));
  });
  const w = await readChart(page, "chWeek");
  Object.keys(s.week).sort().filter(k => s.week[k].base).forEach((k, i) => near(w.dots[i].v, s.week[k].pct, w.max, `chWeek ${k}`));
  const h = await readChart(page, "chHist");
  h.bars.forEach((b, i) => near(b.empty ? 0 : b.top, s.hist[i], h.max, `chHist ${i}`));
  const lead = await readChart(page, "chLead");
  expect(lead.all.filter(t => /^\d+$/.test(t)).map(Number), "chLead").toEqual(s.lead);
  const lw = lead.bars.map(b => b.w), ln = s.lead.filter(Boolean);
  lw.forEach((v, i) => expect(v / Math.max(...lw), `chLead Balken ${i}`).toBeCloseTo(ln[i] / Math.max(...ln), 1));

  // Heatmap: jede Zelle ueber ihren Tooltip
  const heat = await page.evaluate(() => {
    const hs = [...document.querySelectorAll("#chHeat rect")], out = {};
    for (const r of hs) {
      document.querySelector("#tip").innerHTML = "";
      r.dispatchEvent(new PointerEvent("pointermove", { clientX: 5, clientY: 5 }));
      const t = document.querySelector("#tip"), m = /^(..), (\d+):/.exec(t.textContent);
      if (m) out[`${["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"].indexOf(m[1])}|${m[2]}`] = [...t.querySelectorAll(".r span:last-child")].slice(0, 3).map(x => x.textContent);
    }
    return out;
  });
  expect(heat).toEqual(Object.fromEntries(Object.entries(s.heat).map(([k, e]) => [k, [String(e.base), String(e.prob), e.base ? pct(e.pct) : "nur unklare Fahrten"]])));

  // Bildfahrplan: Zahl der Marken je Klasse
  const marks = await page.evaluate(() => {
    const css = v => getComputedStyle(document.querySelector(".viz-root")).getPropertyValue(v).trim();
    const cnt = p => (p.getAttribute("d").match(/M/g) || []).length, ps = [...document.querySelectorAll("#chPlan svg > path")];
    const by = (a, v) => ps.filter(p => p.getAttribute(a) === css(v)).reduce((n, p) => n + cnt(p), 0);
    return { ok: by("fill", "--calm"), d3: by("fill", "--o1"), d6: by("fill", "--o2"), na: by("fill", "--na"), out: by("stroke", "--o3") };
  });
  expect(marks).toEqual({ ok: 0, d3: 0, d6: 0, na: 0, out: 0, ...s.plan });
});

for (const sel of [...GROWING.map(id => "#" + id), "#chPlan", "#kpis > :has(.bar)"]) test(`Animation läuft bei jedem Hereinscrollen erneut: ${sel}`, async ({ page }) => {
  await openAll(page);
  // Fortschritt 0 = Start, 1 = fertig; dass dazwischen animiert wird, melden die Transition-Ereignisse (unabhaengig von der Framerate)
  const replay = sel => page.evaluate(async sel => {
    const root = document.querySelector(sel), wait = ms => new Promise(r => setTimeout(r, ms));
    const clip = root.id === "chPlan" ? root.querySelector("svg") : root.querySelector(".bar");
    const grow = [...root.querySelectorAll(".grow")].filter(p => p.getAttribute("d"));
    const progress = () => {
      if (clip) {  // inset(-20px 100% -20px -20px) -> inset(-20px); dazwischen Prozent, Pixel oder calc() an zweiter Stelle
        const m = /^inset\(\S+ (?:calc\()?(-?[\d.]+)%/.exec(getComputedStyle(clip).clipPath);
        return m ? 1 - m[1] / 100 : 1;
      }
      return Math.min(...grow.map(p => { const t = getComputedStyle(p).transform; if (t === "none") return 1; const m = new DOMMatrix(t); return Math.min(m.a, m.d); }));
    };
    const y = root.getBoundingClientRect().top + scrollY, away = y > document.documentElement.scrollHeight / 2 ? 0 : document.documentElement.scrollHeight;
    scrollTo({ top: away, behavior: "instant" }); await wait(300);
    const start = progress(), ms = [];
    root.addEventListener("transitionend", e => /transform|clip-path/.test(e.propertyName) && ms.push(e.elapsedTime * 1000));
    scrollTo({ top: y - innerHeight / 3, behavior: "instant" });
    for (const t0 = performance.now(); performance.now() - t0 < 8000 && !(ms.length && progress() > .9999);) await wait(50);
    return { start, ms: Math.max(0, ...ms), end: progress() };
  }, sel);
  for (const round of [1, 2]) {
    const r = await replay(sel);
    expect(r.start, `Durchgang ${round}: außerhalb des Bildes zurückgesetzt`).toBeLessThan(.02);
    expect(r.ms, `Durchgang ${round}: Dauer der Animation in ms`).toBeGreaterThan(300);
    expect(r.end, `Durchgang ${round}: endet vollständig`).toBeCloseTo(1, 2);
  }
});

test("keine Fehler in der Konsole und keine fehlgeschlagenen Abrufe", async ({ page }) => {
  const errs = [];
  page.on("console", m => m.type() === "error" && errs.push("console: " + m.text()));
  page.on("pageerror", e => errs.push("pageerror: " + e.message));
  page.on("requestfailed", r => errs.push("requestfailed: " + r.url()));
  page.on("response", r => r.status() >= 400 && errs.push(`HTTP ${r.status()}: ${r.url()}`));
  await openAll(page);
  for (const [id, v] of [["#fDir", "H"], ["#fDir", ""], ["#fDays", "free"], ["#fDays", ""], ["#fRange", "7"], ["#fState", ""]]) await page.selectOption(id, v);
  for (const t of ["dark", "light", "auto"]) await page.click(`[data-theme-set=${t}]`);
  await page.click("button.sort >> nth=1");
  await page.evaluate(async () => { for (let y = 0; y < document.documentElement.scrollHeight; y += 500) { scrollTo(0, y); await new Promise(r => setTimeout(r, 40)); } });
  expect(errs).toEqual([]);
});

test("neueste Daten sind jünger als 15 Minuten", async ({ page }) => {
  let data;
  page.on("response", async r => { if (/data\.json|api\/data/.test(r.url())) data = r.json(); });
  await openAll(page);
  const stand = /Stand (\d\d)\.(\d\d)\.(\d{4}) (\d\d:\d\d)/.exec(await page.locator("#sub").textContent());
  expect(stand, "Seite nennt keinen Stand").not.toBeNull();
  const d = await data, now = Date.now() / 1e3, last = d.days[d.days.length - 1];
  expect(d.meta.stand, "angezeigter Stand = Stand der Daten").toBe(`${stand[1]}.${stand[2]}.${stand[3]} ${stand[4]}`);
  expect((now - last.computed_at) / 60, "Alter der Berechnung in Min").toBeLessThan(15);
  // Der Stand sagt nur, wann gerechnet wurde. Alter der Messung: zwei Obergrenzen, die kleinere zaehlt.
  const at = (day, t) => new Date(`${day}T${t}:00${new Intl.DateTimeFormat("en", { timeZone: "Europe/Berlin", timeZoneName: "longOffset" }).formatToParts(new Date(day + "T12:00Z")).find(p => p.type === "timeZoneName").value.slice(3) || "Z"}`) / 1e3;
  const t0 = at(last.day, "00:00"), t1 = Math.min(last.computed_at - 300, t0 + 86400);
  const byGaps = (now - t1) + (1 - last.coverage / 100) * (t1 - t0);  // alle Luecken des Tages ans Ende gelegt
  const driven = d.trips.filter(t => t.state === "gefahren").map(t => at(t.day, t.t) + (t.delay || 0) * 60 - 120);  // zuletzt gelistet fruehestens 2 Min vor Abfahrt
  const age = Math.min(byGaps, now - Math.max(...driven)) / 60;
  expect(age, "Alter der letzten Messung in Min (Obergrenze)").toBeLessThan(15);
});

/* Schneller Filterwechsel. Der Test haelt jeden Datenabruf fest und beantwortet ihn, wann und wie er will.
   Die oeffentliche Seite filtert im Browser ohne Abruf; dort muss dasselbe Ergebnis ohne Zutun stehen. */
async function twoChanges(page) {
  const { von, bis } = soll(), held = [], errs = [];
  await openAll(page);
  page.on("pageerror", e => errs.push(e.message));
  await page.route("**/api/data*", route => { held.push(route); });
  const direct = await page.evaluate(() => !!window.KVV_SRC);
  const arrived = n => direct ? null : expect.poll(() => held.length, "Zahl der Abrufe").toBe(n);
  await page.evaluate(([a, b]) => { document.querySelector("#fFrom").value = a; document.querySelector("#fTo").value = b; }, [von, bis]);
  await page.selectOption("#fRange", "custom");  // 1. Wahl: drei Tage
  await arrived(1);
  await page.fill("#fFrom", bis);                // 2. Wahl: nur der letzte Tag
  await arrived(2);
  const answer = how => async i => {
    if (!direct) await (how === "ok" ? held[i].fulfill({ response: await held[i].fetch() }) : how === "500" ? held[i].fulfill({ status: 500, body: "kaputt" }) : held[i].abort());
    await page.waitForTimeout(250);              // Zeit, in der eine falsche Antwort die Anzeige ueberschreiben wuerde
  };
  return { bis, errs, direct, arrived, ok: answer("ok"), http500: answer("500"), offline: answer("offline") };
}
async function expectOnlyDay(page, day, what, n = soll().sample.day[day].n) {
  const de = day.split("-").reverse().join(".");
  await expect(page.locator("#sub"), what).toContainText(`${de} bis ${de}, ${n} Fahrten`);
  expect((await tableRows(page, "tbDaily")).map(r => [r[0].slice(3), r[1]]), what).toEqual([[de.slice(0, 6), String(n)]]);
}

test("Filterwechsel: ältere Antwort überschreibt die neuere Auswahl nicht", async ({ page }) => {
  const net = await twoChanges(page);
  await net.ok(1);
  await expectOnlyDay(page, net.bis, "neuere Antwort da");
  await net.ok(0);
  await expectOnlyDay(page, net.bis, "ältere Antwort kam danach");
});

test("Filterwechsel: ältere Antwort erscheint auch nicht vorübergehend", async ({ page }) => {
  const net = await twoChanges(page);
  if (!net.direct) {
    await net.ok(0);
    await expect(page.locator("#sub"), "Auswahl lädt noch").toHaveText("Lade Daten …");
  }
  await net.ok(1);
  await expectOnlyDay(page, net.bis, "neuere Antwort da");
});

for (const how of ["http500", "offline"]) test(`Filterwechsel: Fehler eines älteren Abrufs stört nicht (${how})`, async ({ page }) => {
  const net = await twoChanges(page);
  await net.ok(1);
  await net[how](0);
  await expectOnlyDay(page, net.bis, "älterer Abruf schlug danach fehl");
  expect(net.errs).toEqual([]);
});

for (const how of ["http500", "offline"]) test(`Filterwechsel: Fehler des aktuellen Abrufs wird gemeldet (${how})`, async ({ page }) => {
  const net = await twoChanges(page);
  await net[how](1);
  if (net.direct) return expectOnlyDay(page, net.bis, "ohne Abruf");
  await expect(page.locator("#sub")).toContainText(/Fehler beim Laden|ließen sich nicht laden/);
  await net.ok(0);
  await expect(page.locator("#sub"), "ältere Antwort verdeckt den Fehler nicht").toContainText(/Fehler beim Laden|ließen sich nicht laden/);
  expect(net.errs).toEqual([]);
});

test("Filterwechsel: Richtung, während des Ladens gewählt, gilt für die neuen Daten", async ({ page }) => {
  const net = await twoChanges(page);
  await page.selectOption("#fDir", "H");
  await net.ok(1);
  await net.ok(0);
  await expectOnlyDay(page, net.bis, "nur Richtung Karlsruhe", soll().dayH[net.bis]);
});

// Alles, was die Seite neu zeichnet, ohne Daten zu laden
const REDRAW = {
  Richtung: page => page.selectOption("#fDir", "H"),
  Farbschema: async page => { for (const t of ["dark", "light"]) await page.click(`[data-theme-set=${t}]`); },
  Fensterbreite: async page => { const v = page.viewportSize(); await page.setViewportSize({ ...v, width: v.width - 20 }); await page.waitForTimeout(300); },
};
test("Ladehinweis bleibt stehen, wenn während des Ladens neu gezeichnet wird", async ({ page }) => {
  const net = await twoChanges(page);
  for (const [name, redraw] of Object.entries(REDRAW)) {
    await redraw(page);
    if (!net.direct) await expect(page.locator("#sub"), name).toHaveText("Lade Daten …", { timeout: 1000 });
  }
  await net.ok(1);
  await expectOnlyDay(page, net.bis, "nach dem Laden", soll().dayH[net.bis]);
});

test("Fehlermeldung bleibt bis zum nächsten erfolgreichen Laden stehen", async ({ page }) => {
  const net = await twoChanges(page);
  await net.http500(1);
  for (const [name, redraw] of Object.entries(REDRAW)) {
    await redraw(page);
    if (!net.direct) await expect(page.locator("#sub"), name).toHaveText("Fehler beim Laden: kaputt", { timeout: 1000 });
  }
  await page.fill("#fFrom", soll().von);
  await net.arrived(3);
  await net.ok(2);
  const de = d => d.split("-").reverse().join(".");
  await expect(page.locator("#sub")).toContainText(`${de(soll().von)} bis ${de(net.bis)}, ${Object.values(soll().dayH).reduce((a, b) => a + b)} Fahrten`);
});
