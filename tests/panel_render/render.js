// Render the panel in headless Chromium with a fake hass and print a JSON report.
//
//   node render.js <panel.js> [screenshot dir]
//
// Each run renders every view of the page and records page errors, console errors, the
// visible text and whether the page scrolls sideways. With a directory, a
// full-page screenshot of every view is saved there. When Playwright cannot
// start a browser the report is {"skip": reason}.
const fs = require("fs");
const path = require("path");
const { build, hass, NOW, TZ } = require("./fake.js");

const PANEL = process.argv[2];
const OUT = process.argv[3] || null;
// Every state of the one page: the default, each range and view, and every drawer open.
const VIEWS = [
  ["page", {}],
  ["weeks", { state: { _range: "weeks" } }],
  ["months", { state: { _range: "months" } }],
  ["plan", { state: { _view: "plan" } }],
  ["hours", { state: { _lens: "hours", _recent: true } }],
  ["rates", { state: { _lens: "rates" } }],
  ["power", { state: { _lens: "power" } }],
  ["open", { open: true }],
];

const THEMES = {
  light: `--primary-color:#03a9f4; --primary-background-color:#fafafa; --secondary-background-color:#e5e5e5; --card-background-color:#ffffff;
    --primary-text-color:#212121; --secondary-text-color:#727272; --divider-color:rgba(0,0,0,.12); --text-primary-color:#fff;
    --success-color:#43a047; --warning-color:#ffa600; --error-color:#db4437; --info-color:#039be5;`,
  dark: `--primary-color:#03a9f4; --primary-background-color:#111111; --secondary-background-color:#202020; --card-background-color:#1c1c1c;
    --primary-text-color:#e1e1e1; --secondary-text-color:#9b9b9b; --divider-color:rgba(225,225,225,.12); --text-primary-color:#fff;
    --success-color:#43a047; --warning-color:#ffa600; --error-color:#db4437; --info-color:#039be5;`,
};

const RUNS = [
  { name: "light-1280", scenario: "mature", width: 1280 },
  { name: "dark-1280", scenario: "mature", width: 1280, dark: true },
  { name: "phone-390", scenario: "mature", width: 390 },
  { name: "celsius-1280", scenario: "mature", width: 1280, celsius: true },
  { name: "fresh-1280", scenario: "fresh", width: 1280 },
  // The house changed: the before-and-after cards, with a result and before one.
  { name: "checkpoint-1280", scenario: "checkpoint", width: 1280 },
  { name: "checkpoint-early-390", scenario: "checkpoint-early", width: 390 },
  // about:blank denies localStorage, which the panel must survive.
  { name: "fresh-phone-390", scenario: "fresh", width: 390, dark: true, celsius: true, noStorage: true },
];

function page(dark) {
  return `<!doctype html><html><head><meta charset="utf-8"><style>
    html, body { margin: 0; background: var(--primary-background-color); }
    :root { ${dark ? THEMES.dark : THEMES.light} font-family: Roboto, "Helvetica Neue", Arial, sans-serif; }
  </style></head><body></body></html>`;
}

