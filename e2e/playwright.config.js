// Ziel: ohne BASE_URL eine synthetische DB (server.py), sonst NAS oder oeffentliche Seite. SOURCE = Quelle der Sollwerte.
const { defineConfig } = require("@playwright/test");
const os = require("os"), path = require("path");

const PORT = process.env.E2E_PORT || "8099";
const remote = process.env.BASE_URL;
const run = process.env.E2E_RUN = process.env.E2E_RUN || (remote ? new URL(remote).hostname : "lokal");  // je Ziel eigene Ergebnisse, Laeufe duerfen parallel sein
const db = path.join(os.tmpdir(), `kvv-e2e-${PORT}`, "bahn.sqlite");
const baseURL = remote || `http://127.0.0.1:${PORT}/`;
process.env.SOURCE = process.env.SOURCE || remote || db;

// "bot" im User-Agent: metrics.py zaehlt Testlaeufe gegen die oeffentliche Seite so nicht als Besucher
const UA = "Mozilla/5.0 (kvv-e2e-bot; HeadlessChrome) AppleWebKit/537.36";
const size = {
  desktop: { viewport: { width: 1280, height: 900 } },
  mobile: { viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 },
};

module.exports = defineConfig({
  testDir: ".",
  outputDir: `test-results/${run}`,
  timeout: 60_000,
  forbidOnly: true,
  retries: 0,
  workers: 2,
  fullyParallel: true,
  reporter: [["list"], ["json", { outputFile: `test-results/${run}.json` }]],
  use: { baseURL, userAgent: UA, locale: "de-DE", timezoneId: "Europe/Berlin" },
  projects: Object.keys(size).flatMap(s => ["light", "dark"].map(colorScheme => ({
    name: `${s}-${colorScheme}`, use: { browserName: "chromium", ...size[s], colorScheme },
  }))),
  webServer: remote ? undefined : {
    command: `python3 server.py ${PORT} "${path.dirname(db)}"`, url: baseURL, timeout: 90_000, reuseExistingServer: false,
  },
});