async function run(browser, src, r) {
  const ctx = await browser.newContext({ viewport: { width: r.width, height: 900 }, deviceScaleFactor: 1, timezoneId: TZ, colorScheme: r.dark ? "dark" : "light" });
  const pg = await ctx.newPage();
  await pg.clock.setFixedTime(new Date(NOW));
  const errors = [];
  pg.on("pageerror", (e) => errors.push(String(e)));
  pg.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  if (r.noStorage) await pg.setContent(page(r.dark));
  else {
    await pg.route("http://hpo.test/**", (route) => route.fulfill({ body: page(r.dark), contentType: "text/html" }));
    await pg.goto("http://hpo.test/");
  }
  await pg.addScriptTag({ content: src });
  const data = { dash: build(r.scenario), hass: hass(r.scenario, r) };
  await pg.evaluate(
    ({ data, narrow }) => {
      // Stand-in for Home Assistant's menu button: shows when narrow, records what it was given.
      customElements.define(
        "ha-menu-button",
        class extends HTMLElement {
          set hass(v) { this._hass = v; this.draw(); }
          set narrow(v) { this._narrow = v; this.draw(); }
          draw() {
            this.dataset.got = `${!!this._hass}:${this._narrow}`;
            this.textContent = this._narrow ? "☰" : "";
            this.style.cssText = "font-size:22px;width:40px;text-align:center";
          }
        }
      );
      const el = document.createElement("heatpump-optimizer-panel");
      document.body.appendChild(el);
      const h = data.hass;
      h.callWS = async (msg) => {
        window.__ws = msg;
        return data.dash;
      };
      h.callService = async (domain, service, body) => {
        window.__service = [domain, service, body.entity_id];
      };
      el.narrow = narrow;
      el.panel = { config: {} };
      el.hass = h;
      window.__el = el;
    },
    { data, narrow: r.width < 870 }
  );
  const root = pg.locator("heatpump-optimizer-panel");
  await pg.waitForFunction(() => {
    const m = window.__el.shadowRoot.querySelector("main");
    return m && m.querySelector(".card") && !m.textContent.includes("Loading");
  });
  const report = { name: r.name, views: {}, errors };
  report.title = await root.locator(".toolbar h1").textContent();
  report.menu = await root.locator("ha-menu-button").getAttribute("data-got");
  report.ws = await pg.evaluate(() => window.__ws);
  report.sections = await pg.evaluate(() => [...window.__el.shadowRoot.querySelectorAll("main section[id]")].map((e) => e.id));
  for (const [view, set] of VIEWS) {
    await pg.evaluate((set) => {
      const el = window.__el;
      Object.assign(el, { _range: "days", _lens: "cost", _recent: false, _view: "own" }, set.state || {});
      el._open.clear();
      el._render();
      if (set.open) {
        // Drawers are drawn when opened: open every one, then draw them.
        for (const dt of el.shadowRoot.querySelectorAll("main details[data-key]")) el._open.add(dt.dataset.key);
        el._render();
      }
    }, set);
    await pg.waitForTimeout(60);
    const info = await pg.evaluate(() => {
      const main = window.__el.shadowRoot.querySelector("main");
      const sec = (id) => (main.querySelector("#sec-" + id) || { innerText: "" }).innerText;
      return {
        text: main.innerText,
        now: (main.querySelector(".now") || { innerText: "" }).innerText,
        time: sec("time"),
        house: sec("house"),
        bill: sec("bill"),
        proof: sec("proof"),
        overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
        collisions: [...window.__el.shadowRoot.querySelectorAll("main svg.chart")].flatMap((svg) => { const t = [...svg.querySelectorAll("text.lab")].map((e) => [e.textContent, e.getBoundingClientRect()]); return t.flatMap(([a, r], i) => t.slice(i + 1).filter(([, q]) => r.width && q.width && r.left < q.right - 2 && q.left < r.right - 2 && r.top < q.bottom - 2 && q.top < r.bottom - 2).map(([b]) => a + " / " + b)); }),
        charts: main.querySelectorAll("svg.chart").length,
        crosshairs: [...main.querySelectorAll("svg[data-chart]")].map((e) => e.dataset.chart),
        smallest: Math.min(...[...window.__el.shadowRoot.querySelectorAll("main *")].filter((e) => e.childNodes.length && [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())).map((e) => parseFloat(getComputedStyle(e).fontSize))),
      };
    });
    if (OUT) await pg.screenshot({ path: path.join(OUT, `${r.name}-${view}.png`), fullPage: true });
    report.views[view] = info;
  }
  if (r.name === "light-1280") {
    await pg.evaluate(() => {
      const el = window.__el;
      Object.assign(el, { _range: "days", _lens: "cost" });
      el._open.clear();
      el._render();
    });
    // The range and the view are buttons that say which is pressed, and the choice is remembered.
    await root.locator('button[data-range="weeks"]').click();
    report.rangePressed = await root.locator('button[data-range="weeks"]').getAttribute("aria-pressed");
    report.storedRange = await pg.evaluate(() => localStorage.getItem("hpo.range"));
    await root.locator('button[data-lens="rates"]').click();
    report.lensPressed = await root.locator('button[data-lens="rates"]').getAttribute("aria-pressed");
    report.storedLens = await pg.evaluate(() => localStorage.getItem("hpo.lens"));
    await root.locator('button[data-range="days"]').click();
    // A drawer is empty until it is opened.
    const drawer = root.locator('details[data-key="today-plan"]');
    report.drawerBefore = await drawer.locator(".details-body").count();
    await drawer.locator("summary").click();
    await pg.waitForTimeout(120);
    report.drawerAfter = await root.locator('details[data-key="today-plan"] .details-body').count();
    // Keyboard: arrows move along a chart.
    const chart = root.locator('svg[data-chart="today"]');
    const before = await root.locator("#ro-today").textContent();
    await chart.focus();
    await chart.press("Home");
    await chart.press("ArrowRight");
    report.readoutMoved = (await root.locator("#ro-today").textContent()) !== before;
    report.crossShown = await root.locator('svg[data-chart="today"] .cross').getAttribute("visibility");
    // A re-render keeps the chart focused.
    await pg.evaluate(() => window.__el._render());
    report.focusKept = await pg.evaluate(() => (window.__el.shadowRoot.activeElement || {}).dataset?.chart || null);
    // A section link scrolls to its section.
    await root.locator('button[data-jump="bill"]').click();
    report.jumped = await pg.evaluate(() => Math.round(window.__el.shadowRoot.getElementById("sec-bill").getBoundingClientRect().top));
    // The control toggle calls the switch service.
    await root.locator("button[data-control]").click();
    report.service = await pg.evaluate(() => window.__service);
  }
  await ctx.close();
  return report;
}

(async () => {
  let chromium;
  try {
    ({ chromium } = require("playwright"));
  } catch (e) {
    console.log(JSON.stringify({ skip: "playwright is not installed for node" }));
    return;
  }
  let browser;
  try {
    browser = await chromium.launch();
  } catch (e) {
    console.log(JSON.stringify({ skip: `chromium did not start: ${String(e).split("\n")[0]}` }));
    return;
  }
  if (OUT) fs.mkdirSync(OUT, { recursive: true });
  const src = fs.readFileSync(PANEL, "utf8");
  const reports = [];
  for (const r of RUNS) reports.push(await run(browser, src, r));
  await browser.close();
  console.log(JSON.stringify({ runs: reports }));
})().catch((e) => {
  console.error(e);
  process.exit(1);
});
