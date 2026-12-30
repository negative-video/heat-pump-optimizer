/**
 * Heat Pump Optimizer: the sidebar panel.
 *
 * One custom element. Everything it shows comes from the integration's
 * dashboard websocket (coordinator_dashboard.py); the only entity it touches
 * is the Control switch. Payload temperatures are °F; tA() and tD() convert
 * them for a °C install. Charts are SVG strings drawn at the measured width,
 * so marks and text keep their real size at any width.
 */

const DOCS = "https://github.com/negative-video/heat-pump-optimizer/blob/main/docs/how-it-works.md";
const SETTINGS = "Configure → Energy, price & carbon";
const HOUR = 3600e3;
const NONE = "–";
const TABS = [
  ["home", "Home"],
  ["today", "Today"],
  ["house", "House"],
  ["energy", "Energy"],
  ["savings", "Savings"],
];
// Tab keys from before the rename, so a remembered choice still lands.
const OLD_TABS = { overview: "home", now: "today", model: "house", twin: "savings" };
const TRUSTED = ["good", "fair"];

// ── Basics ───────────────────────────────────────────────────────────

/** Escape HTML so payload strings never execute as markup. */
function esc(s) {
  if (s == null) return "";
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function num(v) {
  if (v == null || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function sum(xs) {
  return xs.reduce((s, v) => s + (v || 0), 0);
}

// ── Units and locale ─────────────────────────────────────────────────
// U holds the unit system and Intl formatters for the render in progress.

let U = null;
let OPEN = new Set(); // <details> and help lines the user opened
let VIEW = "own"; // which future the Today chart draws: "own" settings or the "plan"
let CHARTS = {}; // crosshair data of the charts in the render in progress
let FORMS = {}; // what is typed into each form, its message and state, kept across redraws

function context(hass) {
  const cfg = (hass && hass.config) || {};
  const loc = (hass && hass.locale) || {};
  const lang = loc.language || (hass && hass.language) || (typeof navigator !== "undefined" && navigator.language) || "en";
  const nf = loc.number_format;
  const nl = nf === "system" ? undefined : { comma_decimal: "en-US", decimal_comma: "de-DE", space_comma: "fr-FR" }[nf] || lang;
  let serverTz = cfg.time_zone || undefined;
  let zoneFmt = null;
  try {
    if (serverTz) {
      zoneFmt = new Intl.DateTimeFormat("en-US", {
        timeZone: serverTz, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric",
        hour: "numeric", minute: "numeric", second: "numeric",
      });
    }
  } catch (_e) {
    serverTz = undefined;
  }
  // Times show in the browser's zone unless the user chose the server's.
  const tz = loc.time_zone === "server" && zoneFmt ? serverTz : undefined;
  const tl = loc.time_format === "system" ? undefined : lang;
  let hour12 = loc.time_format === "12" ? true : loc.time_format === "24" ? false : null;
  if (hour12 === null) {
    try {
      hour12 = !!new Intl.DateTimeFormat(tl, { hour: "numeric" }).resolvedOptions().hour12;
    } catch (_e) {
      hour12 = false;
    }
  }
  const dt = (opts, zone = tz) => {
    try {
      return new Intl.DateTimeFormat(lang, { timeZone: zone, ...opts });
    } catch (_e) {
      return new Intl.DateTimeFormat("en", { timeZone: zone, ...opts });
    }
  };
  const clock = hour12 ? { hour: "numeric", minute: "2-digit", hour12: true } : { hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
  return {
    celsius: !!(cfg.unit_system && cfg.unit_system.temperature === "°C"),
    nl,
    grouping: nf !== "none",
    tz,
    zoneFmt,
    currency: cfg.currency || "USD",
    fTime: dt(clock),
    fTick: dt(hour12 ? { hour: "numeric", hour12: true } : clock),
    fWeekday: dt({ weekday: "short" }),
    fWeekdayTime: dt({ weekday: "short", ...clock }),
    fClockUtc: dt(clock, "UTC"),
    fDate: dt({ month: "short", day: "numeric" }, "UTC"),
    fWeekdayUtc: dt({ weekday: "short" }, "UTC"),
    fDayNum: dt({ day: "numeric" }, "UTC"),
    fMonth: dt({ month: "short" }, "UTC"),
    fMonthYear: dt({ month: "short", year: "numeric" }, "UTC"),
    nums: new Map(),
  };
}

function numFormat(digits, extra) {
  const key = digits + (extra ? JSON.stringify(extra) : "");
  let f = U.nums.get(key);
  if (!f) {
    f = new Intl.NumberFormat(U.nl, { minimumFractionDigits: digits, maximumFractionDigits: digits, useGrouping: U.grouping, ...extra });
    U.nums.set(key, f);
  }
  return f;
}
function fmt(v, d = 1) {
  const x = num(v);
  return x == null ? NONE : numFormat(d).format(x);
}
function signed(v, d = 1) {
  const x = num(v);
  return x == null ? NONE : numFormat(d, { signDisplay: "exceptZero" }).format(x);
}
function pct(v, d = 0) {
  return num(v) == null ? NONE : fmt(v, d) + "%";
}
function money(v, d = 2) {
  const x = num(v);
  if (x == null) return NONE;
  try {
    return numFormat(d, { style: "currency", currency: U.currency }).format(x);
  } catch (_e) {
    return fmt(x, d) + " " + esc(U.currency);
  }
}
function kwh(v, d) {
  const x = num(v);
  return x == null ? NONE : fmt(x, d ?? (Math.abs(x) < 10 ? 1 : 0)) + " kWh";
}
function co2(g) {
  const x = num(g);
  if (x == null) return NONE;
  return Math.abs(x) >= 1000 ? `${fmt(x / 1000, 1)} kg CO₂` : `${fmt(x, 0)} g CO₂`;
}

/** An absolute temperature from the payload (°F) in the user's unit. */
function tA(f) {
  const x = num(f);
  return x == null ? null : U.celsius ? ((x - 32) * 5) / 9 : x;
}
/** A temperature difference or rate (°F, °F/h) in the user's unit: no offset. */
function tD(f) {
  const x = num(f);
  return x == null ? null : U.celsius ? (x * 5) / 9 : x;
}
/** A per-°F quantity (kWh per degree-day, BTU/h per degree) per user degree. */
function perDegree(v) {
  const x = num(v);
  return x == null ? null : U.celsius ? x * 1.8 : x;
}
function unitName() {
  return U.celsius ? "°C" : "°F";
}
function temp(f, d = 1) {
  const v = tA(f);
  return v == null ? NONE : fmt(v, d) + "°";
}
function tempDiff(f, d = 1, sign = false) {
  const v = tD(f);
  return v == null ? NONE : (sign ? signed(v, d) : fmt(v, d)) + "°";
}
/** Setpoints read best whole in °F and to a tenth in °C. */
function setpoint(f) {
  return temp(f, U.celsius ? 1 : 0);
}

function clock(ms) {
  return Number.isFinite(ms) ? U.fTime.format(ms) : NONE;
}
/** A time of day given as minutes after local midnight ("10:30 PM"). */
function minuteOfDay(m) {
  return Number.isFinite(m) ? U.fClockUtc.format(Date.UTC(2000, 0, 1, 0, m)) : NONE;
}
/** Wall clock minus UTC at an instant, in the server's zone or the browser's. */
function zoneOffset(ms, server) {
  if (!server || !U.zoneFmt) return -new Date(ms).getTimezoneOffset() * 60e3;
  const p = {};
  for (const x of U.zoneFmt.formatToParts(ms)) p[x.type] = x.value;
  return Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour % 24, +p.minute, +p.second) - Math.floor(ms / 1000) * 1000;
}
/** A server-local stamp ("YYYY-MM-DDTHH[:MM]", the archive's) as an instant. */
function stampMs(s) {
  const m = /^(\d{4})-(\d\d)-(\d\d)(?:T(\d\d)(?::(\d\d))?)?/.exec(s || "");
  if (!m) return NaN;
  const wall = Date.UTC(+m[1], +m[2] - 1, +m[3], +(m[4] || 0), +(m[5] || 0));
  return wall - zoneOffset(wall - zoneOffset(wall, true), true);
}
/** A date ("YYYY-MM-DD") at noon UTC, for the date-only formatters. */
function dateMs(s) {
  const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(s || "");
  return m ? Date.UTC(+m[1], +m[2] - 1, +m[3], 12) : NaN;
}
function hourOf(ms) {
  return new Date(ms + zoneOffset(ms, !!U.tz)).getUTCHours();
}
/** "Tue 10": the weekday, then the day of the month. */
function dayLabel(s) {
  const ms = dateMs(s);
  return Number.isFinite(ms) ? `${U.fWeekdayUtc.format(ms)} ${U.fDayNum.format(ms)}` : NONE;
}
function dateLabel(s) {
  const ms = dateMs(s);
  return Number.isFinite(ms) ? U.fDate.format(ms) : NONE;
}
function plural(n, one, many) {
  return `${fmt(n, 0)} ${Math.round(n) === 1 ? one : many}`;
}

// ── Payload helpers ──────────────────────────────────────────────────

function entries(d, key = "entries") {
  return ((d.schedule && d.schedule[key]) || [])
    .map((e) => ({ s: Date.parse(e.start), e: Date.parse(e.end), v: num(e.target_temp), mode: e.mode, reason: e.reason || "" }))
    .filter((e) => Number.isFinite(e.s) && Number.isFinite(e.e));
}
function currentEntry(d, now = Date.now()) {
  const list = entries(d);
  return list.find((e) => e.s <= now && e.e > now) || null;
}
function isCooling(d) {
  const e = currentEntry(d);
  if (e && (e.mode === "cool" || e.mode === "heat")) return e.mode === "cool";
  const m = d.now && d.now.hvac_mode;
  if (m === "cool" || m === "heat") return m === "cool";
  return ((d.twin || {}).degree || {}).season === "cool";
}
/** The setpoint that matters in a [mode, heat, cool] row. */
function pickSetpoint(mode, heat, cool, cooling) {
  if (mode === "cool") return cool;
  if (mode === "heat") return heat;
  return cooling ? (cool ?? heat) : (heat ?? cool);
}
/** The next planned setpoint change: {t, v}, or null. */
function nextChange(d, now = Date.now()) {
  const list = entries(d);
  const cur = list.find((e) => e.s <= now && e.e > now);
  if (!cur) return null;
  const next = list.find((e) => e.s > now && e.v != null && e.v !== cur.v);
  return next ? { t: next.s, v: next.v } : null;
}
/** The archive's hourly rows, with the hour in progress at the end. */
function hourRows(d) {
  const rows = (d.hours || []).concat(d.recent && d.recent.hour ? [d.recent.hour] : []);
  return rows
    .map((h) => ({ key: h[0], t: stampMs(h[0]), in: num(h[1]), out: num(h[2]), heat: num(h[3]) || 0, cool: num(h[4]) || 0, aux: num(h[5]) || 0 }))
    .filter((r) => Number.isFinite(r.t));
}
function hasRate(d) {
  return num((d.now || {}).rate) != null || num((d.twin || {}).rate) != null;
}
function hasCo2(d) {
  return num((d.now || {}).co2_intensity) != null || num((d.twin || {}).co2) != null;
}
function twinReason(tw) {
  if (!tw) return "No twin data yet.";
  const fitNeed = num(tw.model && tw.model.days_needed) || 0;
  if (fitNeed > 0 && !tw.days) return `The twin needs about ${plural(fitNeed, "more day", "more days")} of data.`;
  if (tw.grade === "warming_up") return `Checking the twin against your meter: ${fmt(tw.days || 0, 0)} of ${fmt(tw.days_needed || 7, 0)} days.`;
  if (tw.grade === "idle") return "Too little heating or cooling lately to check the twin.";
  if (tw.grade === "poor") {
    const off = (v) => (num(v) == null ? 0 : Math.abs(v - 1));
    const [g, c, a] = [tw.gain, tw.comp_gain, tw.aux_gain];
    const how = (v, what) => `The twin's ${what} is ${fmt(off(v) * 100, 0)}% ${v > 1 ? "high" : "low"}. Figures hidden.`;
    if (off(c) > off(g) && off(c) >= off(a)) return how(c, "compressor");
    if (off(a) > off(g)) return how(a, "backup heat");
    if (num(g) != null) return how(g, "energy");
    return "The twin is too far from your meter. Figures hidden.";
  }
  return "";
}

// ── Geometry ─────────────────────────────────────────────────────────

function scale(d0, d1, r0, r1) {
  const k = (r1 - r0) / (d1 - d0 || 1);
  return (v) => r0 + (v - d0) * k;
}
function path(pts) {
  return pts.length ? "M" + pts.map((p) => p[0].toFixed(1) + " " + p[1].toFixed(1)).join("L") : "";
}
/** Step path: hold each value until the next point's x. */
function stepPath(pts) {
  if (!pts.length) return "";
  let s = "M" + pts[0][0].toFixed(1) + " " + pts[0][1].toFixed(1);
  for (let i = 1; i < pts.length; i++) s += "H" + pts[i][0].toFixed(1) + "V" + pts[i][1].toFixed(1);
  return s;
}
function niceTicks(lo, hi, target = 5) {
  const span = hi - lo;
  if (!(span > 0)) return [lo];
  const raw = span / target;
  const pow = Math.pow(10, Math.floor(Math.log10(raw)));
  const step = [1, 2, 5, 10].map((m) => m * pow).find((m) => m >= raw) || raw;
  const out = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9; v += step) out.push(+v.toFixed(6));
  return out;
}
function tickLabel(v) {
  const s = String(v);
  const i = s.indexOf(".");
  return fmt(v, i < 0 ? 0 : Math.min(2, s.length - i - 1));
}
/** Linear value at t in a time-sorted [[t, v]] series; null outside it. */
function lerpAt(pts, t) {
  if (!pts.length || t < pts[0][0] || t > pts[pts.length - 1][0]) return null;
  let i = 1;
  while (i < pts.length - 1 && pts[i][0] < t) i++;
  const [ta, va] = pts[i - 1] || pts[0];
  const [tb, vb] = pts[i] || pts[0];
  return tb === ta ? vb : va + ((vb - va) * (t - ta)) / (tb - ta);
}
/** Last value at or before t in a time-sorted [[t, v]] series. */
function stepAt(pts, t) {
  let ans = null;
  for (const [pt, v] of pts) {
    if (pt > t) break;
    ans = v;
  }
  return ans;
}
function rect(x, y, w, h, cls, title) {
  return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(0, w).toFixed(1)}" height="${Math.max(0, h).toFixed(1)}" class="${cls}">${title ? `<title>${esc(title)}</title>` : ""}</rect>`;
}
function hline(x1, x2, y, cls) {
  return `<line x1="${x1.toFixed(1)}" x2="${x2.toFixed(1)}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" class="${cls}"/>`;
}
function vline(x, y1, y2, cls) {
  return `<line x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="${y1.toFixed(1)}" y2="${y2.toFixed(1)}" class="${cls}"/>`;
}
function label(x, y, text, o = {}) {
  return `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}"${o.anchor ? ` text-anchor="${o.anchor}"` : ""}${o.cls ? ` class="${o.cls}"` : ""}>${esc(text)}</text>`;
}

// ── Component kit ────────────────────────────────────────────────────

function slug(s) {
  return String(s).toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "");
}

/**
 * A card: title, optional meta text, optional help line behind an info
 * toggle (help is trusted HTML; `docs` adds the how-it-works link).
 */
function card(title, body, o = {}) {
  const key = "help-" + (o.key || slug(title));
  const open = OPEN.has(key);
  const help = o.help
    ? `<button class="info" type="button" data-toggle="${key}" aria-expanded="${open}" aria-controls="${key}" aria-label="About ${esc(title)}" title="About this card">i</button>`
    : "";
  const helpLine = o.help
    ? `<p class="help" id="${key}"${open ? "" : " hidden"}>${o.help}${o.docs ? ` <a href="${DOCS}" target="_blank" rel="noreferrer">How it works</a>` : ""}</p>`
    : "";
  return `<section class="card ${o.cls || ""}"><div class="card-head"><h2>${esc(title)}</h2>${o.meta ? `<span class="meta">${o.meta}</span>` : ""}${help}</div>${helpLine}${body}</section>`;
}
/** The one stat tile. `value` is formatted HTML. */
function tile(name, value, o = {}) {
  return `<div class="tile"><div class="tile-label">${esc(name)}</div><div class="tile-value">${value}${o.unit ? `<small>${esc(o.unit)}</small>` : ""}</div>${o.sub ? `<div class="tile-sub">${o.sub}</div>` : ""}</div>`;
}
function tiles(list) {
  return `<section class="card tiles">${list.filter(Boolean).join("")}</section>`;
}
function legend(items) {
  const xs = items.filter(Boolean);
  return xs.length ? `<div class="legend">${xs.map(([k, l]) => `<span><i class="key ${k}"></i>${esc(l)}</span>`).join("")}</div>` : "";
}
function empty(text) {
  return `<p class="empty">${esc(text)}</p>`;
}
function note(html) {
  return html ? `<p class="note">${html}</p>` : "";
}
function details(key, summary, body, open = false) {
  const on = open ? !OPEN.has("shut-" + key) : OPEN.has(key);
  return `<details data-key="${key}"${open ? ' data-def="open"' : ""}${on ? " open" : ""}><summary>${esc(summary)}</summary><div class="details-body">${body}</div></details>`;
}
/** The drawer every tab ends with: one line of evidence, then the proof, closed. */
function howWeKnow(line, parts) {
  const xs = parts.filter(Boolean);
  if (!line && !xs.length) return "";
  return card("How we know", (line ? `<p class="evidence">${line}</p>` : "") + xs.map(([key, name, body]) => details(key, name, body)).join(""), { cls: "details-card" });
}
/** Cards two to a row, the odd one full width. Each maker takes its chart width. */
function flow(L, makers) {
  const ms = makers.filter(Boolean);
  let out = "";
  for (let i = 0; i < ms.length; i += 2) {
    out += i + 1 < ms.length ? `<div class="row r2">${ms[i](L.half)}${ms[i + 1](L.half)}</div>` : `<div class="row">${ms[i](L.full)}</div>`;
  }
  return out;
}
function progress(p) {
  const v = Math.max(0, Math.min(100, num(p) || 0));
  return `<span class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${v.toFixed(0)}"><i style="width:${v.toFixed(1)}%"></i></span>`;
}
/** A table that becomes a stacked list on a phone. Cells are HTML. */
function table(cols, rows, cls = "") {
  const c = cols.map((x) => (Array.isArray(x) ? x : [x, ""]));
  const body = rows
    .map((r) => {
      const cells = r.cells || r;
      return `<tr${r.cls ? ` class="${r.cls}"` : ""}>${cells.map((v, i) => `<td class="${c[i][1]}" data-label="${esc(c[i][0])}">${v}</td>`).join("")}</tr>`;
    })
    .join("");
  return `<div class="tbl-wrap"><table class="tbl ${cls}"><thead><tr>${c.map(([l, k]) => `<th class="${k}">${esc(l)}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table></div>`;
}

/**
 * The one chart frame: gridlines, tick labels, a unit label above each pane,
 * the x axis, and the crosshair when `stops` are given.
 *
 *   key     stable id; focus and the readout survive a re-render
 *   x       {lo, hi} numbers, {time: true, lo, hi} in ms, or {band: n}
 *           with tick(v) or tick(i) → label (a band tick may be [line, line2])
 *   panes   [{h, lo, hi, unit, ticks?, tick?, head?, marks(sx, sy, pane)}]
 *   over    (sx, panes) → SVG drawn across panes
 *   stops   (sx) → [[px, readout text]], sorted; rest is the resting text
 */
function chart(o) {
  const W = o.W;
  const L = o.ml ?? 44;
  const R = W - (o.mr ?? 10);
  const x = o.x;
  const sx = x.band != null ? (i) => L + (i * (R - L)) / Math.max(1, x.band) : scale(x.lo, x.hi, L, R);
  const parts = [];
  let cur = 0;
  const panes = o.panes.map((p) => {
    const top = cur + (p.head ?? 24);
    const bot = top + p.h;
    cur = bot + 12;
    return { ...p, top, bot, L, R, sy: scale(p.lo, p.hi, bot, top) };
  });
  const first = panes[0].top;
  const axisY = panes[panes.length - 1].bot;
  for (const p of panes) {
    const ticks = p.ticks || niceTicks(p.lo, p.hi, Math.max(4, Math.round(p.h / 44)));
    for (const v of ticks) {
      const y = p.sy(v);
      parts.push(hline(L, R, y, v === 0 && p.lo < 0 ? "axis" : "grid"));
      parts.push(label(L - 6, y + 4, (p.tick || tickLabel)(v), { anchor: "end" }));
    }
    if (p.unit) parts.push(label(0, p.top - 10, p.unit, { cls: "unit" }));
  }
  let bottom = axisY + 18;
  if (x.time) {
    for (const t of timeTicks(x.lo, x.hi, R - L)) {
      const px = sx(t);
      const midnight = hourOf(t) === 0;
      parts.push(vline(px, first, axisY, "grid"));
      parts.push(label(px, axisY + 15, midnight ? U.fWeekday.format(t) : U.fTick.format(t), { anchor: "middle", cls: midnight ? "strong" : "" }));
    }
  } else if (x.band != null) {
    const slot = (R - L) / Math.max(1, x.band);
    let last = -Infinity;
    for (let i = 0; i < x.band; i++) {
      const t = x.tick ? x.tick(i) : null;
      if (t == null) continue;
      const lines = Array.isArray(t) ? t : [t];
      const px = L + (i + 0.5) * slot;
      const w = Math.max(...lines.map((s) => String(s).length)) * 6.2 + 10;
      if (px - last < w) continue;
      last = px;
      lines.forEach((s, k) => parts.push(label(px, axisY + 15 + k * 13, s, { anchor: "middle", cls: k ? "" : x.strong && x.strong(i) ? "strong" : "" })));
      if (lines.length > 1) bottom = axisY + 31;
    }
  } else {
    for (const v of x.ticks || niceTicks(x.lo, x.hi, Math.max(3, Math.round((R - L) / 60)))) {
      const px = sx(v);
      if (o.xGrid !== false) parts.push(vline(px, first, axisY, "grid"));
      parts.push(label(px, axisY + 15, x.tick ? x.tick(v) : tickLabel(v), { anchor: "middle" }));
    }
  }
  parts.push(hline(L, R, axisY, "axis"));
  for (const p of panes) parts.push(p.marks(sx, p.sy, p));
  if (o.over) parts.push(o.over(sx, panes));
  const H = bottom + 4;
  let readout = "";
  let focus = "";
  let name = o.label;
  if (o.stops) {
    name += ". Use the arrow keys to read values.";
    const stops = o.stops(sx);
    CHARTS[o.key] = { stops, rest: o.rest || "" };
    parts.push(`<line x1="0" x2="0" y1="${first}" y2="${axisY}" class="cross" visibility="hidden"/>`);
    readout = `<div class="readout" id="ro-${o.key}" aria-live="polite">${esc(o.rest || "")}</div>`;
    focus = ` tabindex="0" data-chart="${o.key}" aria-describedby="ro-${o.key}"`;
  }
  return `${readout}<svg class="chart" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(name)}"${focus}>${parts.join("")}</svg>`;
}

/** Hour ticks in the display zone, every 1 to 24 hours as the width allows. */
function timeTicks(lo, hi, px) {
  const per = (hi - lo) / HOUR / Math.max(1, px / 70);
  const step = [1, 2, 3, 6, 12, 24].find((s) => s >= per) || 24;
  const out = [];
  for (let t = Math.ceil(lo / HOUR) * HOUR; t <= hi; t += HOUR) if (hourOf(t) % step === 0) out.push(t);
  return out;
}

function dot(cx, cy, p) {
  return `<circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="${p.r || 4}" class="pt ${p.cls || ""}">${p.title ? `<title>${esc(p.title)}</title>` : ""}</circle>`;
}

/** The one scatter: points [{x, y, cls, r, title}], `under` draws bands and fits. */
function scatter(o) {
  return chart({
    key: o.key, W: o.W, label: o.label, ml: o.ml,
    x: { lo: o.x.lo, hi: o.x.hi, tick: o.x.tick, ticks: o.x.ticks },
    panes: [
      {
        h: o.h || 240, lo: o.y.lo, hi: o.y.hi, unit: o.y.unit, tick: o.y.tick,
        marks: (sx, sy, p) => (o.under ? o.under(sx, sy, p) : "") + o.points.map((q) => dot(sx(q.x), sy(q.y), q)).join(""),
      },
    ],
  });
}

/** The one diverging bar chart: rows [{v, tick, title}] around zero. */
function divergingBars(o) {
  const span = Math.max(o.min || 0.5, ...o.rows.map((r) => Math.abs(r.v))) * 1.15;
  return chart({
    key: o.key, W: o.W, label: o.label,
    x: { band: o.rows.length, tick: (i) => o.rows[i].tick },
    panes: [
      {
        h: o.h || 150, lo: -span, hi: span, unit: o.unit, tick: o.tick,
        marks: (sx, sy) =>
          o.rows
            .map((r, i) => {
              const bw = Math.max(2, Math.min(40, (sx(1) - sx(0)) * 0.7));
              const y0 = sy(0);
              const yv = sy(r.v);
              return rect(sx(i + 0.5) - bw / 2, Math.min(y0, yv), bw, Math.max(1, Math.abs(yv - y0)), r.v < 0 ? "neg" : "pos", r.title);
            })
            .join(""),
      },
    ],
  });
}

/**
 * The one stacked bar chart: rows [{tick, parts: [[value, cls, name]], read}],
 * an optional `line` ([value|null] per row) drawn across the bars, and a
 * crosshair that snaps to each bar.
 */
function stackedBars(o) {
  const rows = o.rows;
  const hi = Math.max(o.yMin || 1, ...rows.map((r) => sum(r.parts.map((p) => p[0]))), ...(o.line || []).map((v) => v || 0)) * 1.1;
  return chart({
    key: o.key, W: o.W, label: o.label,
    x: { band: Math.max(rows.length, o.slots || 0), tick: (i) => (rows[i] ? rows[i].tick : null), strong: o.strong },
    panes: [
      {
        h: o.h || 200, lo: 0, hi, unit: o.unit,
        marks: (sx, sy) => {
          const out = [];
          const slot = sx(1) - sx(0);
          const bw = Math.max(2, Math.min(o.maxBar || 40, slot * 0.7));
          rows.forEach((r, i) => {
            let base = 0;
            const cx = sx(i + 0.5);
            for (const [v, cls] of r.parts) {
              if (!(v > 0)) continue;
              out.push(rect(cx - bw / 2, sy(base + v), bw, Math.max(1, sy(base) - sy(base + v)), cls));
              base += v;
            }
            if (o.totals && base > 0) out.push(label(cx, sy(base) - 5, o.totals(base), { anchor: "middle" }));
          });
          if (o.line) {
            let seg = [];
            const flush = () => {
              if (seg.length > 1) out.push(`<path d="${path(seg)}" class="ln ${o.lineCls || "indoor"}"/>`);
              else if (seg.length === 1) out.push(dot(seg[0][0], seg[0][1], { r: 2.5, cls: o.lineDot || "indoor" }));
              seg = [];
            };
            o.line.forEach((v, i) => (v == null ? flush() : seg.push([sx(i + 0.5), sy(v)])));
            flush();
          }
          return out.join("");
        },
      },
    ],
    stops: (sx) => rows.map((r, i) => [sx(i + 0.5), r.read]),
    rest: o.rest || (rows.length ? rows[rows.length - 1].read : ""),
  });
}

// ── Home ─────────────────────────────────────────────────────────────

const STATUS = {
  watching: { word: "Watching", tone: "note", line: "Monitoring only. The thermostat is not changed." },
  learning: { word: "Learning", tone: "note", line: "Control is on. Setpoints start when the model has enough data." },
  controlling: { word: "Controlling", tone: "ok", line: "Setting the thermostat within your comfort range." },
  paused: { word: "Paused", tone: "warn", line: "The thermostat is following its own schedule." },
  overridden: { word: "Overridden", tone: "warn", line: "The thermostat was changed by hand. Control resumes after the grace period." },
};
const BASIS = {
  thermostat: "Forecast based on the thermostat's schedule.",
  plan: "Forecast based on the plan.",
  passive: "Forecast with the system off.",
};
const ACTION = { heating: "heating", preheating: "preheating", defrosting: "defrosting", cooling: "cooling", idle: "idle", fan: "fan only", off: "off", drying: "drying" };

function statusCard(d, ctl) {
  const N = d.now || {};
  const st = STATUS[N.status] || { word: N.status || "Starting", tone: "note", line: "Waiting for data." };
  const lines = [st.line];
  if (N.status === "controlling") {
    const nx = nextChange(d);
    if (nx) lines.push(`Next: ${setpoint(nx.v)} at ${clock(nx.t)}.`);
  }
  const basis = BASIS[(d.schedule || {}).basis];
  const facts = [];
  if (num(N.indoor) != null) facts.push(`Inside ${temp(N.indoor)}`);
  if (num(N.outdoor) != null) facts.push(`outside ${temp(N.outdoor, 0)}`);
  const sp = num(N.setpoint_low) != null && num(N.setpoint_high) != null ? `${setpoint(N.setpoint_low)} to ${setpoint(N.setpoint_high)}` : num(N.setpoint) != null ? setpoint(N.setpoint) : null;
  if (sp) facts.push(`thermostat set to ${sp}`);
  if (ACTION[N.hvac_action]) facts.push(N.aux_active ? `${ACTION[N.hvac_action]} with backup heat` : ACTION[N.hvac_action]);
  let action = "";
  if (ctl) {
    const on = ctl.state === "on";
    const busy = ctl.state !== "on" && ctl.state !== "off";
    action = `<div class="status-action">
      <button class="btn${on ? "" : " primary"}" type="button" data-control="${on ? "off" : "on"}"${busy ? " disabled" : ""}>${on ? "Turn off control" : "Turn on control"}</button>
      <div class="hint">${on ? "Returns to monitoring only." : "Sets the thermostat within your comfort range."}</div>
    </div>`;
  }
  return `<section class="card status tone-${st.tone}">
    <div class="status-main">
      <div class="status-word"><span class="dot" aria-hidden="true"></span>${esc(st.word)}</div>
      <p class="status-line">${lines.map(esc).join(" ")}</p>
      ${basis ? `<p class="hint">${esc(basis)}</p>` : ""}
      ${facts.length ? `<p class="facts">${esc(facts.join(", "))}.</p>` : ""}
    </div>
    ${action}
  </section>`;
}

function alerts(d) {
  const N = d.now || {};
  const I = d.inputs || {};
  const out = [];
  if (N.phase === "safe_mode") out.push(["bad", "Safe mode. A reading is missing."]);
  if (I.indoor && I.indoor.stale) out.push(["warn", "The indoor temperature reading is stale."]);
  if (I.outdoor && I.outdoor.stale) out.push(["warn", "The outdoor temperature reading is stale. Using the forecast."]);
  for (const line of outlookLines(d)) out.push(["note", line]);
  return out.map(([tone, text]) => `<div class="alert tone-${tone}" role="status"><span class="dot" aria-hidden="true"></span>${esc(text)}</div>`).join("");
}

function todaySoFar(d) {
  const N = d.now || {};
  const date = (d.generated || "").slice(0, 10);
  const t = d.today && d.today.d === date ? d.today : null;
  const h = d.recent && d.recent.hour && String(d.recent.hour[0]).slice(0, 10) === date ? d.recent.hour : null;
  const heat = (t ? t.heat : 0) + (h ? (num(h[3]) || 0) / 60 : 0);
  const cool = (t ? t.cool : 0) + (h ? (num(h[4]) || 0) / 60 : 0);
  const aux = (t ? t.aux : 0) + (h ? (num(h[5]) || 0) / 60 : 0);
  const energy = num(N.energy_today_kwh);
  const source = { measured: "metered", mixed: "partly metered", estimated: "estimated from runtime" }[N.energy_source] || "";
  const rate = num(N.rate);
  const runSub = aux > 0.05 ? `${fmt(aux, 1)} h backup heat` : heat + cool < 0.05 ? "not yet today" : cool > heat ? "cooling" : "heating";
  const list = [
    tile("Ran", fmt(heat + cool, 1), { unit: "h", sub: esc(runSub) }),
    tile("Energy", fmt(energy, energy != null && energy < 10 ? 1 : 0), { unit: "kWh", sub: esc(source) }),
    rate != null ? tile("Cost", money(N.cost_today), { sub: `at ${money(rate, 3)} per kWh` }) : "",
  ];
  const hint = rate == null ? note(`For cost, add an electricity rate under ${esc(SETTINGS)}.`) : "";
  return card("Today so far", `<div class="tile-grid">${list.join("")}</div>${hint}`);
}

function figure(name, value, sub, noteText) {
  return `<div class="fig"><div class="fig-label">${esc(name)}</div><div class="fig-value">${value}</div>${sub ? `<div class="fig-sub">${sub}</div>` : ""}${noteText ? `<p class="fig-note">${noteText}</p>` : ""}</div>`;
}

/** One figure in one unit: money when a rate is set, otherwise kWh. */
function amount(k, c, d) {
  const K = num(k);
  const C = hasRate(d) ? num(c) : null;
  if (C != null) return (C < 0 ? "−" : "") + money(Math.abs(C));
  return K == null ? NONE : (K < 0 ? "−" : "") + kwh(Math.abs(K));
}

/** The smallest share of the energy the twin can tell over `days` days: its miss against
    the meter, or its daily error averaged over them (learning/advice.py `floor`). */
function twinFloor(tw, days) {
  if (num(tw.gain) == null) return null;
  const spread = num(tw.daily_error) != null && days > 0 ? tw.daily_error / Math.sqrt(days) : 0;
  return Math.max(0.01, Math.abs(tw.gain - 1), spread);
}

/** A saving smaller than the twin can tell is not a result. */
function tooSmall(tw, total, days) {
  const base = num(((tw.arms || []).find((a) => a.key === "actual") || {}).kwh_day);
  const miss = twinFloor(tw, days);
  if (!base || miss == null || !days || num(total) == null) return false;
  return Math.abs(total / days) / base < miss;
}

/** The twin's one-degree figure counts only when the meter's own trend roughly agrees. */
function degreeAgrees(deg) {
  const k = num(deg && deg.k);
  return k == null || (k >= 0.5 && k <= 2);
}

/** How well the twin is checked, in one line. */
function twinEvidence(tw) {
  if (!tw) return "No twin data yet.";
  if (!TRUSTED.includes(tw.grade) || num(tw.gain) == null) return twinReason(tw);
  return `Modeled. The twin is within ${fmt(Math.abs(tw.gain - 1) * 100, 0)}% of your meter over ${plural(tw.days || 0, "day", "days")}.`;
}

/** The two savings figures: [name, value, sub] each, shared by Home and Savings. */
function savingsFigures(d) {
  const tw = d.twin;
  const trusted = TRUSTED.includes(tw.grade);
  const reason = twinReason(tw);
  const cooling = (tw.degree || {}).season === "cool";
  const eff = tw.effect;
  const ref = tw.reference || {};
  const out = [];
  const refName = `Against holding ${setpoint(cooling ? ref.cool_f : ref.heat_f)}`;
  if (!trusted || num(ref.saved_kwh) == null) out.push([refName, NONE, reason]);
  else if (tooSmall(tw, ref.saved_kwh, ref.days)) out.push([refName, NONE, `Too small to tell yet, last ${plural(ref.days || 0, "day", "days")}.`]);
  else {
    const share = num(ref.pct) == null ? "" : `${fmt(Math.abs(ref.pct) * 100, 0)}% ${ref.saved_kwh < 0 ? "more" : "less"}, `;
    out.push([refName, amount(ref.saved_kwh, ref.saved_cost, d), `${share}last ${plural(ref.days || 0, "day", "days")}.`]);
  }
  const plan = eff && eff.key === "plan";
  const effName = plan ? "Plan would have saved" : "Saved by control";
  if (!eff) out.push([effName, NONE, (((d.learning || {}).usual_schedule || []).length ? "No days to compare yet." : "Needs about a week of days without control.")]);
  else if (!trusted || num(eff.kwh) == null) out.push([effName, NONE, reason]);
  else if (tooSmall(tw, eff.kwh, eff.days)) out.push([effName, NONE, `Too small to tell yet, last ${plural(eff.days || 0, "day", "days")}.`]);
  else {
    const days = plural(eff.days || 0, "day", "days");
    const text = plan ? `Against your own settings, last ${days}.${eff.kwh < 0 ? " The plan used more." : ""}` : `Against your usual schedule, last ${days} of control.${eff.kwh < 0 ? " Control used more." : ""}`;
    out.push([effName, amount(eff.kwh, eff.cost, d), text]);
  }
  return out;
}

function savingsHome(d) {
  const tw = d.twin;
  if (!tw) return card("Savings", empty("No twin data yet."));
  const figs = savingsFigures(d).map(([name, value, sub]) => figure(name, value, "", esc(sub))).join("");
  const link = `<button class="link" type="button" data-goto="savings" data-open="savings-twin">How we know</button>`;
  // Until the twin is trusted the figures already say why; the line would say it twice.
  const line = TRUSTED.includes(tw.grade) && num(tw.gain) != null ? esc(twinEvidence(tw)) + " " : "";
  return card("Savings", `<div class="figs two">${figs}</div><p class="evidence">${line}${link}</p>`);
}

function learningCard(d) {
  const Lr = d.learning || {};
  const tw = d.twin || {};
  const E = d.energy || {};
  const modes = (d.model && d.model.modes) || {};
  const item = (done, text, est = "", bar = null, partial = false) => ({ done, text, est, bar, partial });

  const sched = num(Lr.schedule_days) || 0;
  const schedNeed = num(Lr.schedule_days_needed) || 2;
  const arch = num(Lr.archive_days) || 0;
  const archNeed = num(Lr.archive_days_needed) || 10;
  const cover = num(Lr.model_pct) || 0;
  const fitNeed = num(tw.model && tw.model.days_needed) || 0;
  const graded = num(tw.days) || 0;
  const gradeNeed = num(tw.days_needed) || 7;
  const usual = Lr.usual_schedule || [];
  const meterDays = num(E.days_until_fit);
  const heat = num(modes.heat_1 && modes.heat_1.confidence) || 0;
  const coolC = num(modes.cool_1 && modes.cool_1.confidence) || 0;
  const season = ((tw.degree || {}).season) || (isCooling(d) ? "cool" : "heat");
  const other = season === "heat" ? "Cooling" : "Heating";

  let twinItem;
  if (TRUSTED.includes(tw.grade)) twinItem = item(true, `Twin graded ${esc(tw.grade)}.`);
  else if (tw.grade === "idle") twinItem = item(false, "Twin: too little heating or cooling to grade.", "");
  else if (tw.grade === "poor") twinItem = item(false, "Twin graded poor. Figures hidden.", "");
  else {
    const left = fitNeed + Math.max(0, gradeNeed - graded);
    twinItem = item(false, `Twin: ${fmt(graded, 0)} of ${fmt(gradeNeed, 0)} graded days.`, `about ${plural(left, "day", "days")} to go`);
  }

  const stages = [
    ["First hours", [
      Lr.history_replayed
        ? item(true, "Thermostat history replayed.")
        : item(false, "Replaying up to 10 days of thermostat history.", ""),
      sched >= schedNeed
        ? item(true, "Thermostat schedule learned.")
        : item(false, `Thermostat schedule: ${fmt(sched, 0)} of ${fmt(schedNeed, 0)} days.`, `about ${plural(schedNeed - sched, "day", "days")} to go`),
    ]],
    ["First two weeks", [
      item(cover >= 70, `Model coverage ${pct(cover)}.`, cover >= 70 ? "" : "needs more varied weather", cover),
      arch >= archNeed
        ? item(true, "Energy trend lines ready.")
        : item(false, `Energy trend lines: ${fmt(arch, 0)} of ${fmt(archNeed, 0)} days.`, `about ${plural(archNeed - arch, "day", "days")} to go`),
    ]],
    ["About a month", [
      twinItem,
      usual.length
        ? item(true, `Usual ${usual.map((s) => (s === "cool" ? "cooling" : "heating")).join(" and ")} schedule learned.`)
        : item(false, "Usual schedule: needs days without control.", "about a week"),
      meterDays == null ? null : meterDays <= 0
        ? item(true, "Meter check baseline ready.")
        : item(false, "Meter check baseline.", `about ${plural(meterDays, "day", "days")} to go`),
    ]],
    ["A new season", [
      item(heat >= 70 && coolC >= 70, `Heating ${pct(heat)}, cooling ${pct(coolC)} covered.`, (season === "heat" ? coolC : heat) >= 70 ? "" : `${other.toLowerCase()} needs ${season === "heat" ? "warm" : "cold"} weather`, null, heat + coolC > 0),
    ]],
  ];
  const html = stages
    .map(([name, list]) => {
      const xs = list.filter(Boolean);
      const done = xs.every((i) => i.done);
      const started = xs.some((i) => i.done || i.bar || i.partial);
      const state = done ? "done" : started ? "now" : "later";
      return `<li class="stage ${state}"><span class="mark" aria-hidden="true">${done ? "✓" : ""}</span><div><div class="stage-name">${esc(name)}<span class="sr"> (${done ? "done" : started ? "in progress" : "later"})</span></div><ul>${xs
        .map((i) => `<li class="${i.done ? "ok" : ""}">${i.done ? '<span class="tick" aria-hidden="true">✓ </span>' : ""}<span>${i.text}</span>${i.bar != null && !i.done ? progress(i.bar) : ""}${i.est ? `<span class="est">${esc(i.est)}</span>` : ""}</li>`)
        .join("")}</ul></div></li>`;
    })
    .join("");
  const all = stages.flatMap(([, list]) => list.filter(Boolean));
  const left = all.filter((i) => !i.done);
  const settled = stages.slice(0, 3).every(([, list]) => list.filter(Boolean).every((i) => i.done || i.bar != null));
  const last = left[left.length - 1];
  const line = !left.length ? "Learning is complete." : `${fmt(all.length - left.length, 0)} of ${fmt(all.length, 0)} steps done. ${last.text}${last.est ? ` ${last.est[0].toUpperCase()}${last.est.slice(1)}.` : ""}`;
  return card("Learning", details("home-learning", line.replace(/&[a-z]+;/g, ""), `<ol class="stages">${html}</ol>`, !settled), {
    cls: "details-card",
    help: "Coverage is the share of your outdoor temperature range with enough measurements. The twin needs about a month before it reports savings.",
    docs: true,
  });
}

// ── Checkpoints: the house before and after a change ─────────────────

const FACTS = {
  time_constant: ["Time constant", (v) => `${fmt(v, 0)} h`],
  drift_cold: [() => `Heat lost per hour at ${temp(35, 0)}`, (v) => tempDiff(v, 2)],
  drift_hot: [() => `Heat gained per hour at ${temp(90, 0)}`, (v) => tempDiff(v, 2)],
  heat_rate: [() => `Heating rate at ${temp(35, 0)}`, (v) => `${tempDiff(v, 1)}/h`],
  cool_rate: [() => `Cooling rate at ${temp(90, 0)}`, (v) => `${tempDiff(v, 1)}/h`],
  kwh_per_hdd: ["Heating energy per degree-day", (v) => kwh(perDegree(v), 2)],
  kwh_per_cdd: ["Cooling energy per degree-day", (v) => kwh(perDegree(v), 2)],
  heat_kw: ["Heating draw", (v) => `${fmt(v, 1)} kW`],
  cool_kw: ["Cooling draw", (v) => `${fmt(v, 1)} kW`],
  strip_kw: ["Backup heat draw", (v) => `${fmt(v, 1)} kW`],
  aux_threshold: ["Backup heat below", (v) => temp(v, 0)],
};

/** One season's change since the checkpoint: [name, value, sub]. Null when the season has no days. */
function eraFigure(d, key) {
  const era = (d.twin || {}).era || {};
  const r = era[key];
  if (!r) return null;
  const name = key === "heat" ? "Heating" : "Cooling";
  const days = plural(r.days || 0, "day", "days");
  if (!era.trusted && num(era.mixed_days) > 7)
    return [name, NONE, `Entered ${fmt(era.mixed_days, 0)} days after the work, so the old model had already learned the changed house.`];
  if (!era.trusted) return [name, NONE, "The model of the house before was not checked well enough to compare."];
  if (!r.days) return [name, NONE, r.outside_range ? "Weather the house before was never seen in. No fair comparison yet." : "No days to compare yet."];
  if (!r.settled) return [name, NONE, r.days_needed ? `${plural(r.days_needed, "more day", "more days")} needed.` : `Too small to tell yet, ${days}.`];
  const less = r.saved_kwh >= 0;
  return [name, `${fmt(Math.abs(r.pct) * 100, 0)}% ${less ? "less" : "more"}`, `${amount(Math.abs(r.saved_kwh), r.saved_cost == null ? null : Math.abs(r.saved_cost), d)} ${less ? "saved" : "more"} over ${days}.`];
}

function eraFigures(d) {
  return ["heat", "cool"].map((k) => eraFigure(d, k)).filter(Boolean);
}

/** What the comparison rests on, in one line. */
function eraEvidence(d) {
  const cp = d.checkpoint || {};
  const era = (d.twin || {}).era || {};
  const g = num(era.prior_gain);
  const checked = era.trusted && g != null ? ` That model was within ${fmt(Math.abs(g - 1) * 100, 0)}% of your meter.` : "";
  const meter = Object.entries(cp.meter || {}).find(([, m]) => m.settled);
  const cross = meter ? ` The meter alone reads ${fmt(Math.abs(meter[1].pct) * 100, 0)}% ${meter[1].pct >= 0 ? "less" : "more"} per degree-day.` : "";
  return `The house as it was, modeled on the same days and settings, against what you used.${checked}${cross}`;
}

function checkpointWhen(cp) {
  if (cp.in_work_window) return `Work began ${dateLabel(cp.date)}. Measuring starts ${dateLabel(cp.era_start)}.`;
  return `${plural(cp.days || 0, "day", "days")} since ${dateLabel(cp.era_start)}.`;
}

function checkpointHome(d) {
  const cp = d.checkpoint;
  if (!cp) return "";
  const figs = eraFigures(d);
  const link = `<button class="link" type="button" data-goto="house" data-open="house-checkpoint">How we know</button>`;
  const body = figs.length
    ? `<div class="figs two">${figs.map(([n, v, s]) => figure(n, v, "", esc(s))).join("")}</div><p class="evidence">${esc(checkpointWhen(cp))} ${link}</p>`
    : `<p class="evidence">${esc(checkpointWhen(cp))} Learning the house again. ${link}</p>`;
  return card(`Since ${cp.label}`, body);
}

function factsTable(cp) {
  const rows = (cp.facts || [])
    .filter((r) => FACTS[r.key])
    .map((r) => {
      const [name, show] = FACTS[r.key];
      const verdict = !r.changed ? "about the same" : r.better ? "better" : "worse";
      return { cells: [esc(typeof name === "function" ? name() : name), show(r.before), show(r.now), verdict], cls: r.changed ? (r.better ? "good" : "bad") : "" };
    });
  return rows.length ? table(["", ["Before", "num"], ["Now", "num"], ""], rows, "facts") : "";
}

function checkpointCard(d) {
  const cp = d.checkpoint;
  if (!cp) return "";
  const figs = eraFigures(d);
  const R = cp.relearning || {};
  const facts = factsTable(cp);
  const relearn = [];
  // The house's own figures wait until the new model has caught up with the old one.
  if (R.facts_ready === false)
    relearn.push(
      R.facts_days_needed
        ? `the house's figures need ${plural(R.facts_days_needed, "more day", "more days")}`
        : `the house's figures need more varied weather (${fmt((R.model_pct || 0) * 100, 0)}% covered)`,
    );
  else if (num(R.model_pct) != null && R.model_pct < 0.5) relearn.push(`the response model is ${fmt(R.model_pct * 100, 0)}% covered`);
  if (R.twin_days_needed) relearn.push(`the savings twin needs ${plural(R.twin_days_needed, "more day", "more days")}`);
  const combined = cp.combined_with_previous ? " Two changes less than a month apart are measured together." : "";
  return card(
    `Since ${cp.label}`,
    (figs.length ? `<div class="figs two">${figs.map(([n, v, s]) => figure(n, v, "", esc(s))).join("")}</div>` : "") +
      facts +
      `<p class="evidence">${esc(checkpointWhen(cp))}${relearn.length ? ` Still learning: ${esc(relearn.join("; "))}.` : ""}${esc(combined)}</p>`,
    { meta: esc(dateLabel(cp.date)), help: "A checkpoint marks a change to the house or its equipment. The figures compare the house as it was with the house as it is, on the same days, weather and settings." },
  );
}

/** The drawer: the meter's cross-check, every unit, earlier checkpoints, and how to take it back. */
function checkpointProof(d) {
  const cp = d.checkpoint;
  if (!cp) return null;
  const era = (d.twin || {}).era || {};
  const season = { heat: "Heating", cool: "Cooling" };
  const units = ["heat", "cool"]
    .filter((k) => era[k] && era[k].days)
    .map((k) => {
      const r = era[k];
      return [season[k], plural(r.days, "day", "days"), kwh(r.before_kwh), kwh(r.actual_kwh), kwh(r.saved_kwh), hasRate(d) ? money(r.saved_cost) : NONE, hasCo2(d) ? co2(r.saved_co2_g) : NONE, r.band == null ? NONE : `±${fmt(r.band * 100, 0)}%`];
    });
  const meter = Object.entries(cp.meter || {}).map(([k, m]) => [
    season[k] || k,
    `${m.days_before} / ${m.days_after}`,
    m.before == null ? NONE : kwh(perDegree(m.before), 2),
    m.after == null ? NONE : kwh(perDegree(m.after), 2),
    m.pct == null ? "not enough days in the same weather" : m.settled ? `${fmt(Math.abs(m.pct) * 100, 0)}% ${m.pct >= 0 ? "less" : "more"}` : "within day-to-day scatter",
  ]);
  const skipped = ["heat", "cool"].map((k) => (era[k] || {}).outside_range || 0).reduce((a, b) => a + b, 0);
  const earlier = (cp.history || []).map((c) => `${esc(c.label)}, ${esc(dateLabel(c.date))}`);
  const body =
    `<p class="note">${esc(eraEvidence(d))}</p>` +
    (units.length ? table(["", "Days", ["House before", "num"], ["Used", "num"], ["Difference", "num"], ["Cost", "num"], ["CO₂", "num"], ["Margin", "num"]], units) : "") +
    (skipped ? `<p class="note">${plural(skipped, "day", "days")} left out: weather the house before was never seen in.</p>` : "") +
    (meter.length ? `<p class="note">The meter alone, per degree-day. It cannot tell a change in settings from a change in the house, so it is the cross-check.</p>` + table(["", "Days before / after", ["Before", "num"], ["After", "num"], ""], meter) : "") +
    (cp.note ? `<p class="note">Note: ${esc(cp.note)}</p>` : "") +
    (earlier.length ? `<p class="note">Earlier: ${earlier.join("; ")}.</p>` : "") +
    `<p class="note">${cp.can_undo ? "Recorded by mistake? The remove_checkpoint action takes it back and restores the earlier model." : "Add another under Changed the house, below."}</p>`;
  return ["house-checkpoint", `Since ${cp.label}: how it is measured`, body];
}

// ── What is coming, what to change, which rate plan ─────────────────

/** "tomorrow " when an instant falls on the next local day, else "". */
function tomorrow(ms, now = Date.now()) {
  const day = (t) => Math.floor((t + zoneOffset(t, !!U.tz)) / (24 * HOUR));
  return day(ms) > day(now) ? "tomorrow " : "";
}

/** Backup heat in the forecast and cooler air outside, one plain line each. */
function outlookLines(d) {
  const O = d.outlook || {};
  const out = [];
  const st = O.strip;
  const now = Date.now();
  if (st && Date.parse(st.end) > now) {
    const s = Date.parse(st.start);
    const cost = hasRate(d) && num(st.cost) != null ? money(st.cost) : num(st.kwh) != null ? kwh(st.kwh) : "";
    const when = s <= now ? `until ${clock(Date.parse(st.end))}` : `${tomorrow(s, now)}from ${clock(s)} to ${clock(Date.parse(st.end))}`;
    out.push(`Backup heat may run ${when}: about ${fmt(st.minutes, 0)} min${cost ? `, ${cost}` : ""}.`);
  }
  const w = O.windows;
  if (w && w.on) {
    const hours = num(w.hours) ? ` for about the next ${plural(w.hours, "hour", "hours")}` : "";
    out.push(`It is ${tempDiff(w.gap_f, 0)} cooler outside${hours}. Open windows would cool the house for nothing.`);
  }
  return out;
}

/** One suggestion in words: [what to change, what it costs in comfort]. */
function adviceText(i, d) {
  const cooling = i.season === "cool";
  const bits = [];
  const aux = num(i.aux_h);
  const short = num(i.short_h);
  if (short != null && short >= 0.1) bits.push(`about ${fmt(short, 1)} h a day more off the setpoint`);
  if (aux != null && Math.abs(aux) >= 0.05) bits.push(`${fmt(Math.abs(aux), 1)} h a day ${aux > 0 ? "more" : "less"} backup heat`);
  const cost = bits.join(", ");
  switch (i.key) {
    case "degree":
      return [cooling ? "Set the cooling 1° higher" : "Set the heat 1° lower", "all day"];
    case "setback_deeper":
    case "setback_shallower":
      return [i.depth === 0 ? `Hold ${setpoint(i.comfort_f)} instead of setting back ${fmt(i.own_depth, 0)}°` : `Set back ${fmt(i.depth, 0)}° instead of ${fmt(i.own_depth, 0)}°`, cost];
    case "later":
      return [`Warm up ${fmt(i.minutes, 0)} min later in the morning`, cost];
    case "no_early":
      return ["Turn off the thermostat's early start", cost];
    case "strips_lower":
      return [`Lock out backup heat above ${temp(i.to_f, 0)} instead of ${temp(i.from_f, 0)}`, cost];
    default:
      return [String(i.key || ""), cost];
  }
}

function adviceCard(d) {
  const A = d.advice;
  const tw = d.twin;
  // One degree alone is already a tile on the Savings tab.
  if (!A || !tw || !(A.items || []).some((i) => i.key !== "degree")) return "";
  const rows = A.items
    .map((i) => {
      const [what, cost] = adviceText(i, d);
      return `<li><div><div class="adv-what">${esc(what)}</div>${cost ? `<div class="adv-cost">${esc(cost)}</div>` : ""}</div><div class="adv-value">${amount(i.saved_kwh, i.saved_cost, d)}</div></li>`;
    })
    .join("");
  const link = `<button class="link" type="button" data-goto="savings" data-open="savings-advice">How we know</button>`;
  const days = Math.max(...A.items.map((i) => num(i.days) || 0));
  return card("What would save most", `<ol class="advice">${rows}</ol><p class="evidence">Modeled: your last ${plural(days, "day", "days")} run again with one thing changed. ${link}</p>`, {
    meta: "a month of recent weather",
    help: "Each line is the twin running your last few weeks again with one thing changed, against the same days as they were. A saving smaller than the twin can tell over those days is left out.",
  });
}

/** Every change the twin tried, for the drawer. */
function adviceTable(d) {
  const A = d.advice;
  if (!A) return empty("No changes tried yet.");
  const row = (i, verdict) => {
    const [what] = adviceText(i, d);
    return [esc(what), hasRate(d) && num(i.saved_cost) != null ? money(i.saved_cost) : NONE, kwh(i.saved_kwh), num(i.share) == null ? NONE : `${fmt(i.share * 100, 1)}%`, num(i.aux_h) == null ? NONE : signed(i.aux_h, 2), num(i.short_h) == null ? NONE : signed(i.short_h, 1), verdict];
  };
  const rows = [...(A.items || []).map((i) => row(i, "saves")), ...(A.small || []).map((i) => row(i, i.unchecked ? "backup heat not checked yet" : "too small to tell yet")), ...(A.costs || []).map((i) => row(i, i.real ? "uses more" : "too small to tell yet"))];
  if (!rows.length) return empty("No changes tried yet.");
  return (
    `<p class="note">One month of the recent weather. A change counts when it moves the energy by at least ${fmt((num(A.miss) || 0) * 100, 1)}%. Below that, the twin's day to day error can flip the answer.</p>` +
    table(["Change", ["Saved a month", "num"], ["Energy", "num"], ["Share", "num"], ["Backup heat, h a day", "num"], ["Off setpoint, h a day", "num"], ""], rows)
  );
}

/** What the replayed history already shows, until the twin has figures of its own. */
function historyCard(d) {
  const tw = d.twin;
  if (tw && TRUSTED.includes(tw.grade)) return "";
  const days = (d.days || []).filter((x) => x.out != null);
  const cooling = sum(days.map((x) => x.cool)) > sum(days.map((x) => x.heat));
  const ran = (x) => (cooling ? x.cool : x.heat);
  const active = days.filter((x) => ran(x) > 0.25);
  if (days.length < 3 || !active.length) return "";
  const hard = active.reduce((m, x) => (ran(x) > ran(m) ? x : m));
  const auxDays = cooling ? [] : days.filter((x) => x.aux >= (d.aux_day_hours || 0.25));
  const fit = !cooling && d.fit;
  const figs = [
    figure(cooling ? "Cooling a day" : "Heating a day", `${fmt(sum(active.map(ran)) / active.length, 1)} h`, "", esc(`over ${plural(active.length, "day", "days")}`)),
    figure("Hardest day", `${fmt(ran(hard), 1)} h`, "", esc(`${dayLabel(hard.d)}, ${temp(hard.out, 0)} outside`)),
    fit ? figure("Heating starts below", temp(fit.balance, 0), "", esc(`about ${fmt(perDegree(fit.slope), 2)} h more a day per degree`)) : "",
    auxDays.length ? figure("Backup heat ran", plural(auxDays.length, "day", "days"), "", esc(`${fmt(sum(auxDays.map((x) => x.aux)), 1)} h in all`)) : "",
  ].filter(Boolean);
  return card("Your house so far", `<div class="figs">${figs.join("")}</div><p class="evidence">Measured from your thermostat's history. Savings figures follow once the twin is checked against your meter.</p>`);
}

// ── Forms: the panel's own way to call an action ─────────────────────

function field(formKey, f) {
  const kept = ((FORMS[formKey] || {}).values || {})[f.name];
  const v = kept ?? f.value ?? "";
  const id = `f-${formKey}-${f.name}`;
  const attrs = [f.required ? "required" : "", f.step ? `step="${f.step}"` : "", f.min != null ? `min="${f.min}"` : "", f.max != null ? `max="${f.max}"` : "", f.placeholder ? `placeholder="${esc(f.placeholder)}"` : "", f.type === "number" ? 'inputmode="decimal"' : ""].filter(Boolean).join(" ");
  const input =
    f.type === "select"
      ? `<select id="${id}" name="${f.name}">${f.options.map(([val, text]) => `<option value="${esc(val)}"${String(v) === val ? " selected" : ""}>${esc(text)}</option>`).join("")}</select>`
      : `<input id="${id}" name="${f.name}" type="${f.type || "text"}" value="${esc(v)}" ${attrs}>`;
  return `<label class="field${f.wide ? " wide" : ""}" for="${id}"><span>${esc(f.label)}</span>${input}</label>`;
}

/** A form that calls one of the integration's actions. `o.confirm` asks once more first. */
function form(key, service, fields, submit, o = {}) {
  const st = FORMS[key] || {};
  return `<form class="svc" data-form="${key}" data-service="${service}"${o.confirm ? ` data-confirm="${esc(o.confirm)}"` : ""}${o.done ? ` data-done="${esc(o.done)}"` : ""}>
    <div class="fields">${fields.map((f) => field(key, f)).join("")}</div>
    <div class="form-foot"><button class="btn primary" type="submit"${st.busy ? " disabled" : ""}>${esc(st.armed ? "Confirm" : submit)}</button><span class="form-msg tone-${st.tone || "note"}" role="status">${esc(st.msg || "")}</span></div>
  </form>`;
}

function checkpointForm() {
  return (
    `<p class="note">Records that the house or its equipment changed. The model starts learning the house again from that day, and the panel compares before with after. Earlier days are kept.</p>` +
    form(
      "checkpoint",
      "add_checkpoint",
      [
        { name: "kind", label: "What changed", type: "select", options: [["envelope", "Windows, insulation or air sealing"], ["equipment", "Heat pump or air handler"], ["both", "Both"]] },
        { name: "label", label: "Name", placeholder: "New windows" },
        { name: "date", label: "Day the work began", type: "date" },
        { name: "work_days", label: "Days of work", type: "number", min: 0, max: 30, step: 1 },
        { name: "note", label: "Note", wide: true },
      ],
      "Record the change",
      { confirm: "The model starts again from that day. Press Confirm to record it.", done: "Recorded." },
    )
  );
}

function ratePlanForm(d) {
  const per = `${U.currency} per kWh`;
  return (
    `<p class="note">Prices the energy this house really used, hour by hour, under your rates and under another plan. Nothing about the thermostat changes.</p>` +
    form(
      "rateplan",
      "compare_rate_plan",
      [
        { name: "name", label: "Plan name", placeholder: "Time-of-use" },
        { name: "base_rate", label: `Base rate, ${per}`, type: "number", step: "any", min: 0, required: true },
        { name: "peak_rate", label: `Peak rate, ${per}`, type: "number", step: "any", min: 0 },
        { name: "peak_start", label: "Peak starts", type: "time" },
        { name: "peak_end", label: "Peak ends", type: "time" },
        { name: "peak_days", label: "Peak days", type: "select", options: [["all", "Every day"], ["weekdays", "Weekdays"], ["weekends", "Weekends"]] },
        { name: "offpeak_rate", label: `Off-peak rate, ${per}`, type: "number", step: "any", min: 0 },
        { name: "offpeak_start", label: "Off-peak starts", type: "time" },
        { name: "offpeak_end", label: "Off-peak ends", type: "time" },
        { name: "fixed_monthly", label: "Its fixed charge a month", type: "number", step: "any", min: 0 },
        { name: "current_fixed_monthly", label: "Your fixed charge a month", type: "number", step: "any", min: 0 },
      ],
      "Compare",
      { done: "Compared." },
    )
  );
}

/** Your rates against another plan, on the hours this house really used. */
function ratePlanCard(d) {
  const R = d.rate_compare;
  if (!R) {
    if (!hasRate(d)) return "";
    return card("Rate plans", details("savings-rateform", "Compare your rates with another plan", ratePlanForm(d)), { cls: "details-card" });
  }
  const cur = R.current || {};
  const oth = R.other || {};
  const diff = num(R.difference_per_month);
  const share = num(R.difference_pct);
  const same = share != null && Math.abs(share) < 0.02;
  const verdict = same ? "About the same." : `${money(Math.abs(diff))} a month ${diff < 0 ? "less" : "more"}${share == null ? "" : `, ${fmt(Math.abs(share) * 100, 0)}%`}.`;
  const peak = (oth.windows || []).find((w) => w.name === "peak");
  const what = R.scope === "home" ? "your whole-home meter" : "heating and cooling only";
  const year = R.full_year && num(R.difference_per_year) != null && !same ? ` Over the year, ${money(Math.abs(R.difference_per_year))} ${R.difference_per_year < 0 ? "less" : "more"}.` : "";
  const line = `Priced hour by hour from ${what}, ${plural(R.days || 0, "day", "days")} to ${dateLabel(R.to)}.${peak && num(peak.share) != null ? ` ${fmt(peak.share * 100, 0)}% of the energy fell in its peak hours.` : ""}${year} Assumes you use power at the same times.`;
  const name = oth.name || "Other plan";
  const clear = `<button class="link" type="button" data-call="clear_rate_plan">Remove this comparison</button>`;
  return card(
    "Rate plans",
    `<div class="figs two">${figure("Your rates", money(cur.per_month), "", "a month")}${figure(esc(name), money(oth.per_month), "", esc(verdict))}</div><p class="evidence">${esc(line)}</p>` +
      `<div class="after">${details("savings-rateform", "Compare another plan", ratePlanForm(d) + `<p class="note">${clear}</p>`)}</div>`,
    { meta: R.full_year ? "a full year" : `last ${plural(R.days || 0, "day", "days")}` },
  );
}

/** Each plan's windows, for the drawer. */
function ratePlanTable(d) {
  const R = d.rate_compare;
  if (!R) return "";
  const rows = [];
  const plans = [["Your rates", R.current || {}], [(R.other || {}).name || "Other plan", R.other || {}]];
  for (const [who, plan] of plans) {
    for (const w of plan.windows || []) rows.push([esc(who), esc(w.name), money(w.rate, 4), kwh(w.kwh, 0), num(w.share) == null ? NONE : `${fmt(w.share * 100, 0)}%`, money((num(w.kwh) || 0) * (num(w.rate) || 0))]);
    if (plan.fixed_cost) rows.push([esc(who), "fixed charge", "", "", "", money(plan.fixed_cost)]);
    rows.push({ cls: "strong", cells: [esc(who), "total", money(plan.avg_rate, 4), kwh(R.kwh, 0), "", money(plan.total)] });
  }
  const hp = plans.every(([, plan]) => num(plan.hvac_cost) != null) ? `<p class="note">The heat pump's part of the energy: ${plans.map(([who, plan]) => `${money(plan.hvac_cost)} on ${esc(who === "Your rates" ? "your rates" : who)}`).join(", ")}.</p>` : "";
  return table(["Plan", "Hours", ["Price per kWh", "num"], ["Energy", "num"], ["Share", "num"], ["Cost", "num"]], rows) + hp;
}

function renderHome(d, L, ctl) {
  return statusCard(d, ctl) + alerts(d) + todaySoFar(d) + checkpointHome(d) + historyCard(d) + savingsHome(d) + adviceCard(d) + learningCard(d);
}

// ── Today ────────────────────────────────────────────────────────────

/** When heating or cooling starts next: the likely time, and the range it is sure of. */
function startTile(d) {
  const s = (d.plan || {}).next_start;
  if (!s) return "";
  const now = Date.now();
  // To five minutes, the ends outwards: closer than that is not known.
  const [lo, at, hi] = [[s.earliest, Math.floor], [s.likely, Math.round], [s.latest, Math.ceil]].map(([v, to]) => (v ? to(Date.parse(v) / 300e3) * 300e3 : NaN));
  if (hi < now) return "";
  const name = s.mode === "cool" ? "Cooling starts next" : "Heat starts next";
  const from = lo <= now + 5 * 60e3 ? "now" : clock(lo);
  if (!Number.isFinite(at)) return tile(name, from === "now" ? "Any time" : `After ${from}`, { sub: "or not at all in the next 12 hours" });
  if (!Number.isFinite(hi)) return tile(name, clock(Math.max(at, now)), { sub: `could be any time from ${from}` });
  return tile(name, clock(Math.max(at, now)), { sub: `between ${from} and ${clock(hi)}` });
}

/** How the ranges given for past starts did, for the drawer. */
function startRecord(d) {
  const r = (d.plan || {}).next_start_record;
  if (!r) return "";
  const off = num(r.typical_off_min) != null ? ` The start was typically ${plural(r.typical_off_min, "minute", "minutes")} from the likely time.` : "";
  return note(`The range for the next start is meant to be right 8 times in 10. It was right ${fmt(r.within, 0)} of the last ${fmt(r.count, 0)} times.${off}`);
}

function todayTiles(d) {
  const N = d.now || {};
  const now = Date.now();
  const fc = ((d.schedule || {}).forecast || []).map((p) => ({ t: Date.parse(p.time), in: num(p.indoor), out: num(p.outdoor), lo: num(p.comfort_min), hi: num(p.comfort_max) }));
  const live = fc.find((p) => p.t + HOUR > now);
  const soon = fc.filter((p) => p.t >= now && p.t <= now + 24 * HOUR);
  const low = (key) => soon.filter((p) => p[key] != null).reduce((m, p) => (!m || p[key] < m[key] ? p : m), null);
  const outLow = low("out");
  const inLow = low("in");
  const sp = num(N.setpoint_low) != null && num(N.setpoint_high) != null ? `${setpoint(N.setpoint_low)} to ${setpoint(N.setpoint_high)}` : setpoint(N.setpoint);
  const running = ACTION[N.hvac_action] ? ACTION[N.hvac_action][0].toUpperCase() + ACTION[N.hvac_action].slice(1) : "";
  const nx = (d.schedule || {}).basis === "plan" ? nextChange(d) : null;
  return tiles([
    tile("Indoor", fmt(tA(N.indoor), 1), { unit: unitName(), sub: live && live.lo != null && live.hi != null ? `comfort ${setpoint(live.lo)} to ${setpoint(live.hi)}` : "" }),
    tile("Outdoor", fmt(tA(N.outdoor), 1), { unit: unitName(), sub: outLow ? `low ${temp(outLow.out, 0)} at ${clock(outLow.t)}` : "" }),
    tile("Thermostat", sp, { sub: esc([running, N.aux_active ? "backup heat on" : ""].filter(Boolean).join(", ")) }),
    nx
      ? tile("Next change", clock(nx.t), { sub: `to ${setpoint(nx.v)}` })
      : tile("Lowest indoor ahead", inLow ? temp(inLow.in) : NONE, { sub: inLow ? `at ${clock(inLow.t)}, forecast` : "" }),
    startTile(d),
  ]);
}

/** True when the panel can show the plan beside the thermostat's own schedule. */
function canCompare(d) {
  const S = d.schedule || {};
  return S.basis === "thermostat" && !!S.planner && (S.planner.hours || []).length > 1;
}

/** One line on how the plan differs from the thermostat's own schedule over the next day. */
function planDifference(d) {
  const S = d.schedule || {};
  const now = Date.now();
  const own = entries(d, "own_entries");
  const plan = entries(d);
  const hours = (S.planner.hours || []).map((h) => ({ t: Date.parse(h.time), in: num(h.indoor), run: num(h.run_min) || 0 })).filter((h) => h.t + HOUR > now && h.t <= now + 24 * HOUR);
  const fc = (S.forecast || []).map((p) => ({ t: Date.parse(p.time), in: num(p.indoor), run: num(p.run_min) })).filter((p) => p.t + HOUR > now && p.t <= now + 24 * HOUR);
  const at = (list, t) => list.find((e) => e.s <= t && e.e > t);
  const diffs = [];
  if (own.length) {
    for (const h of hours) {
      const a = at(plan, h.t + 60e3);
      const b = at(own, h.t + 60e3);
      if (a && b && a.v != null && b.v != null && Math.abs(a.v - b.v) >= 0.5) diffs.push({ t: h.t, plan: a.v, own: b.v });
    }
  }
  const bits = [];
  if (own.length && !diffs.length) bits.push("The plan asks for the same setpoints as your schedule.");
  else if (diffs.length) bits.push(`The plan differs for ${plural(diffs.length, "hour", "hours")}, first at ${clock(diffs[0].t)}: ${setpoint(diffs[0].plan)} against your ${setpoint(diffs[0].own)}.`);
  const hrs = (m) => `${fmt(m / 60, 1)} h`;
  if (hours.length && fc.length && fc.every((p) => p.run != null)) {
    const a = sum(hours.map((h) => h.run));
    const b = sum(fc.map((p) => p.run));
    bits.push(Math.abs(a - b) < 15 ? `Both run about ${hrs(b)}.` : `It runs ${hrs(a)} against ${hrs(b)}.`);
  }
  const low = (xs) => Math.min(...xs.map((x) => x.in).filter((v) => v != null));
  if (hours.length && fc.length) {
    const a = low(hours);
    const b = low(fc);
    if (Number.isFinite(a) && Number.isFinite(b) && Math.abs(a - b) >= 0.3) bits.push(`Lowest indoor ${temp(a, 1)} against ${temp(b, 1)}.`);
  }
  return bits.join(" ");
}

function todayChart(d, W) {
  const now = Date.now();
  const N = d.now || {};
  const S = d.schedule || {};
  const cool = isCooling(d);
  const compare = canCompare(d);
  const asPlan = compare && VIEW === "plan";
  const planned = S.basis === "plan" || asPlan;
  const ownFc = (S.forecast || [])
    .map((p) => ({ t: Date.parse(p.time), in: tA(p.indoor), out: tA(p.outdoor), hvac: !!p.hvac, run: num(p.run_min), lo: tA(p.comfort_min), hi: tA(p.comfort_max), sp: Array.isArray(p.spread) ? p.spread : null }))
    .filter((p) => Number.isFinite(p.t) && p.t > now - HOUR && p.t <= now + 24 * HOUR);
  // The plan's own future: its indoor line and running time, on the same weather and comfort range.
  const near = (t) => ownFc.find((q) => Math.abs(q.t - t) < HOUR / 2) || {};
  const fc = !asPlan
    ? ownFc
    : (S.planner.hours || [])
        .map((h) => {
          const t = Date.parse(h.time);
          const q = near(t);
          return { t, in: tA(h.indoor), out: q.out, hvac: (num(h.run_min) || 0) >= 1, run: num(h.run_min), lo: q.lo, hi: q.hi, sp: null };
        })
        .filter((p) => Number.isFinite(p.t) && p.t > now - HOUR && p.t <= now + 24 * HOUR);
  const t0 = now - 24 * HOUR;
  const t1 = fc.length ? now + 24 * HOUR : now + HOUR;

  // Recorded: the archive's hourly means, each at the middle of its hour
  // (of the part elapsed, for the hour in progress), then the reading now.
  // All on the thermostat's scale (H + b), like the forecast.
  const rows = hourRows(d).filter((r) => r.t + HOUR > t0 && r.t < now);
  const mid = (t) => Math.min(t + HOUR / 2, (t + now) / 2);
  const inNow = tA(N.indoor);
  const outNow = tA(N.outdoor);
  const inPts = rows.filter((r) => r.in != null).map((r) => [mid(r.t), tA(r.in)]);
  const outPts = rows.filter((r) => r.out != null).map((r) => [mid(r.t), tA(r.out)]);
  if (inNow != null) inPts.push([now, inNow]);
  if (outNow != null) outPts.push([now, outNow]);
  // The forecast starts from the reading now, so the two lines meet.
  const joinNow = (v, pts) => {
    const after = pts.filter((p) => p[0] > now);
    const start = v != null ? v : lerpAt(pts, now);
    return start == null ? after : [[now, start], ...after];
  };
  const fcIn = joinNow(inNow, fc.filter((p) => p.in != null).map((p) => [p.t, p.in]));
  const fcOut = joinNow(outNow, fc.filter((p) => p.out != null).map((p) => [p.t, p.out]));
  // Forecast spread: the server's range for nine in ten readings at each
  // point's lead and hour of day, offsets from the forecast; none at now.
  const fan = fcIn
    .map(([t, v]) => {
      if (t === now) return [t, v, v];
      const q = fc.find((p) => p.t === t);
      return q && q.sp ? [t, v + tD(q.sp[0]), v + tD(q.sp[1])] : null;
    })
    .filter(Boolean);
  const sp = ((d.recent && d.recent.setpoints) || [])
    .map(([s, m, h, c]) => [Date.parse(s), tA(pickSetpoint(m, h, c, cool))])
    .filter((p) => Number.isFinite(p[0]) && p[1] != null && p[0] <= now);
  const plan = entries(d, compare && !asPlan ? "own_entries" : "entries")
    .filter((e) => e.v != null && e.e > now && e.s < t1)
    .map((e) => ({ s: Math.max(e.s, now), e: Math.min(e.e, t1), v: tA(e.v) }));
  if (inPts.length < 2 && fcIn.length < 2) return { html: empty("Needs a few hours of history and a forecast."), legend: "" };

  const ys = inPts.concat(fcIn).map((p) => p[1]);
  for (const p of fc) if (p.t + HOUR > now) [p.lo, p.hi].forEach((v) => v != null && ys.push(v));
  sp.forEach((p) => ys.push(p[1]));
  plan.forEach((e) => ys.push(e.v));
  const yLo = Math.floor(Math.min(...ys) - 0.5);
  const yHi = Math.ceil(Math.max(...ys) + 0.5);
  const os = outPts.concat(fcOut).map((p) => p[1]);
  const oLo = os.length ? Math.floor(Math.min(...os) - 1) : 0;
  const oHi = os.length ? Math.ceil(Math.max(...os) + 1) : 10;
  const auxF = !cool && (d.model || {}).aux_threshold_learned ? tA(d.model.aux_threshold) : null;
  const unit = unitName();
  // Hours ahead whose price is in the top of the day's range, when prices vary.
  const priceRows = (S.rates || []).map(([t, r]) => ({ t: Date.parse(t), r: num(r) })).filter((x) => Number.isFinite(x.t) && x.r != null && x.t + HOUR > now && x.t < t1);
  const rLo = Math.min(...priceRows.map((x) => x.r));
  const rHi = Math.max(...priceRows.map((x) => x.r));
  const dear = priceRows.length && rHi > rLo * 1.1 ? priceRows.filter((x) => x.r >= rLo + 0.6 * (rHi - rLo)) : [];
  const future = (sx, p) =>
    rect(sx(now), p.top, p.R - sx(now), p.h, "future") +
    dear.map((x) => rect(Math.max(sx(now), sx(x.t)), p.top, Math.max(0, Math.min(p.R, sx(x.t + HOUR)) - Math.max(sx(now), sx(x.t))), p.h, "dear")).join("");

  const indoor = (sx, sy, p) => {
    const out = [future(sx, p)];
    const cy = (v) => Math.max(p.top, Math.min(p.bot, sy(v)));
    const band = fc.filter((q) => q.lo != null && q.hi != null && q.t + HOUR > now);
    if (band.length) {
      const edge = (q) => Math.max(sx(now), sx(q.t));
      const last = Math.min(p.R, sx(band[band.length - 1].t + HOUR));
      let s = `M${edge(band[0]).toFixed(1)} ${cy(band[0].hi).toFixed(1)}`;
      for (let i = 1; i < band.length; i++) s += `H${edge(band[i]).toFixed(1)}V${cy(band[i].hi).toFixed(1)}`;
      s += `H${last.toFixed(1)}V${cy(band[band.length - 1].lo).toFixed(1)}`;
      for (let i = band.length - 1; i >= 1; i--) s += `H${edge(band[i]).toFixed(1)}V${cy(band[i - 1].lo).toFixed(1)}`;
      out.push(`<path d="${s}H${edge(band[0]).toFixed(1)}Z" class="band"/>`);
    }
    if (fan.length > 1) {
      const up = fan.map(([t, , hi]) => [sx(t), cy(hi)]);
      const dn = fan.map(([t, lo]) => [sx(t), cy(lo)]).reverse();
      out.push(`<path d="${path(up.concat(dn))}Z" class="fan"/>`);
    }
    if (sp.length) {
      const pts = [];
      for (const [t, v] of sp) {
        if (t <= t0) pts[0] = [sx(t0), cy(v)];
        else pts.push([sx(t), cy(v)]);
      }
      if (pts.length) {
        pts.push([sx(now), pts[pts.length - 1][1]]);
        out.push(`<path d="${stepPath(pts)}" class="ln sp"/>`);
      }
    }
    if (plan.length) {
      const pts = plan.map((e) => [sx(e.s), cy(e.v)]);
      pts.push([sx(plan[plan.length - 1].e), pts[pts.length - 1][1]]);
      out.push(`<path d="${stepPath(pts)}" class="ln sp dash${planned || compare ? "" : " faint"}"/>`);
    }
    if (fcIn.length > 1) out.push(`<path d="${path(fcIn.map(([t, v]) => [sx(t), sy(v)]))}" class="ln indoor dash"/>`);
    if (inPts.length > 1) out.push(`<path d="${path(inPts.map(([t, v]) => [sx(t), sy(v)]))}" class="ln indoor"/>`);
    if (inNow != null) out.push(dot(sx(now), sy(inNow), { cls: "indoor", r: 4 }));
    return out.join("");
  };
  const outdoor = (sx, sy, p) => {
    const out = [future(sx, p)];
    if (auxF != null && auxF > oLo && auxF < oHi) {
      out.push(hline(p.L, p.R, sy(auxF), "mark"));
      out.push(label(p.R - 4, sy(auxF) - 4, `backup heat below ${fmt(auxF, 0)}°`, { anchor: "end" }));
    }
    if (fcOut.length > 1) out.push(`<path d="${path(fcOut.map(([t, v]) => [sx(t), sy(v)]))}" class="ln out dash"/>`);
    if (outPts.length > 1) out.push(`<path d="${path(outPts.map(([t, v]) => [sx(t), sy(v)]))}" class="ln out"/>`);
    return out.join("");
  };
  const running = (sx, sy, p) => {
    const out = [future(sx, p)];
    for (const r of rows) {
      const s = Math.max(r.t, t0);
      const e = Math.min(r.t + HOUR, now);
      // Minutes per logged minute of the hour, so the hour in progress reads right.
      const logged = Math.max(1, (Math.min(r.t + HOUR, now) - r.t) / 60e3);
      let base = 0;
      for (const [m, cls] of [[Math.max(0, r.heat - r.aux), "heat"], [r.aux, "hatch"], [r.cool, "cool"]]) {
        if (m < 0.5) continue;
        const top = Math.min(100, base + (m / logged) * 100);
        out.push(rect(sx(s) + 0.5, sy(top), Math.max(1, sx(e) - sx(s) - 1), sy(base) - sy(top), "fill " + cls));
        base = top;
      }
    }
    for (const q of fc) {
      if (q.t + HOUR <= now) continue;
      if (q.run == null ? !q.hvac : q.run < 1) continue;
      const s = Math.max(sx(now), sx(q.t));
      const e = Math.min(p.R, sx(q.t + HOUR));
      const top = q.run == null ? p.top + 1 : Math.max(p.top + 1, sy(Math.min(100, (q.run / 60) * 100)));
      if (e - s > 2) out.push(rect(s + 1, top, e - s - 2, Math.max(2, p.bot - top - 1), "expect " + (cool ? "cool" : "heat")));
    }
    return out.join("");
  };
  const over = (sx, panes) => {
    const top = panes[0].top;
    const bot = panes[panes.length - 1].bot;
    const out = [vline(sx(now), top, bot, "now")];
    const marks = [{ t: now, text: `Now ${clock(now)}`, strong: true }];
    for (const r of (d.plan && d.plan.recovery) || []) {
      const s = stampMs(r.start);
      const e = stampMs(r.deadline);
      if (s > now && s < t1) marks.push({ t: s, text: `Warm-up ${clock(s)}` });
      if (e > now && e < t1) marks.push({ t: e, text: `Warm by ${clock(e)}` });
    }
    // Two label rows above the indoor pane; the unit label holds the left end.
    const lanes = [[[0, 90]], []];
    for (const m of marks) {
      const px = sx(m.t);
      const w = m.text.length * 6.2 + 8;
      const flip = px + w > panes[0].R;
      const lo = flip ? px - w : px;
      const hi = flip ? px : px + w;
      if (m.t !== now) out.push(vline(px, top, panes[0].bot, "mark"));
      const lane = lanes.findIndex((row) => !row.some(([a, b]) => lo < b && hi > a));
      if (lane < 0) continue;
      lanes[lane].push([lo, hi]);
      out.push(label(flip ? px - 4 : px + 4, lane === 0 ? top - 10 : top - 25, m.text, { anchor: flip ? "end" : "start", cls: m.strong ? "strong" : "" }));
    }
    return out.join("");
  };
  const ranAt = (t) => rows.find((r) => t >= r.t && t < r.t + HOUR);
  const read = (t) => {
    const f = t > now;
    const bits = [U.fWeekdayTime.format(t)];
    const vi = lerpAt(f ? fcIn : inPts, t);
    const vo = lerpAt(f ? fcOut : outPts, t);
    if (vi != null) bits.push(`indoor ${fmt(vi, 1)}°${f ? " forecast" : ""}`);
    if (vo != null) bits.push(`outdoor ${fmt(vo, 0)}°`);
    const s = f ? stepAt(plan.map((e) => [e.s, e.v]), t) : stepAt(sp, t);
    if (s != null) bits.push(`${f ? (asPlan ? "plan" : compare ? "your schedule" : planned ? "plan" : "plan, not applied") : "set"} ${fmt(s, U.celsius ? 1 : 0)}°`);
    if (f && dear.length) {
      const pr = priceRows.find((x) => t >= x.t && t < x.t + HOUR);
      if (pr) bits.push(`${money(pr.r, 3)} per kWh`);
    }
    if (f) {
      const q = fc.find((x) => t >= x.t && t < x.t + HOUR);
      if (q && q.run != null ? q.run >= 1 : q && q.hvac) bits.push(q.run != null ? `expected to run ${fmt(q.run, 0)} min` : "expected to run");
    } else {
      const r = ranAt(t);
      if (r) bits.push(r.heat + r.cool >= 0.5 ? `ran ${fmt(r.heat + r.cool, 0)} min${r.aux >= 0.5 ? `, ${fmt(r.aux, 0)} on backup heat` : ""}` : "idle");
    }
    return bits.join(" · ");
  };
  const html = chart({
    key: "today",
    W,
    ml: 40,
    label: "Indoor and outdoor temperature, setpoints and running time over the last 24 hours, with the forecast for the next 24",
    x: { time: true, lo: t0, hi: t1 },
    panes: [
      { h: 220, head: 38, lo: yLo, hi: yHi, unit: `Indoor ${unit}`, marks: indoor },
      { h: 90, lo: oLo, hi: oHi, unit: `Outdoor ${unit}`, marks: outdoor },
      { h: 52, lo: 0, hi: 100, ticks: [0, 50, 100], unit: "Running, % of the hour", marks: running },
    ],
    over,
    stops: (sx) => {
      const out = [];
      for (let t = Math.ceil(t0 / 9e5) * 9e5; t <= t1; t += 9e5) out.push([sx(t), read(t)]);
      return out;
    },
    rest: read(now),
  });
  const ranHeat = rows.some((r) => r.heat - r.aux >= 0.5);
  const ranCool = rows.some((r) => r.cool >= 0.5);
  const ranAux = rows.some((r) => r.aux >= 0.5);
  const leg = legend([
    inPts.length > 1 && ["k-indoor", "Indoor"],
    fcIn.length > 1 && ["k-indoor k-dash", "Forecast"],
    sp.length && ["k-sp", "Setpoint"],
    plan.length && ["k-sp k-dash" + (planned || compare ? "" : " k-faint"), asPlan ? "Plan's setpoint" : compare ? "Your schedule" : planned ? "Planned setpoint" : "Plan, not applied"],
    fc.some((q) => q.lo != null) && ["k-band", "Comfort range"],
    fan.length > 1 && ["k-fan", "Forecast spread, 9 in 10"],
    outPts.length > 1 && ["k-out", "Outdoor"],
    ranHeat && ["k-box k-heat", "Heating ran"],
    ranCool && ["k-box k-cool", "Cooling ran"],
    ranAux && ["k-box k-hatch", "Backup heat ran"],
    fc.some((q) => q.hvac) && ["k-box k-expect " + (cool ? "k-cool" : "k-heat"), "Expected to run"],
    dear.length && ["k-box k-dear", "Costly hours"],
  ]);
  return { html, legend: leg, compare, asPlan };
}

function planTable(d) {
  const now = Date.now();
  const fc = (d.schedule || {}).forecast || [];
  const segs = [];
  for (const e of entries(d)) {
    if (!(e.e > now) || e.s > now + 24 * HOUR) continue;
    const m = /:\s*([a-z-]+)/i.exec(e.reason);
    const action = m ? m[1] : e.mode || "";
    const last = segs[segs.length - 1];
    if (last && last.v === e.v && last.action === action) last.e = e.e;
    else segs.push({ s: Math.max(e.s, now), e: e.e, v: e.v, action });
  }
  if (!segs.length) return empty("No plan yet.");
  const range = (xs, digits) => {
    const v = xs.filter((x) => x != null);
    if (!v.length) return NONE;
    const lo = temp(Math.min(...v), digits);
    const hi = temp(Math.max(...v), digits);
    return lo === hi ? lo : `${lo} to ${hi}`;
  };
  const rows = segs.map((g) => {
    const pts = fc.filter((p) => {
      const t = Date.parse(p.time);
      return t + HOUR > g.s && t < g.e;
    });
    return [
      `${clock(g.s)} to ${clock(g.e)}`,
      esc(g.action.charAt(0).toUpperCase() + g.action.slice(1)),
      setpoint(g.v),
      pts.some((p) => p.comfort_min != null) ? `${range(pts.map((p) => num(p.comfort_min)), U.celsius ? 1 : 0)} to ${range(pts.map((p) => num(p.comfort_max)), U.celsius ? 1 : 0)}`.replace(/ to (.*) to /, " to ") : NONE,
      range(pts.map((p) => num(p.outdoor)), 0),
    ];
  });
  return table(["When", "Action", ["Setpoint", "num"], ["Comfort range", "num"], ["Outdoor", "num"]], rows);
}

/** What the planner weighed, and what its own plan would do hour by hour. */
function plannerPreview(d) {
  const S = d.schedule || {};
  const P = S.planner;
  if (!P) return empty("No plan yet.");
  const applied = S.basis === "plan";
  const why = P.gate_open
    ? `It priced ${plural(P.candidates_evaluated || (P.candidates || []).length, "schedule", "schedules")} and chose "${esc(P.chosen)}".`
    : `It kept the flat schedule and searched no further: ${esc(P.gate_reason || "nothing to gain")}.`;
  // With prices that change through the day the planner ranks by cost, so cost leads.
  const priced = !!P.priced && (P.candidates || []).some((c) => num(c.cost) != null);
  const cands = (P.candidates || []).map((c) => ({
    cls: c.chosen ? "strong" : "",
    cells: [esc(c.label) + (c.chosen ? `<span class="cell-sub">chosen</span>` : ""), ...(priced ? [money(c.cost)] : []), fmt(c.kwh, 1), fmt(c.runtime_min, 0), fmt(c.aux_min, 0), fmt(c.excursion, 0)],
  }));
  const now = Date.now();
  const fc = (S.forecast || []).map((p) => ({ t: Date.parse(p.time), v: num(p.indoor) }));
  const sp = entries(d);
  const at = (list, t) => list.find((x) => Math.abs(x.t - t) < HOUR / 2);
  const rows = (P.hours || [])
    .map((h) => ({ ...h, t: Date.parse(h.time) }))
    .filter((h) => h.t + HOUR > now)
    .map((h) => {
      const e = sp.find((x) => x.s <= h.t + 60e3 && x.e > h.t + 60e3);
      const own = at(fc, h.t);
      const run = h.run_min >= 1 ? `${fmt(h.run_min, 0)} min${h.aux_min >= 1 ? `<span class="cell-sub">${fmt(h.aux_min, 0)} on backup heat</span>` : ""}` : NONE;
      return [clock(h.t), e ? setpoint(e.v) : NONE, temp(h.indoor, 1), applied || !own ? NONE : temp(own.v, 1), run];
    });
  return (
    `<p class="note">${applied ? "This plan is being applied." : "Not applied. The forecast above follows the thermostat's own schedule; this is what the planner would do instead."} ${why}</p>` +
    table(["Schedule", ...(priced ? [["Cost", "num"]] : []), ["kWh", "num"], ["Runs, min", "num"], ["Backup heat, min", "num"], ["Outside comfort, degree-min", "num"]], cands) +
    (rows.length ? table(["Hour", ["Plan setpoint", "num"], ["Plan indoor", "num"], ["Indoor on your settings", "num"], ["Plan runs", "num"]], rows) : "")
  );
}

function inputsTable(d) {
  const I = d.inputs || {};
  const names = { thermostat: "Thermostat", outdoor_temp: "Outdoor temperature", outdoor_humidity: "Outdoor humidity", power: "Power", weather_primary: "Weather" };
  const mono = (s) => `<span class="mono">${esc(s)}</span>`;
  const rows = Object.entries((I.sources && I.sources.sources) || {}).map(([k, s]) => [
    esc(names[k] || k.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())),
    mono((s && (s.entity_id || s.source)) || ""),
    esc((s && s.status) || ""),
  ]);
  const ind = I.indoor || {};
  if ((ind.entities || []).length) rows.push(["Room sensors", mono(ind.entities.join(", ")), esc(ind.source || "")]);
  if ((ind.thermostat_entities || []).length) rows.push(["Thermostat's own sensor", mono(ind.thermostat_entities.join(", ")), ""]);
  if (I.power_entity) rows.push(["Power sensor", mono(I.power_entity), ""]);
  if (num(I.rate) != null) rows.push(["Electricity rate", `${money(I.rate, 3)} per kWh`, ""]);
  return rows.length ? table(["Input", "Source", "Status"], rows) : empty("No source data.");
}

/** Each weather service's outdoor forecast against the outdoor sensor, on the same hours. */
function weatherServices(d) {
  const w = (d.inputs || {}).weather;
  if (!w || !(w.sources || []).length) return "";
  const using = w.sources.find((s) => s.entity_id === w.using);
  const leads = w.sources[0].leads.map((l) => l.lead);
  const waiting = w.sources.length > 1 && w.days < w.days_needed
    ? ` It takes ${w.days_needed} days to compare them. So far: ${w.days}.`
    : w.sources.length > 1 ? " A service that does clearly better takes over by itself." : "";
  const rows = w.sources.map((s) => [
    esc(s.name) + (s.entity_id === w.using ? '<span class="cell-sub">in use</span>' : ""),
    tempDiff(s.mae, 1),
    tempDiff(s.bias, 1, true),
    ...leads.map((h) => { const l = s.leads.find((x) => x.lead === h); return l ? tempDiff(l.mae, 1) : NONE; }),
  ]);
  return (
    `<p class="note">How far each outdoor forecast missed your outdoor sensor by.${using ? ` ${esc(using.name)} is in use.` : ""}${waiting}</p>` +
    table(["Service", ["Typical miss", "num"], ["Too warm or cold", "num"], ...leads.map((h) => [`${h} h ahead`, "num"])], rows)
  );
}

function renderToday(d, L) {
  const tl = todayChart(d, L.full);
  const basis = (d.schedule || {}).basis;
  const btn = (key, text) => `<button class="seg-btn" type="button" data-view="${key}" aria-pressed="${(key === "plan") === !!tl.asPlan}">${text}</button>`;
  const pick = tl.compare
    ? `<div class="seg-row"><div class="seg" role="group" aria-label="Which forecast to show">${btn("own", "Your settings")}${btn("plan", "The plan")}</div><p class="seg-note">${esc(planDifference(d))}</p></div>`
    : "";
  return `${todayTiles(d)}
    ${card("Last 24 hours and next 24", pick + tl.legend + tl.html, {
      meta: tl.asPlan ? "forecast if the plan were applied" : basis === "thermostat" ? "forecast uses the thermostat's schedule" : basis === "passive" ? "forecast with the system off" : "",
      help: "Indoor is the temperature the thermostat compares with its setpoint. Dashed lines are forecasts. The grey band is the comfort range and the blue band is where 9 in 10 readings landed at that lead time and hour of day. With rates that change through the day, the hours that cost most are shaded.",
    })}
    ${card("Details", details("today-planner", "What the planner weighed", plannerPreview(d)) + details("today-plan", "Plan, hour by hour", planTable(d)) + (startRecord(d) ? details("today-starts", "How sure the next start is", startRecord(d)) : "") + details("today-inputs", "Inputs", inputsTable(d)) + (weatherServices(d) ? details("today-weather", "Weather services compared", weatherServices(d)) : ""), { cls: "details-card" })}`;
}

// ── House ────────────────────────────────────────────────────────────

const MODES = [
  ["resist", "Drift, system off", "drift"],
  ["heat_1", "Heating", "heat"],
  ["cool_1", "Cooling", "cool"],
  ["auxiliary_heat_1", "Backup heat", "aux"],
];

function bins(mode) {
  const b = (mode && mode.bins) || {};
  return Object.keys(b)
    .map((k) => ({ t: Number(k), d: num(b[k].mean_delta), n: num(b[k].count) || 0 }))
    .filter((x) => Number.isFinite(x.t) && x.d != null)
    .sort((p, q) => p.t - q.t);
}

function responseChart(d, W) {
  const M = d.model || {};
  const ch = M.chart || {};
  const modes = M.modes || {};
  const series = MODES.slice(0, 3).map(([key, name, cls]) => ({ name, cls, bins: bins(ch[key]), trend: ch[key] && ch[key].trendline }));
  const shown = series.flatMap((s) => s.bins.filter((b) => b.n >= 5));
  if (shown.length < 3) return empty("Not enough measurements yet.");
  const ts = shown.map((b) => tA(b.t));
  const ds = shown.map((b) => tD(b.d));
  const step = U.celsius ? 2 : 5;
  const xLo = Math.floor((Math.min(...ts) - 2) / step) * step;
  const xHi = Math.ceil((Math.max(...ts) + 1) / step) * step;
  const dLo = Math.floor(Math.min(...ds) - 0.5);
  const dHi = Math.ceil(Math.max(...ds) + 0.5);
  const outNow = tA((d.now || {}).outdoor);
  const unit = unitName();
  const rowH = 14;
  const curves = (sx, sy, p) => {
    const out = [];
    if (outNow != null && outNow > xLo && outNow < xHi) {
      out.push(vline(sx(outNow), p.top, p.bot, "now"));
      out.push(label(sx(outNow) + 4, p.bot - 4, `now ${fmt(outNow, 0)}°`, { cls: "strong" }));
    }
    for (const s of series) {
      const vis = s.bins.filter((b) => b.n >= 5);
      if (!vis.length) continue;
      if (s.trend && num(s.trend.slope) != null) {
        const f = (t) => s.trend.slope * t + s.trend.intercept;
        const a = vis[0].t;
        const b = vis[vis.length - 1].t;
        out.push(`<line x1="${sx(tA(a)).toFixed(1)}" x2="${sx(tA(b)).toFixed(1)}" y1="${sy(tD(f(a))).toFixed(1)}" y2="${sy(tD(f(b))).toFixed(1)}" class="ln thin ${s.cls}"/>`);
      }
      for (const b of vis) {
        out.push(dot(sx(tA(b.t)), sy(tD(b.d)), { r: 3.2, cls: s.cls + (b.n < 20 ? " faint" : ""), title: `${s.name} at ${temp(b.t, 0)} outdoors: ${tempDiff(b.d, 2, true)} per hour, ${b.n} measurements` }));
      }
    }
    return out.join("");
  };
  const coverage = (sx, sy, p) => {
    const out = [];
    const cw = Math.max(1, (sx(tA(1)) - sx(tA(0))) * 0.86);
    MODES.forEach(([key, name], r) => {
      const y = p.top + r * (rowH + 4);
      out.push(rect(p.L, y, p.R - p.L, rowH, "q0"));
      out.push(label(0, y + 11, name.split(",")[0]));
      const conf = modes[key] ? num(modes[key].confidence) : null;
      if (conf != null) out.push(label(p.R + 40, y + 11, pct(conf), { anchor: "end", cls: "strong" }));
      for (const b of bins(ch[key])) {
        const x = tA(b.t);
        if (b.n < 1 || x < xLo || x > xHi) continue;
        const q = b.n >= 200 ? 4 : b.n >= 50 ? 3 : b.n >= 10 ? 2 : 1;
        out.push(rect(sx(x) - cw / 2, y, cw, rowH, "q" + q, `${name} at ${temp(b.t, 0)}: ${b.n} measurements`));
      }
    });
    return out.join("");
  };
  return (
    legend([
      ["k-dot k-drift", "Drift, system off"],
      ["k-dot k-heat", "Heating"],
      ["k-dot k-cool", "Cooling"],
      ["k-dot k-faint", "Fewer than 20 measurements"],
    ]) +
    chart({
      key: "response", W, ml: 76, mr: 44,
      label: "Indoor change per hour by outdoor temperature, with how many measurements back each degree",
      x: { lo: xLo, hi: xHi, tick: (v) => `${tickLabel(v)}°` },
      panes: [
        { h: 280, lo: dLo, hi: dHi, unit: `${unit} per hour`, tick: (v) => signed(v, 0), marks: curves },
        { h: 4 * (rowH + 4) - 4, lo: 0, hi: 1, ticks: [], unit: "Measurements per degree", marks: coverage },
      ],
    }) +
    `<div class="legend legend-q"><span>measurements per degree</span><span><i class="key q1"></i>1 to 9</span><span><i class="key q2"></i>10 to 49</span><span><i class="key q3"></i>50 to 199</span><span><i class="key q4"></i>200+</span></div>`
  );
}

function leadChart(ver, W, h = 170) {
  const leads = (ver && ver.leads) || [];
  if (!leads.length) return empty(`${plural((ver && ver.samples) || 0, "sample", "samples")} so far.`);
  const xMax = Math.max(...leads.map((l) => l.lead));
  const yMax = Math.max(tD(0.5), ...leads.map((l) => tD(Math.max(l.mae, l.no_change_mae)))) * 1.15;
  const line = (sx, sy, k, cls) =>
    `<path d="${path(leads.map((l) => [sx(l.lead), sy(tD(l[k]))]))}" class="ln ${cls}"/>` +
    leads.map((l) => dot(sx(l.lead), sy(tD(l[k])), { cls: cls.split(" ")[0], title: `${l.lead} h ahead: ${tempDiff(l[k], 2)}, ${l.n} samples` })).join("");
  return (
    legend([["k-indoor", "Forecast"], ["k-drift k-dash", "Assuming no change"]]) +
    chart({
      key: "lead", W, ml: 40,
      label: "Forecast error by how far ahead, against assuming no change",
      x: { lo: 0, hi: xMax, ticks: leads.map((l) => l.lead), tick: (v) => `${v} h` },
      panes: [{ h, lo: 0, hi: yMax, unit: `Typical miss, ${unitName()}`, marks: (sx, sy) => line(sx, sy, "no_change_mae", "drift dash") + line(sx, sy, "mae", "indoor") }],
    })
  );
}

function biasChart(rows, key, W, tickOf, every) {
  if (!rows.length) return empty("No scored forecasts yet.");
  return (
    legend([["k-box k-neg", "Colder than forecast"], ["k-box k-pos", "Warmer"]]) +
    divergingBars({
      key, W, unit: `Actual minus forecast, ${unitName()}`,
      label: "Average forecast bias one hour ahead",
      rows: rows.map((r, i) => ({ v: tD(r.bias), tick: i % every === 0 ? tickOf(r) : null, title: `${tickOf(r)}: ${tempDiff(r.bias, 2, true)} on average, typical miss ${tempDiff(r.mae, 2)}, ${r.n} samples` })),
      min: tD(0.5),
      tick: (v) => signed(v, 1),
    })
  );
}

function paramsTable(d) {
  const M = d.model || {};
  const rows = [];
  if (num(M.time_constant_h) != null) rows.push(["Time constant", `${fmt(M.time_constant_h, 1)} h`]);
  if (num(M.heating_rate) != null) rows.push(["Heating rate now", `${tempDiff(M.heating_rate, 2, true)} per hour`]);
  if (num(M.cooling_rate) != null) rows.push(["Cooling rate now", `${tempDiff(M.cooling_rate, 2, true)} per hour`]);
  if (M.aux_threshold_learned && num(M.aux_threshold) != null) rows.push(["Backup heat below", temp(M.aux_threshold)]);
  if (num(M.mae) != null) rows.push(["Short-term error (tactical)", `${tempDiff(M.mae, 2)}, bias ${tempDiff(M.bias, 2, true)}`]);
  const ch = M.chart || {};
  for (const [key, name] of MODES.slice(0, 3)) {
    const t = ch[key] && ch[key].trendline;
    if (!t || num(t.slope) == null) continue;
    // y = a·T + b in °F; in °C the slope holds and b moves.
    const b = U.celsius ? ((t.intercept + 32 * t.slope) * 5) / 9 : t.intercept;
    rows.push([`${name}: fit`, `${fmt(t.slope, 4)} × T ${b < 0 ? "−" : "+"} ${fmt(Math.abs(b), 2)} ${unitName()}/h`]);
  }
  for (const [key, name] of MODES) {
    const m = (M.modes || {})[key];
    if (m) rows.push([`${name}: measurements`, fmt(m.observations, 0)]);
  }
  return rows.length ? table(["Parameter", ["Value", "num"]], rows.map(([k, v]) => [esc(k), v])) : empty("No parameters yet.");
}

function leadTable(ver) {
  const leads = (ver && ver.leads) || [];
  if (!leads.length) return empty("No scored forecasts yet.");
  return table(
    ["Ahead", ["Samples", "num"], ["Typical miss", "num"], ["Bias", "num"], ["9 in 10 within", "num"], ["No change", "num"], ["Skill", "num"]],
    leads.map((l) => [
      `${l.lead} h`, fmt(l.n, 0), tempDiff(l.mae, 2), tempDiff(l.bias, 2, true), tempDiff(l.p90, 2), tempDiff(l.no_change_mae, 2),
      l.no_change_mae > 0 ? pct((1 - l.mae / l.no_change_mae) * 100) : NONE,
    ])
  ) + spreadNote(ver.spread);
}
/** How well the Today chart's forecast spread held the readings it was built from. */
function spreadNote(sp) {
  if (!sp || num(sp.coverage) == null) return "";
  return note(`The forecast spread on Today held ${pct(sp.coverage * 100)} of these readings. It is set by lead time and hour of day.`);
}

function renderHouse(d, L) {
  const M = d.model || {};
  const ver = d.verification || {};
  const leads = ver.leads || [];
  const l1 = leads.find((l) => l.lead === 1);
  const lLast = leads[leads.length - 1];
  const checked = l1
    ? `Indoor forecasts miss by about ±${tempDiff(l1.mae, 1)} an hour ahead${lLast && lLast !== l1 ? ` and ±${tempDiff(lLast.mae, 1)} at ${lLast.lead} hours` : ""}, over ${plural(Math.round(ver.span_days || 0), "day", "days")}.`
    : "No forecast scores yet.";
  // Days an earlier version summed do not say how much heat the house holds.
  const again = ((d.twin || {}).model || {}).before_stored_heat
    ? " The model was learned before it could tell how much heat your house holds. Import your thermostat history again to add that, every file you used before."
    : "";
  return `${tiles([
    tile("Time constant", fmt(M.time_constant_h, 0), { unit: "h", sub: "drift toward outdoors" }),
    M.aux_threshold_learned ? tile("Backup heat below", fmt(tA(M.aux_threshold), 0), { unit: unitName(), sub: M.aux_threshold_source === "thermostat" ? "thermostat setting" : "learned" }) : "",
    tile("Model coverage", fmt(M.confidence, 0), { unit: "%", sub: "of your outdoor range measured" }),
  ])}
  ${checkpointCard(d)}
  <div class="row">
    ${card("Response to outdoor temperature", responseChart(d, L.full), {
      help: "Each dot is the measured indoor change per hour at one outdoor temperature. Drift is with the system off. The strip below shows how many measurements each degree has.",
    })}
  </div>
  ${card("Changed the house?", details("house-add-checkpoint", "Record new windows, insulation or equipment", checkpointForm()), { cls: "details-card" })}
  ${howWeKnow(esc(checked + again), [
    checkpointProof(d),
    ["house-lead", "Forecast error by how far ahead", `<p class="note">Indoor forecast error by lead time, against assuming no change.${ver.samples ? ` ${fmt(ver.samples, 0)} samples.` : ""}</p>` + leadChart(ver, L.full, 220)],
    ["house-bias-hour", "Bias by hour of day", `<p class="note">Actual minus forecast, one hour ahead. Below the line, the house was colder than forecast.</p>` + biasChart(ver.by_hour || [], "bias-hour", L.full, (r) => String(r.hour).padStart(2, "0"), 3)],
    ["house-bias-out", "Bias by outdoor temperature", biasChart(ver.by_outdoor || [], "bias-out", L.full, (r) => temp(r.bin, 0), 1)],
    ["house-leads", "Accuracy by lead time", leadTable(ver)],
    ["house-params", "Parameters", paramsTable(d)],
  ])}`;
}

// ── Energy ───────────────────────────────────────────────────────────

function runtimeScatter(d, cooling, W) {
  const auxHours = d.aux_day_hours || 0.25;
  const fit = d.fit;
  const pts = (d.days || [])
    .filter((x) => x.out != null)
    .map((x) => ({ day: x.d, x: tA(x.out), f: x.out, y: cooling ? x.cool : x.heat, aux: !cooling && x.aux >= auxHours, heat: x.heat, auxH: x.aux }));
  if (pts.length < 3) return empty(`${plural(pts.length, "full day", "full days")} logged. Needs 3.`);
  const step = U.celsius ? 5 : 10;
  const xLo = Math.floor((Math.min(...pts.map((p) => p.x)) - 1) / step) * step;
  const xHi = Math.ceil((Math.max(...pts.map((p) => p.x)) + 1) / step) * step;
  const yHi = Math.max(4, Math.ceil(Math.max(...pts.map((p) => p.y)) * 1.1));
  const useFit = fit && !cooling;
  const under = (sx, sy, p) => {
    if (!useFit) return "";
    const f = (t) => Math.max(0, fit.intercept + fit.slope * Math.max(0, fit.balance - t));
    const ts = [];
    const fLo = Math.min(...pts.map((q) => q.f)) - 3;
    const fHi = Math.max(...pts.map((q) => q.f)) + 3;
    for (let t = fLo; t <= fHi; t += 0.5) if (f(t) <= yHi) ts.push(t);
    const cy = (v) => Math.max(p.top, Math.min(p.bot, sy(v)));
    const up = ts.map((t) => [sx(tA(t)), cy(f(t) + fit.sd)]);
    const dn = ts.map((t) => [sx(tA(t)), cy(Math.max(0, f(t) - fit.sd))]).reverse();
    return `<path d="${path(up.concat(dn))}Z" class="band"/><path d="${path(ts.map((t) => [sx(tA(t)), cy(f(t))]))}" class="ln sp thin"/>`;
  };
  const points = pts.map((p) => ({
    x: p.x, y: p.y, r: p.aux ? 4.5 : 4,
    cls: cooling ? "cool" : p.aux ? "aux ring" : "heat",
    title: `${dayLabel(p.day)}: ${temp(p.f, 0)}, ${cooling ? fmt(p.y, 1) + " h" : fmt(p.heat, 1) + " h" + (p.auxH > 0.01 ? `, ${fmt(p.auxH, 1)} h of it with backup heat` : "")}`,
  }));
  const stats = useFit
    ? `<div class="statline"><span>about ${fmt(perDegree(fit.slope), 2)} h more per day for each degree below ${temp(fit.balance, 0)}</span></div>`
    : `<div class="statline"><span>${plural(pts.length, "day", "days")}</span>${cooling ? "" : "<span>the trend line needs 10 days</span>"}</div>`;
  return (
    legend(cooling ? [["k-dot k-cool", "Cooling day"]] : [["k-dot k-heat", "Heat pump only"], ["k-dot k-aux k-ring", "Backup heat ran"], useFit && ["k-sp", "Trend"], useFit && ["k-band", "Most days"]]) +
    scatter({ key: "runtime", W, h: 250, label: "Daily running hours against mean outdoor temperature", x: { lo: xLo, hi: xHi, tick: (v) => `${tickLabel(v)}°` }, y: { lo: 0, hi: yHi, unit: "Hours per day" }, points, under }) +
    stats
  );
}

function monthsChart(d, W) {
  const by = {};
  for (const x of d.days || []) {
    const k = x.d.slice(0, 7);
    const m = (by[k] = by[k] || { heat: 0, aux: 0, cool: 0, n: 0 });
    m.heat += x.heat;
    m.aux += x.aux;
    m.cool += x.cool;
    m.n += 1;
  }
  const keys = Object.keys(by).sort().slice(-13);
  if (!keys.length) return empty("No full days logged yet.");
  const rows = keys.map((k, i) => {
    const m = by[k];
    const ms = dateMs(k + "-15");
    const jan = k.slice(5, 7) === "01";
    return {
      tick: jan || i === 0 ? [U.fMonth.format(ms), k.slice(0, 4)] : U.fMonth.format(ms),
      parts: [[Math.max(0, m.heat - m.aux), "fill heat"], [m.aux, "fill hatch"], [m.cool, "fill cool"]],
      read: `${U.fMonthYear.format(ms)} · ${fmt(m.heat, 0)} h heating${m.aux >= 0.5 ? ` (${fmt(m.aux, 0)} h backup heat)` : ""}${m.cool >= 0.5 ? ` · ${fmt(m.cool, 0)} h cooling` : ""} · ${plural(m.n, "day", "days")}`,
    };
  });
  return (
    legend([["k-box k-heat", "Heating"], ["k-box k-hatch", "Backup heat"], ["k-box k-cool", "Cooling"]]) +
    stackedBars({ key: "months", W, h: 200, unit: "Hours running", label: "Running hours by month", rows, slots: 6, totals: (v) => fmt(v, 0), yMin: 10, strong: (i) => keys[i].slice(5, 7) === "01" })
  );
}

function heatmap(d, cooling, W) {
  const idx = cooling ? 4 : 3;
  const by = {};
  for (const h of d.hours || []) (by[h[0].slice(0, 10)] = by[h[0].slice(0, 10)] || {})[Number(h[0].slice(11, 13))] = h;
  const dates = Object.keys(by).sort().slice(-21);
  if (!dates.length) return empty("No hours logged yet.");
  const rowH = 18;
  const marks = (sx, sy, p) => {
    const out = [];
    const cw = sx(1) - sx(0);
    dates.forEach((date, r) => {
      const y = p.top + r * rowH;
      out.push(label(0, y + 13, dayLabel(date)));
      let total = 0;
      const outs = [];
      for (let c = 0; c < 24; c++) {
        const rec = by[date][c];
        if (!rec) continue;
        const v = rec[idx] || 0;
        total += v;
        if (rec[2] != null) outs.push(rec[2]);
        const q = v >= 46 ? 4 : v >= 31 ? 3 : v >= 16 ? 2 : v >= 1 ? 1 : 0;
        out.push(rect(sx(c) + 1, y + 1, Math.max(1, cw - 2), rowH - 2, "q" + q, `${dayLabel(date)}, ${String(c).padStart(2, "0")}:00: ${fmt(v, 0)} min${rec[2] != null ? `, ${temp(rec[2], 0)} outdoors` : ""}`));
      }
      const mean = outs.length ? sum(outs) / outs.length : null;
      out.push(label(p.R + 70, y + 13, `${fmt(total / 60, 1)} h${mean == null ? "" : " · " + temp(mean, 0)}`, { anchor: "end" }));
    });
    return out.join("");
  };
  return (
    `<div class="legend legend-q"><span>minutes per hour</span><span><i class="key q0"></i>0</span><span><i class="key q1"></i>1 to 15</span><span><i class="key q2"></i>16 to 30</span><span><i class="key q3"></i>31 to 45</span><span><i class="key q4"></i>46 to 60</span></div>` +
    chart({
      key: "heatmap", W, ml: 58, mr: 76,
      label: `${cooling ? "Cooling" : "Heating"} minutes per hour by day`,
      x: { band: 24, tick: (i) => (i % 6 === 0 ? String(i).padStart(2, "0") : null) },
      panes: [{ h: dates.length * rowH, lo: 0, hi: 1, ticks: [], unit: "Hour of day", marks }],
    })
  );
}

function recoveriesTable(d, short) {
  const logged = (d.recoveries || []).slice(-21);
  const ran = logged.filter((r) => r.minutes == null || r.minutes > 5);
  const done = ran.slice(short ? -7 : -10);
  const warm = logged.length - ran.length;
  const planned = ((d.plan && d.plan.recovery) || []).filter((p) => p.start && p.deadline && p.start > (d.generated || ""));
  if (!done.length && !planned.length) return empty("No morning warm-ups logged yet.");
  const longest = Math.max(60, ...done.map((r) => r.minutes || 0));
  const hm = (s) => (s ? clock(stampMs(s)) : NONE);
  const rows = done.map((r) => {
    let late = "";
    if (r.deadline && r.arrived) {
      const m = Math.round((stampMs(r.arrived) - stampMs(r.deadline)) / 60e3);
      late = m > 0 ? `${m} min late` : m < 0 ? `${-m} min early` : "on time";
    }
    const backup = r.aux > 0.5 ? `<span class="cell-sub">${fmt(r.aux, 0)} min on backup heat</span>` : "";
    const bar = r.minutes == null ? "not reached" : r.minutes === 0 ? "already warm" : `<span class="inbar"><i style="width:${Math.min(100, (r.minutes / longest) * 100).toFixed(1)}%"></i></span>${fmt(r.minutes, 0)}${backup}`;
    return [dayLabel(r.start.slice(0, 10)), hm(r.start), temp(r.out, 0), temp(r.in, 1), hm(r.arrived), bar, late];
  });
  // What each planned morning expects of backup heat, and what a shallower setback is saving.
  const held = [];
  for (const p of planned) {
    const strips = p.strip_minutes > 0.5 ? `<span class="cell-sub">${fmt(p.strip_minutes, 0)} min backup</span>` : "";
    rows.push({ cls: "planrow", cells: [dayLabel(p.start.slice(0, 10)), hm(p.start), "", "", `due ${hm(p.deadline)}`, `planned${strips}`, ""] });
    if (p.configured_night_floor != null && p.configured_energy_kwh != null && p.energy_kwh != null) {
      held.push(`<span>${dayLabel(p.start.slice(0, 10))}: holding ${setpoint(p.night_floor)} overnight, not ${setpoint(p.configured_night_floor)}, saves ${kwh(p.configured_energy_kwh - p.energy_kwh, 1)}</span>`);
    }
  }
  return (
    table(["Day", "Started", ["Outdoor", "num wide"], ["Indoor", "num wide"], "Warm at", ["Minutes", "wrap"], "Deadline"], rows) +
    (held.length || warm ? `<div class="statline">${warm ? `<span>${plural(warm, "other morning was", "other mornings were")} already warm</span>` : ""}${held.join("")}</div>` : "")
  );
}

function energyScatter(d, W) {
  const E = d.energy || {};
  const pts = (E.days || []).filter((x) => x.out != null && x.kwh != null);
  if (pts.length < 3) {
    const need = (E.baseline_days || 0) + (E.days_until_fit || 0);
    return empty(`${plural(pts.length, "metered day", "metered days")}. Baseline: ${fmt(E.baseline_days || 0, 0)} of ${fmt(need, 0)} days.`);
  }
  const xs = pts.map((p) => tA(p.out));
  const step = U.celsius ? 5 : 10;
  const xLo = Math.floor((Math.min(...xs) - 1) / step) * step;
  const xHi = Math.ceil((Math.max(...xs) + 1) / step) * step;
  const yHi = Math.max(4, Math.ceil(Math.max(...pts.map((p) => p.kwh)) * 1.1));
  const kinds = { optimized: ["indoor", "Optimizer ran"], baseline: ["drift ring", "Your settings"] };
  const points = pts.map((p) => ({
    x: tA(p.out), y: p.kwh, r: p.label === "optimized" || p.label === "baseline" ? 4 : 3,
    cls: (kinds[p.label] || ["drift faint"])[0],
    title: `${dayLabel(p.d)}: ${temp(p.out, 0)}, ${kwh(p.kwh)}, ${(kinds[p.label] || ["", "mixed day"])[1].toLowerCase()}`,
  }));
  return (
    legend([["k-dot k-drift k-ring", "Your settings"], ["k-dot k-indoor", "Optimizer ran"], pts.some((p) => !kinds[p.label]) && ["k-dot k-faint", "Mixed day"]]) +
    scatter({ key: "kwh", W, h: 210, label: "Daily metered HVAC energy against mean outdoor temperature", x: { lo: xLo, hi: xHi, tick: (v) => `${tickLabel(v)}°` }, y: { lo: 0, hi: yHi, unit: "kWh per day" }, points })
  );
}

/** The draw at each outdoor temperature as two lines. Empty string when there is no fit. */
function powerChart(d, W) {
  const f = (d.power || {}).fit;
  if (!f) return "";
  const pts = (bins) => (bins || []).filter((b) => num(b.kw) != null && num(b.mean_temp) != null && b.hours > 0).map((b) => ({ t: b.mean_temp, kw: b.kw, hours: b.hours }));
  const heat = pts(f.heat);
  const cool = pts(f.cool);
  const all = [...heat, ...cool];
  if (all.length < 2) return "";
  const step = U.celsius ? 5 : 10;
  const xs = all.map((p) => tA(p.t));
  const xLo = Math.floor((Math.min(...xs) - 1) / step) * step;
  const xHi = Math.ceil((Math.max(...xs) + 1) / step) * step;
  // The draw moves by tenths of a kilowatt, so the axis covers the readings
  // (not zero up) and each point carries its figure.
  const kws = all.map((p) => p.kw);
  let yLo = Math.max(0, Math.floor((Math.min(...kws) - 0.2) * 2) / 2);
  let yHi = Math.ceil((Math.max(...kws) + 0.3) * 2) / 2;
  if (yHi - yLo < 1) yHi = yLo + 1;
  const values = (list, sx, sy) => list.map((p) => label(sx(tA(p.t)), sy(p.kw) - 9, fmt(p.kw, 2), { anchor: "middle" })).join("");
  const mk = (list, cls, word) => list.map((p) => ({ x: tA(p.t), y: p.kw, r: 4, cls, title: `${word} near ${temp(p.t, 0)}: ${fmt(p.kw, 2)} kW, from ${fmt(p.hours, 0)} h` }));
  const line = (list, cls, sx, sy) => (list.length > 1 ? `<path d="${path(list.map((p) => [sx(tA(p.t)), sy(p.kw)]))}" class="ln ${cls} thin"/>` : "");
  const facts = [];
  if (num(f.strip_kw) != null) facts.push(`<span>backup heat adds ${fmt(f.strip_kw, 1)} kW</span>`);
  return (
    legend([heat.length && ["k-dot k-heat", "Heating"], cool.length && ["k-dot k-cool", "Cooling"]]) +
    scatter({ key: "power", W, h: 210, label: "Heat pump power draw against outdoor temperature", x: { lo: xLo, hi: xHi, tick: (v) => `${tickLabel(v)}°` }, y: { lo: yLo, hi: yHi, unit: "kW while running" }, points: [...mk(heat, "heat", "Heating"), ...mk(cool, "cool", "Cooling")], under: (sx, sy) => line(heat, "heat", sx, sy) + line(cool, "cool", sx, sy) + values(heat, sx, sy) + values(cool, sx, sy) }) +
    (facts.length ? `<div class="statline">${facts.join("")}</div>` : "")
  );
}

/** What the heat pump draws at each outdoor temperature, learned from the whole-home meter. */
function powerFit(d) {
  const p = d.power || {};
  if (!p.meter) return empty("Set a whole-home energy statistic under Energy, price & carbon to learn what the heat pump draws.");
  const behind = num(p.meter_lag_hours) == null ? "" : `meter ${fmt(p.meter_lag_hours, 0)} h behind`;
  const trouble = p.meter_error === "no_data" ? "the statistic has no hourly data" : p.meter_error ? "the meter could not be read" : "";
  const f = p.fit;
  if (!f) {
    const have = `${plural(p.hours_recorded || 0, "hour", "hours")} recorded`;
    return note(`Learning. It needs a week of meter data and 30 running hours. Importing thermostat history gets there at once. ${esc([have, trouble || behind].filter(Boolean).join(", "))}.`);
  }
  const band = (b) => (b.lo == null ? `below ${temp(b.hi, 0)}` : b.hi == null ? `${temp(b.lo, 0)} and up` : `${temp(b.lo, 0)} to ${temp(b.hi, 0)}`);
  const draw = (b) => `${fmt(b.kw, 2)} kW${num(b.se) != null ? ` ± ${fmt(2 * b.se, 2)}` : ""}${b.source === "borrowed" ? `<span class="cell-sub">from the nearest band</span>` : ""}`;
  const rows = [];
  for (const [label, bins] of [["Heating", f.heat || []], ["Cooling", f.cool || []]]) {
    for (const b of bins) if (num(b.kw) != null && (b.hours > 0 || b.source === "borrowed")) rows.push([label, band(b), draw(b), b.hours > 0 ? fmt(b.hours, 0) : NONE]);
  }
  if (!rows.length) return note("The meter has not shown a usable draw yet.");
  const facts = [];
  if (num(f.strip_kw) != null) facts.push(`<span>backup heat ${fmt(f.strip_kw, 1)} kW${num(f.strip_se) != null ? ` ± ${fmt(2 * f.strip_se, 1)}` : ""}, from ${fmt(f.strip_hours, 0)} h</span>`);
  for (const [name, s] of Object.entries(f.side || {})) if (num(s.kw) != null) facts.push(`<span>${esc(name.replace(/_/g, " "))} ${fmt(s.kw, 2)} kW</span>`);
  facts.push(`<span>${plural(f.days || 0, "day", "days")} of meter data</span>`);
  if (trouble || behind) facts.push(`<span>${esc(trouble || behind)}</span>`);
  const guessed = Object.values(p.strip_hours_estimated || {}).reduce((a, b) => a + b, 0);
  if (guessed > 0.05) facts.push(`<span>${fmt(guessed, 1)} h of backup heat estimated from the meter</span>`);
  return table(["Mode", "Outdoor", ["Draw while running", "num"], ["Hours", "num"]], rows) + `<div class="statline">${facts.join("")}</div>`;
}

/** Each metered day split into heat pump, backup heat and the rest, with what the meter changed. */
function meterReview(d) {
  const p = d.power || {};
  const days = (p.review || []).slice(-10).reverse();
  if (!p.meter) return empty("Needs a whole-home energy statistic.");
  if (!days.length) return note("Nothing yet. Each day is checked once its meter readings arrive.");
  const hours = (h) => `${fmt(h, 1)} h`;
  const rows = days.map((r) => {
    const notes = [];
    if (r.rejected_h >= 0.05) notes.push(`${hours(r.rejected_h)} flagged, not on the meter`);
    if (r.added_h >= 0.05) notes.push(`${hours(r.added_h)} found on the meter`);
    if (r.possible_h >= 0.05) notes.push(`${hours(r.possible_h)} possible`);
    if (r.extra >= 0.5) notes.push(`${kwh(r.extra)} of something else alongside`);
    const strips = r.strips_h >= 0.05 ? `${kwh(r.strips)}<span class="cell-sub">${hours(r.strips_h)}</span>` : NONE;
    return [dayLabel(r.d), temp(r.out, 0), kwh(r.kwh), r.heat_pump >= 0.05 ? kwh(r.heat_pump) : NONE, strips, kwh(r.other), notes.length ? esc(notes.join("; ")) : NONE];
  });
  return table(["Day", ["Outdoor", "num"], ["House", "num"], ["Heat pump", "num"], ["Backup heat", "num"], ["Everything else", "num"], "Backup heat check"], rows);
}

function meterCheck(d) {
  const m = d.meter_check;
  const E = d.energy || {};
  if (!m) return empty("No meter check yet.");
  let verdict;
  if (m.agrees === true) verdict = ["ok", "✓", "Meter and twin agree."];
  else if (m.agrees === false) verdict = ["warn", "!", "Meter and twin disagree."];
  else verdict = ["note", "…", "Not enough data to compare."];
  const lines = [];
  const arm = m.twin_arm === "plan" ? "plan would have saved" : "saved";
  lines.push(["Twin, modeled", num(m.twin_kwh) == null ? "no figure yet" : `${kwh(m.twin_kwh)} ${arm}, over ${plural(m.twin_days || 0, "day", "days")}`]);
  if (num(m.measured_kwh) != null) {
    const unc = num(m.measured_uncertainty_kwh) != null ? ` ± ${fmt(m.measured_uncertainty_kwh, 0)}` : "";
    lines.push(["Meter, measured", `${fmt(m.measured_kwh, m.measured_kwh < 10 ? 1 : 0)}${unc} kWh saved${num(m.measured_pct) != null ? ` (${pct(m.measured_pct)})` : ""}, over ${plural(m.measured_days || 0, "day", "days")}`]);
  } else {
    const need = num(E.days_until_fit);
    lines.push(["Meter, measured", need ? `needs about ${plural(need, "more day", "more days")} without control, then days with control` : "needs days with control"]);
  }
  const t = m.ab_trial;
  if (t && (t.active || t.completed || t.optimizer_on_days || t.optimizer_off_days)) {
    const diff = num(t.difference_pct) != null ? `, ${signed(t.difference_pct, 1)}% per degree-day` : "";
    lines.push(["A/B trial", `${esc(t.verdict || "")}${diff} (${fmt(t.optimizer_on_days || 0, 0)} days on, ${fmt(t.optimizer_off_days || 0, 0)} off)${t.active ? ", running" : ""}`]);
  } else {
    lines.push(["A/B trial", "none run. The <span class=\"mono\">heatpump_optimizer.start_ab_trial</span> action alternates control on and off by day, the strongest check there is."]);
  }
  const why = m.agrees === false ? note("The savings figure is not confirmed by the meter.") : "";
  return `<div class="verdict tone-${verdict[0]}"><span class="mark" aria-hidden="true">${verdict[1]}</span>${esc(verdict[2])}</div><dl class="kv">${lines.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join("")}</dl>${why}`;
}

function renderEnergy(d, L) {
  const N = d.now || {};
  const E = d.energy || {};
  const P = d.power || {};
  const m = d.meter_check;
  const days = d.days || [];
  const recent = days.slice(-30);
  const cooling = sum(recent.map((x) => x.cool)) > sum(recent.map((x) => x.heat));
  const cutoff = (d.generated || "").slice(0, 10);
  const last30 = (E.days || []).filter((x) => dateMs(x.d) > dateMs(cutoff) - 30.5 * 24 * HOUR);
  const per = perDegree(cooling ? E.kwh_per_cdd : E.kwh_per_hdd);
  const energy = num(N.energy_today_kwh);
  const intensity = num(N.co2_intensity);
  const power = powerChart(d, L.half);
  const metered = (E.days || []).filter((x) => x.out != null && x.kwh != null).length >= 3;
  const t = (m && m.ab_trial) || {};
  const checked = !!m && (m.agrees != null || num(m.measured_kwh) != null || t.active || t.completed);
  const CO = (d.outlook || {}).cooler_outside;
  const meterLine = !P.meter
    ? "Energy is estimated from running hours. Add a whole-home energy statistic to check it against your meter."
    : P.fit
      ? `Power draw is fitted to ${plural(P.fit.days || 0, "day", "days")} of your whole-home meter.`
      : "Learning the power draw from your whole-home meter.";
  const checkCard = (W) => card("Meter check", meterCheck(d), {
    help: "Compares metered energy on days with control against a weather-adjusted baseline from days without it, and checks the result against the twin. An A/B trial is a stronger check.",
    docs: true,
  });
  return `${tiles([
    tile("Last 30 days", last30.length ? fmt(sum(last30.map((x) => x.kwh)), 0) : NONE, { unit: last30.length ? "kWh" : "", sub: last30.length ? plural(last30.length, "metered day", "metered days") : "no metered days yet" }),
    tile(cooling ? "Per cooling degree-day" : "Per heating degree-day", per ? fmt(per, 2) : NONE, {
      unit: per ? "kWh" : "",
      sub: per ? `per ${unitName()} degree-day, ${{ measured: "fitted to your meter", profile_seed: "estimated from the model" }[E.source] || ""}` : "",
    }),
    tile("Electricity rate", num(N.rate) != null ? money(N.rate, 3) : NONE, { sub: num(N.rate) != null ? "per kWh" : "not set" }),
    intensity != null && energy != null ? tile("CO₂ today", co2(energy * intensity).replace(" CO₂", ""), { sub: `at ${fmt(intensity, 0)} g per kWh` }) : "",
    cooling && CO && num(CO.share) >= 0.05 ? tile("Cooled while cooler outside", fmt(CO.share * 100, 0), { unit: "%", sub: `${fmt(CO.cooler_h, 0)} of ${fmt(CO.cooling_h, 0)} cooling hours, last ${fmt(CO.days, 0)} days` }) : "",
  ])}
  <div class="row r64">
    ${card(`${cooling ? "Cooling" : "Heating"} hours against outdoor temperature`, runtimeScatter(d, cooling, L.wide64), {
      help: "Each dot is a day. The line is the fitted trend. Ringed dots are days backup heat ran.",
    })}
    ${card("Running hours by month", monthsChart(d, L.side))}
  </div>
  ${flow(L, [
    power && (() => card("Power draw by outdoor temperature", power, { help: "What the heat pump draws while running, worked out from your whole-home meter and the hours it ran. Energy, cost and CO₂ use these figures." })),
    (W) => card(`${cooling ? "Cooling" : "Heating"} minutes by hour`, heatmap(d, cooling, W), { help: "Minutes run in each hour, last three weeks, with each day's total and mean outdoor temperature." }),
    () => card("Morning warm-ups", recoveriesTable(d, L.narrow), { help: "Each morning a warm-up ran: start, duration, and whether the house was warm by the set time." }),
    metered && ((W) => card("Metered energy against outdoor temperature", energyScatter(d, W), { help: "Each dot is a day of metered HVAC energy. Days without control form the baseline." })),
    checked && checkCard,
  ])}
  ${howWeKnow(esc(meterLine), [
    ["energy-power", "Power draw, band by band", powerFit(d)],
    ["energy-review", "Meter review, day by day", `<p class="note">Once a day's meter readings arrive, its backup heat is checked against them. A flagged run the meter never saw is dropped. Hours nothing was watching are estimated. An hour that used far more than its backup heat explains is noted and kept out of what the power draw is learned from.</p>` + meterReview(d)],
    !checked && ["energy-check", "Meter check", meterCheck(d)],
  ])}`;
}

// ── Savings ──────────────────────────────────────────────────────────

function savingsTiles(d) {
  const tw = d.twin;
  const deg = tw.degree || {};
  const cooling = deg.season === "cool";
  const out = savingsFigures(d).map(([name, value, sub]) => tile(name, value, { sub: esc(sub.replace(/\.$/, "")) }));
  if (!degreeAgrees(deg)) out.push(tile("One degree", NONE, { sub: "twin and meter disagree" }));
  else {
    // A degree more comfort, for today and for a month. The degree the other
    // way is the same figure unless the twin says otherwise, so it rides along.
    const up = deg.up || {};
    const down = deg.down || {};
    const more = cooling ? "1° cooler" : "1° warmer";
    const less = cooling ? "1° warmer" : "1° cooler";
    // In the unit the tile shows: money with a rate, otherwise kWh.
    const shown = (w) => (hasRate(d) && num(w.today_cost) != null ? w.today_cost : w.today_kwh);
    const a = num(shown(up));
    const b = num(shown(down));
    const same = a != null && b != null && Math.abs(a - b) <= 0.15 * Math.max(Math.abs(a), Math.abs(b), 1e-9);
    const other = b == null ? "" : `${less} saves ${same ? "the same" : amount(down.today_kwh, down.today_cost, d)}`;
    if (num(up.today_kwh) != null) out.push(tile(`${more}, today`, amount(up.today_kwh, up.today_cost, d), { sub: esc(["all day", other].filter(Boolean).join(", ")) }));
    else out.push(tile(`${more}, today`, NONE, { sub: "needs about 10 days this season" }));
    if (num(up.month_kwh) != null) {
      const share = num(up.month_share);
      const of = share == null ? "" : `${fmt(share * 100, 0)}% of ${cooling ? "cooling" : "heating"}`;
      out.push(tile(`${more}, a month`, amount(up.month_kwh, up.month_cost, d), { sub: esc([of, "recent weather"].filter(Boolean).join(", ")) }));
    }
  }
  const life = tw.lifetime;
  if (life && num(life.kwh) != null && life.days) out.push(tile("Saved, all time", amount(life.kwh, life.cost, d), { sub: life.since ? `since ${dateLabel(life.since)}` : "" }));
  return tiles(out);
}

/** The same figures in every unit, for the drawer. */
function unitsTable(d) {
  const tw = d.twin;
  const deg = tw.degree || {};
  const cooling = deg.season === "cool";
  const ref = tw.reference || {};
  const eff = tw.effect || {};
  const row = (name, k, c, g) => (num(k) == null ? null : [esc(name), hasRate(d) && num(c) != null ? money(c) : NONE, kwh(k), hasCo2(d) && num(g) != null ? co2(g) : NONE]);
  const rows = [
    row(`Against holding ${setpoint(cooling ? ref.cool_f : ref.heat_f)}, ${plural(ref.days || 0, "day", "days")}`, ref.saved_kwh, ref.saved_cost, ref.saved_co2_g),
    row(`${eff.key === "plan" ? "Plan would have saved" : "Saved by control"}, ${plural(eff.days || 0, "day", "days")}`, eff.kwh, eff.cost, eff.co2_g),
    deg.up && row(`${cooling ? "1° cooler" : "1° warmer"}, today`, deg.up.today_kwh, deg.up.today_cost, deg.up.today_co2_g),
    deg.down && row(`${cooling ? "1° warmer" : "1° cooler"}, today`, deg.down.today_kwh, deg.down.today_cost, deg.down.today_co2_g),
    deg.up && row(`${cooling ? "1° cooler" : "1° warmer"}, a month`, deg.up.month_kwh, deg.up.month_cost, deg.up.month_co2_g),
    deg.down && row(`${cooling ? "1° warmer" : "1° cooler"}, a month`, deg.down.month_kwh, deg.down.month_cost, deg.down.month_co2_g),
  ].filter(Boolean);
  return rows.length ? table(["Figure", ["Money", "num"], ["Energy", "num"], ["CO₂", "num"]], rows) : empty("No figures yet.");
}

function twinDaily(tw, W) {
  const rows = (tw.daily || []).slice(-60);
  if (rows.length < 2) return empty(`${plural(rows.length, "day", "days")} logged. Needs 2.`);
  let lastMonth = null;
  const bars = rows.map((r, i) => {
    const ms = dateMs(r.d);
    const month = r.d.slice(0, 7);
    const tick = i === 0 || month !== lastMonth ? U.fDate.format(ms) : null;
    lastMonth = month;
    return {
      tick,
      parts: [[r.actual || 0, r.warmup || !r.valid ? "fill drift faint" : "fill drift"]],
      read: `${dayLabel(r.d)} · actual ${kwh(r.actual)} · twin ${kwh(r.replay)} · ${temp(r.out, 0)} outdoors${r.warmup ? " · warm-up" : !r.valid ? " · partial day" : ""}`,
    };
  });
  return (
    legend([["k-box k-drift", "Actual"], ["k-indoor", "Twin, your settings"], rows.some((r) => r.warmup || !r.valid) && ["k-box k-drift k-faint", "Warm-up or partial day"]]) +
    stackedBars({ key: "twin-daily", W, h: 200, unit: "kWh per day", label: "Daily energy, actual against the twin", rows: bars, line: rows.map((r) => num(r.replay)), maxBar: 18, yMin: 5 })
  );
}

/**
 * What one more degree of comfort adds to a day, by how cold the day is.
 * The line is the trend in metered energy; each dot is the twin's runs of the
 * real days in one outdoor band, with how many days it rests on. Drawn in
 * money when a rate is set, like the tiles above it.
 */
function degreeChart(tw, W, d) {
  const deg = tw.degree || {};
  const up = (deg.up && deg.up.bins) || deg.bins || [];
  const fit = deg.fit;
  if (!up.length && !fit) return empty("Needs about 10 days of heating or cooling this season.");
  const cooling = deg.season === "cool";
  const step = num(deg.step_f) || 1;
  // The price of a kWh, from today's figure: the same one the tile shows.
  const tk = num((deg.up || {}).today_kwh);
  const tc = num((deg.up || {}).today_cost);
  const price = d && hasRate(d) && tk > 0 && tc != null ? tc / tk : null;
  const inMoney = price != null;
  const val = (b) => (inMoney ? (num(b.cost) != null ? b.cost : b.kwh * price) : b.kwh);
  const show = (v) => (inMoney ? money(v) : kwh(v, 2));
  const reg = (t) => {
    if (!fit) return null;
    const b = fit.balance;
    const k = cooling ? fit.slope * (Math.max(0, t - (b - step)) - Math.max(0, t - b)) : fit.slope * (Math.max(0, b + step - t) - Math.max(0, b - t));
    return inMoney ? k * price : k;
  };
  const fs = up.map((b) => b.bin + 2.5);
  const fLo = Math.min(...fs, cooling ? 65 : 20) - 5;
  const fHi = Math.max(...fs, cooling ? 90 : 55) + 5;
  const sStep = U.celsius ? 5 : 10;
  const xLo = Math.floor(tA(fLo) / sStep) * sStep;
  const xHi = Math.ceil(tA(fHi) / sStep) * sStep;
  // The trend runs the width of the chart.
  const toF = (v) => (U.celsius ? (v * 9) / 5 + 32 : v);
  const ts = [];
  for (let t = toF(xLo); t <= toF(xHi) + 1e-6; t += 0.5) ts.push(t);
  const yHi = Math.max(inMoney ? 0.1 : 1, ...up.map(val), ...ts.map((t) => reg(t) || 0)) * 1.25;
  // "Little", not "no": a mild day can still have a cold night, which the twin sees and a trend cannot.
  const mild = cooling ? "little cooling below" : "little heating above";
  let zoneLabelled = false;
  const under = (sx, sy, p) => {
    if (!fit) return "";
    const out = [];
    // Days too mild to need the system: a degree costs nothing there.
    const edge = sx(tA(fit.balance));
    const [z0, z1] = cooling ? [sx(xLo), edge] : [edge, sx(xHi)];
    if (z1 - z0 > 4) {
      out.push(`<path d="M${z0.toFixed(1)},${p.top.toFixed(1)}H${z1.toFixed(1)}V${p.bot.toFixed(1)}H${z0.toFixed(1)}Z" class="band"/>`);
      if (z1 - z0 >= 120) {
        out.push(label((z0 + z1) / 2, p.top + 14, `${mild} ${temp(fit.balance, 0)}`, { anchor: "middle" }));
        zoneLabelled = true;
      }
    }
    out.push(`<path d="${path(ts.map((t) => [sx(tA(t)), sy(reg(t))]))}" class="ln sp thin"/>`);
    // How many days each dot rests on, where there is room to say so.
    const gap = up.length > 1 ? Math.abs(sx(tA(up[1].bin)) - sx(tA(up[0].bin))) : 99;
    if (gap >= 30) for (const b of up) out.push(label(sx(tA(b.bin + 2.5)), sy(val(b)) - 9, plural(b.n, "day", "days"), { anchor: "middle" }));
    return out.join("");
  };
  const points = up.map((b) => ({ x: tA(b.bin + 2.5), y: val(b), r: 4.5, cls: cooling ? "cool" : "heat", title: `${temp(b.bin, 0)} to ${temp(b.bin + 5, 0)}: ${show(val(b))} for 1°, ${plural(b.n, "day", "days")}` }));
  const k = num(deg.k);
  const days = sum(up.map((b) => num(b.n) || 0));
  const drawn = scatter({ key: "degree", W, h: 170, label: "What one degree costs by outdoor temperature", x: { lo: xLo, hi: xHi, tick: (v) => `${tickLabel(v)}°` }, y: { lo: 0, hi: yHi, unit: inMoney ? "Cost per day for 1°" : "kWh per day for 1°", tick: inMoney ? (v) => money(v) : undefined }, points, under });
  const lines = [];
  if (fit && !zoneLabelled) lines.push(`${mild} ${temp(fit.balance, 0)}`);
  if (up.length && k != null && degreeAgrees(deg)) lines.push(`${Math.abs(k - 1) < 0.05 ? `Over ${plural(days, "day", "days")} the twin agrees with your meter's trend.` : `Over ${plural(days, "day", "days")} the twin puts a degree at ${fmt(k, 1)} times your meter's trend.`} Dots on few days scatter.`);
  return (
    legend([up.length && [cooling ? "k-dot k-cool" : "k-dot k-heat", "Twin, real days grouped by outdoor temperature"], fit && ["k-sp", "Your meter's trend"]]) +
    drawn +
    (lines.length ? `<div class="statline">${lines.map((t) => `<span>${esc(t)}</span>`).join("")}</div>` : "") +
    (k != null && !degreeAgrees(deg) ? note(`The twin puts a degree at ${fmt(k, 1)} times what your meter's trend does. Unsettled, so no single figure is shown.`) : "")
  );
}

/** Setback depth: what the runs say, and whether any of it clears the twin's own error. */
function setbackView(tw, d) {
  const sb = tw.setback;
  const rows = ((sb && sb.rows) || []).filter((r) => num(r.saved_kwh) != null);
  if (!sb || rows.length < 2 || !TRUSTED.includes(tw.grade)) return null;
  const inMoney = !!d && hasRate(d) && rows.every((r) => num(r.saved_cost) != null);
  const month = (r) => 30 * (inMoney ? r.saved_cost : r.saved_kwh);
  const hold = num(sb.hold_kwh);
  const miss = twinFloor(tw, sb.days) || 0;
  // A saving smaller than the twin can tell over these days is not a result.
  const real = (r) => hold > 0 && Math.abs(r.saved_kwh) / hold >= miss;
  const cooling = sb.season === "cool";
  const window = (sb.starts || []).length === 1 && (sb.ends || []).length === 1 ? `${minuteOfDay(sb.starts[0])} to ${minuteOfDay(sb.ends[0])}` : `${fmt(sb.hours, 0)} hours a day`;
  return { sb, rows, inMoney, month, real, cooling, window, show: (v) => (inMoney ? money(v) : kwh(v)), any: rows.some((r) => r.depth > 0 && real(r)) };
}

function setbackChart(tw, W, d) {
  const v = setbackView(tw, d);
  if (!v) return empty("Needs a trusted twin and about a week of days.");
  const { sb, rows, inMoney, month, real, cooling, show } = v;
  const step = num(sb.step_f) || 1;
  const own = num(sb.own_depth_f) == null ? null : sb.own_depth_f / step;
  const xs = rows.map((r) => r.depth);
  const ys = rows.map(month);
  const pad = Math.max(inMoney ? 1 : 5, (Math.max(...ys, 0) - Math.min(...ys, 0)) * 0.2);
  const yLo = Math.min(...ys, 0) < 0 ? Math.min(...ys) - pad : 0;
  const yHi = Math.max(...ys, 0) + pad;
  const xLo = Math.min(...xs);
  const xHi = Math.max(...xs);
  const under = (sx, sy, p) => {
    const out = [];
    if (own != null && own >= 0.5 && own <= xHi) {
      out.push(vline(sx(own), p.top, p.bot, "now"));
      out.push(label(sx(own) + (own > xHi - 1.5 ? -6 : 6), p.top + 12, "your schedule", { anchor: own > xHi - 1.5 ? "end" : "start" }));
    }
    out.push(`<path d="${path(rows.map((r) => [sx(r.depth), sy(month(r))]))}" class="ln ${cooling ? "cool" : "heat"}"/>`);
    return out.join("");
  };
  const points = rows.map((r) => ({
    x: r.depth, y: month(r), r: 4.5, cls: `${cooling ? "cool" : "heat"}${r.depth > 0 && !real(r) ? " faint" : ""}`,
    title: `${r.depth}° setback: ${r.depth === 0 ? "the run the others are measured against" : `${month(r) < 0 ? "costs" : "saves"} ${show(Math.abs(month(r)))} a month${real(r) ? "" : ", too small to tell"}`}, backup heat ${fmt(r.aux_h, 1)} h a day, ${fmt(r.late_h, 1)} h a day over 1° below ${setpoint(sb.comfort_f)}`,
  }));
  const drawn = scatter({ key: "setback", W, h: 170, ml: inMoney ? 52 : 44, label: "What a setback of each depth saves in a month", x: { lo: xLo, hi: xHi + 0.4, ticks: xs, tick: (t) => `${tickLabel(t)}°` }, y: { lo: yLo, hi: yHi, unit: inMoney ? "Saved per month, by depth of setback" : "kWh saved per month, by depth of setback", tick: inMoney ? (t) => money(t, Number.isInteger(t) ? 0 : 2) : undefined }, points, under });
  const deep = rows[rows.length - 1];
  const flat = rows[0];
  const solid = rows.filter((r) => r.depth > 0 && real(r));
  const best = solid.reduce((a, r) => (a == null || month(r) > month(a) ? r : a), null);
  const lines = [];
  if (!best) lines.push("Too small to tell yet at any depth.");
  else if (month(best) <= 0) lines.push("No depth saved on these days: warming back up took more than the setback saved.");
  else {
    const hold = num(sb.hold_kwh);
    const of = hold > 0 ? `, ${fmt((100 * best.saved_kwh) / hold, best.saved_kwh / hold < 0.1 ? 1 : 0)}% of ${cooling ? "cooling" : "heating"}` : "";
    const deeper = rows.filter((r) => r.depth > best.depth);
    // A curve that goes flat: the deeper setpoints were never reached.
    const flatPast = deeper.length && deeper.every((r) => Math.abs(month(r) - month(best)) <= 0.05 * Math.abs(month(best)));
    if (!deeper.length) lines.push(`Deeper kept saving, up to ${show(month(best))} a month at ${best.depth}°${of}.`);
    else if (flatPast) lines.push(`Saves ${show(month(best))} a month from ${best.depth}° on${of}. Deeper changes nothing: the house never cools that far.`);
    else lines.push(`Saves most at ${best.depth}°, ${show(month(best))} a month${of}. Deeper gives it back warming up.`);
  }
  if (num(deep.aux_h) != null && num(flat.aux_h) != null && deep.aux_h - flat.aux_h >= 0.05) lines.push(`Backup heat: ${fmt(flat.aux_h, 1)} h a day with no setback, ${fmt(deep.aux_h, 1)} h at ${deep.depth}°.`);
  if (num(deep.late_h) != null && num(flat.late_h) != null && deep.late_h - flat.late_h >= 0.5) lines.push(`At ${deep.depth}° the house is over 1° below ${setpoint(sb.comfort_f)} for ${fmt(deep.late_h - flat.late_h, 1)} h more a day.`);
  return drawn + `<div class="statline">${lines.map((t) => `<span>${esc(t)}</span>`).join("")}</div>`;
}

/** Every setback run in every unit, for the drawer. */
function setbackTable(tw, d) {
  const v = setbackView(tw, d);
  if (!v) return empty("No setback runs yet.");
  const { sb, rows } = v;
  return table(
    ["Setback", ["kWh a day", "num"], ["Saved, kWh a day", "num"], ["Saved a day", "num"], ["Backup heat, h", "num"], [`Hours over 1° below ${setpoint(sb.comfort_f)}`, "num"]],
    rows.map((r) => [`${r.depth}°`, num(sb.hold_kwh) == null ? NONE : fmt(sb.hold_kwh - r.saved_kwh, 1), r.depth === 0 ? "" : signed(r.saved_kwh, 2), r.depth === 0 || num(r.saved_cost) == null || !hasRate(d) ? "" : money(r.saved_cost), fmt(r.aux_h, 2), fmt(r.late_h, 1)])
  );
}

function auxDays(tw, W) {
  const aux = tw.aux || {};
  const days = (aux.days || []).slice(-30);
  if (!days.length) return empty("No graded days yet.");
  const win = aux.window || {};
  let lastMonth = null;
  const rows = days.map((x, i) => {
    const month = x.d.slice(0, 7);
    const tick = i === 0 || month !== lastMonth ? U.fDate.format(dateMs(x.d)) : null;
    lastMonth = month;
    return {
      tick,
      parts: [[x.recovery, "fill hatch"], [x.cold, "fill aux"], [x.other, "fill drift"]],
      read: `${dayLabel(x.d)} · ${fmt(x.recovery, 1)} h warming up · ${fmt(x.cold, 1)} h cold · ${fmt(x.other, 1)} h other`,
    };
  });
  const c = win.classes || {};
  const k = win.kwh || {};
  const cost = win.cost || {};
  const paid = (v) => (v == null || !(v > 0) ? "" : `, ${money(v)}`);
  const share = num(win.share);
  return (
    legend([["k-box k-hatch", "Warming up after a setback"], ["k-box k-aux", "Cold weather"], ["k-box k-drift", "Other"]]) +
    stackedBars({ key: "aux-days", W, h: 130, unit: "Hours per day", label: "Backup heat hours by day and cause", rows, slots: 10, maxBar: 18 }) +
    `<div class="statline"><span>warming up ${fmt(c.recovery, 1)} h, ${kwh(k.recovery, 0)}${paid(cost.recovery)}</span><span>cold ${fmt(c.cold, 1)} h, ${kwh(k.cold, 0)}${paid(cost.cold)}</span><span>other ${fmt(c.other, 1)} h</span>${share == null ? "" : `<span>${fmt(share * 100, 0)}% of heating energy${aux.kwh_label === "assumed" ? " (assumed watts)" : ""}</span>`}</div>`
  );
}

function twinErrors(tw, W) {
  const rows = (tw.by_outdoor || []).filter((r) => r.error != null);
  if (!rows.length) return empty("No graded days yet.");
  return (
    legend([["k-box k-neg", "Twin uses less than actual"], ["k-box k-pos", "More"]]) +
    divergingBars({ key: "twin-err", W, unit: "Twin minus actual, %", label: "Twin error by outdoor temperature", min: 10, tick: (v) => signed(v, 0), rows: rows.map((r) => ({ v: r.error * 100, tick: temp(r.bin, 0), title: `${temp(r.bin, 0)} to ${temp(r.bin + 10, 0)}: ${signed(r.error * 100, 0)}%, ${plural(r.n, "day", "days")}` })) })
  );
}

function yoyTable(rows, all = false) {
  if (!all) rows = (rows || []).filter((r) => !r.within_noise);
  if (!rows || !rows.length) return empty("Needs a month with last year on record.");
  const p = (v) => (num(v) == null ? NONE : `${signed(v * 100, 0)}%`);
  return table(
    ["Month", ["Total", "num"], ["House", "num"], ["Your settings", "num"], ["Days", "num"]],
    rows
      .slice()
      .reverse()
      .map((r) => {
        const m = U.fMonthYear.format(dateMs(r.month + "-15"));
        return r.within_noise ? [m, `within noise (±${fmt(r.band * 100, 0)}%)`, "", "", fmt(r.n, 0)] : [m, p(r.total), p(r.house), p(r.setpoints), fmt(r.n, 0)];
      })
  );
}

function armsTable(tw) {
  const arms = tw.arms || [];
  if (!arms.length) return empty(twinReason(tw) || "No twin days yet.");
  const base = num((arms.find((a) => a.key === "actual") || {}).kwh_day);
  // Named here rather than from the payload, whose labels are in °F.
  const cooling = (tw.degree || {}).season === "cool";
  const ref = tw.reference || {};
  const names = {
    replay: "Twin, your settings",
    reference: `Holding ${setpoint(cooling ? ref.cool_f : ref.heat_f)}`,
    warmer: cooling ? "1° cooler" : "1° warmer",
    setback: cooling ? "1° warmer" : "1° cooler",
    plan: "Its plan",
    schedule: "Your usual schedule",
    actual: "Actual",
  };
  return table(
    ["Run", ["kWh per day", "num"], ["vs actual", "num"], ["Backup heat, h", "num"], ["Mean indoor", "num"], ["Hours off setpoint", "num"]],
    arms.map((a) => ({
      cls: a.key === "actual" ? "strong" : "",
      cells: [
        esc(names[a.key] || a.label),
        fmt(a.kwh_day, 1),
        a.key === "actual" || base == null || num(a.kwh_day) == null ? "" : signed(a.kwh_day - base, 1),
        fmt(a.aux_h, 1),
        temp(a.indoor_mean, 1),
        a.off_setpoint_h == null ? "" : fmt(a.off_setpoint_h, 1),
      ],
    }))
  );
}

function renderSavings(d, L) {
  const tw = d.twin;
  if (!tw) return card("Savings", empty("No twin data yet."));
  const trusted = TRUSTED.includes(tw.grade);
  const acc = num(tw.gain) == null ? "" : `Twin ${signed((tw.gain - 1) * 100, 0)}% against the meter, daily ±${fmt((tw.daily_error || 0) * 100, 0)}%, graded ${esc(String(tw.grade).replace("_", " "))}.`;
  const ac = tw.aux_check;
  const auxNote = !ac ? "" : num(ac.days) < num(ac.needed) ? ` Backup heat is not checked yet: ${fmt(ac.days, 0)} of ${fmt(ac.needed, 0)} days with it so far, real or simulated.` : " Backup heat is not checked yet: it has run too little.";
  const auxHours = sum(Object.values(((tw.aux || {}).window || {}).classes || {}).map((v) => num(v) || 0));
  const yoy = tw.yoy || [];
  const yoyReal = yoy.some((r) => !r.within_noise);
  const sbv = setbackView(tw, d);
  const sbHelp = sbv
    ? `What setting back by each depth saves in a month, against never setting back. Each point is the twin running your last ${plural(sbv.sb.days, "day", "days")} at ${setpoint(sbv.sb.comfort_f)}, set back from ${esc(sbv.window)}${sbv.sb.from_schedule ? ", the hours your schedule sets back" : ""}, with your thermostat's early start and backup heat. A deep setback saves overnight and pays some back warming up.`
    : "";
  return `${savingsTiles(d)}
  ${flow(L, [
    (W) => card("Cost of a degree", degreeChart(tw, W, d), { meta: "modeled", help: "What one more degree of comfort adds to a day, by how cold the day is. The line is the trend in your metered energy: the same on every day that needs the system, nothing on mild days. Each dot is the twin simulating the real days in one outdoor band, a degree apart." }),
    sbv && sbv.any && ((W) => card("Setback depth", setbackChart(tw, W, d), { meta: `modeled, last ${plural(sbv.sb.days, "day", "days")}`, help: sbHelp })),
    auxHours > 0.05 && ((W) => card("Backup heat", auxDays(tw, W), { meta: "last 30 days", help: "Hours of backup (strip) heat each day, by cause." })),
    yoyReal && (() => card("Same weather, last year", yoyTable(yoy), { meta: "running time", help: "Running time this year against last year in the same weather, split into house and settings. Months within noise are left out." })),
  ])}
  ${ratePlanCard(d)}
  ${howWeKnow(esc(twinEvidence(tw)), [
    ["savings-twin", "Actual against the twin, daily", `<p class="note">The twin simulates each day with your real settings and is graded on how close it comes to your metered energy. Savings show only when the grade is good or fair. ${acc}${auxNote}</p>` + twinDaily(tw, L.full)],
    ["savings-err", "Twin error by outdoor temperature", twinErrors(tw, L.full)],
    ["savings-arms", trusted ? "The twin's runs, last 30 days (modeled)" : "The twin's runs, last 30 days", armsTable(tw)],
    ["savings-units", "The figures in money, energy and CO₂", unitsTable(d)],
    sbv && ["savings-setback", sbv.any ? "Setback depth, every run" : "Setback depth (too small to tell yet)", (sbv.any ? "" : setbackChart(tw, L.full, d)) + setbackTable(tw, d)],
    d.advice && ["savings-advice", "Every change the twin tried", adviceTable(d)],
    d.rate_compare && ["savings-rates", "Rate plans, window by window", ratePlanTable(d)],
    yoy.length && !yoyReal && ["savings-yoy", "Same weather, last year (within noise)", yoyTable(yoy, true)],
  ])}`;
}

// ── The element ──────────────────────────────────────────────────────

function storedTab() {
  try {
    const t = window.localStorage.getItem("hpo.tab");
    const k = OLD_TABS[t] || t;
    return TABS.some(([key]) => key === k) ? k : "home";
  } catch (_e) {
    return "home";
  }
}

class HeatPumpOptimizerPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._narrow = false;
    this._data = null;
    this._error = null;
    this._fetchedAt = 0;
    this._fetching = false;
    this._tab = storedTab();
    this._open = new Set();
    this._forms = {};
    this._charts = {};
    this._key = "";
    this._registry = null;
    this._switchId = null;
    this._width = 0;
    this._raf = null;
    this._resize = null;
  }

  connectedCallback() {
    this._build();
    if (typeof ResizeObserver !== "undefined" && !this._resize) {
      // Charts are drawn at the measured width, so a resize means a redraw.
      this._resize = new ResizeObserver(() => {
        if (Math.abs((this._main.clientWidth || 0) - this._width) > 8) this._schedule();
      });
      this._resize.observe(this._main);
    }
    this._schedule();
  }

  disconnectedCallback() {
    if (this._raf) cancelAnimationFrame(this._raf);
    this._raf = null;
    if (this._resize) this._resize.disconnect();
    this._resize = null;
  }

  set hass(hass) {
    this._hass = hass;
    this._build();
    this._menu.hass = hass;
    this._fetch();
    // Re-render only when something the panel shows from hass changes:
    // HA pushes a new hass for every state change in the house.
    const ctl = this._control();
    const key = JSON.stringify([ctl && ctl.state, hass.themes && hass.themes.darkMode, hass.config && hass.config.unit_system, hass.config && hass.config.currency, hass.locale, hass.dockedSidebar]);
    if (key !== this._key) {
      this._key = key;
      this._schedule();
    }
  }

  set narrow(v) {
    this._narrow = !!v;
    this._build();
    this._menu.narrow = this._narrow;
    this._schedule();
  }

  set panel(_v) {}

  /** The Control switch: the integration's switch entity, if there is one. */
  _control() {
    const reg = (this._hass && this._hass.entities) || {};
    if (reg !== this._registry) {
      // Looked up when the registry changes, not on every state change.
      this._registry = reg;
      const entry = Object.values(reg).find((e) => e && e.platform === "heatpump_optimizer" && String(e.entity_id).startsWith("switch."));
      this._switchId = entry ? entry.entity_id : null;
    }
    if (!this._switchId) return null;
    const st = this._hass.states[this._switchId];
    return { id: this._switchId, state: st ? st.state : "unavailable" };
  }

  async _fetch(force = false) {
    const hass = this._hass;
    if (this._fetching || !hass || typeof hass.callWS !== "function") return;
    // The coordinator updates every 5 minutes; after an error, try again sooner.
    if (!force && Date.now() - this._fetchedAt < (this._error ? 30e3 : 5 * 60e3)) return;
    this._fetching = true;
    this._fetchedAt = Date.now();
    try {
      this._data = await hass.callWS({ type: "heatpump_optimizer/dashboard" });
      this._error = null;
    } catch (e) {
      this._error = (e && (e.message || e.code)) || "unknown error";
    } finally {
      this._fetching = false;
      this._schedule();
    }
  }

  _build() {
    if (this._main) return;
    const style = document.createElement("style");
    style.textContent = PANEL_CSS;
    const root = document.createElement("div");
    root.className = "root";
    root.innerHTML = `
      <header class="top">
        <div class="toolbar">
          <ha-menu-button></ha-menu-button>
          <h1>Heat Pump</h1>
          <span class="updated" aria-live="off"></span>
        </div>
        <div class="tabs" role="tablist" aria-label="Heat pump views">
          ${TABS.map(([k, name]) => `<button class="tab" type="button" role="tab" id="tab-${k}" data-tab="${k}" aria-controls="tabpanel">${name}</button>`).join("")}
        </div>
      </header>
      <main id="tabpanel" class="content" role="tabpanel"></main>
      <svg class="defs" width="0" height="0" aria-hidden="true" focusable="false"><defs>
        <pattern id="hpo-hatch" width="6" height="6" patternUnits="userSpaceOnUse" patternTransform="rotate(45)"><rect width="6" height="6" class="hatch-bg"/><line x1="1.5" y1="0" x2="1.5" y2="6" class="hatch-line"/></pattern>
      </defs></svg>`;
    this.shadowRoot.append(style, root);
    this._root = root;
    this._main = root.querySelector("main");
    this._menu = root.querySelector("ha-menu-button");
    this._updated = root.querySelector(".updated");
    const tabs = [...root.querySelectorAll(".tab")];
    tabs.forEach((el) => el.addEventListener("click", () => this._select(el.dataset.tab, false)));
    root.querySelector(".tabs").addEventListener("keydown", (ev) => {
      const i = TABS.findIndex(([k]) => k === this._tab);
      const to = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: TABS.length - 1 }[ev.key];
      if (to == null) return;
      ev.preventDefault();
      this._select(TABS[(to + TABS.length) % TABS.length][0], true);
    });
    this._syncTabs();
  }

  _select(tab, focus) {
    this._tab = tab;
    try {
      window.localStorage.setItem("hpo.tab", tab);
    } catch (_e) {
      // private mode: the choice just does not persist
    }
    this._syncTabs();
    if (focus) this.shadowRoot.getElementById("tab-" + tab).focus();
    this._render();
  }

  /** Tab state lives on the buttons, which are never rebuilt, so focus stays put. */
  _syncTabs() {
    for (const el of this._root.querySelectorAll(".tab")) {
      const on = el.dataset.tab === this._tab;
      el.setAttribute("aria-selected", String(on));
      el.tabIndex = on ? 0 : -1;
    }
    this._main.setAttribute("aria-labelledby", "tab-" + this._tab);
  }

  _schedule() {
    if (this._raf || !this.isConnected) return;
    this._raf = requestAnimationFrame(() => {
      this._raf = null;
      this._render();
    });
  }

  _render() {
    if (!this._hass || !this._main) return;
    U = context(this._hass);
    OPEN = this._open;
    FORMS = this._forms;
    VIEW = this._view || "own";
    CHARTS = {};
    const width = this._main.clientWidth || this.clientWidth || 1200;
    this._width = width;
    const pad = width < 600 ? 12 : 16;
    const inner = Math.min(width, 1400) - 2 * pad;
    const two = inner >= 880;
    const three = inner >= 1120;
    const gap = 12;
    const fit = (w) => Math.max(240, Math.floor(w - 34));
    const L = {
      two,
      narrow: width < 600,
      full: fit(inner),
      wide64: fit(two ? (inner - gap) * 0.64 : inner),
      side: fit(two ? (inner - gap) * 0.36 : inner),
          half: fit(two ? (inner - gap) / 2 : inner),
    };
    const dark = !!(this._hass.themes && this._hass.themes.darkMode);
    this._root.className = ["root", dark ? "dark" : "", two ? "" : "one", three ? "" : "two", width < 600 ? "narrow" : ""].filter(Boolean).join(" ");
    this._root.classList.toggle("menu-hidden", !this._narrow && this._hass.dockedSidebar !== "always_hidden");
    this._main.style.padding = `${pad}px`;

    // Keep focus on a chart or a summary across the redraw.
    const active = this.shadowRoot.activeElement;
    let refocus = null;
    if (active && this._main.contains(active)) {
      const ds = active.dataset;
      const parent = active.parentElement && active.parentElement.dataset.key;
      if (ds.chart) refocus = `[data-chart="${ds.chart}"]`;
      else if (parent) refocus = `[data-key="${parent}"] > summary`;
      else if (ds.toggle) refocus = `[data-toggle="${ds.toggle}"]`;
      else if (ds.control) refocus = "[data-control]";
      else if (ds.view) refocus = `[data-view="${ds.view}"]`;
      else if (active.name && active.form && active.form.dataset.form) refocus = `form[data-form="${active.form.dataset.form}"] [name="${active.name}"]`;
    }

    let html;
    const d = this._data;
    if (!d) {
      html = this._error
        ? card("Heat Pump Optimizer", `<p class="empty">Could not load the dashboard: ${esc(this._error)}. If the integration is still starting, this page fills in on its own.</p>`)
        : card("Heat Pump Optimizer", empty("Loading…"));
    } else {
      try {
        const render = { home: renderHome, today: renderToday, house: renderHouse, energy: renderEnergy, savings: renderSavings }[this._tab];
        html = render(d, L, this._control());
      } catch (e) {
        console.warn("HPO: render failed", e);
        html = card("Heat Pump Optimizer", empty("This view could not be drawn."));
      }
    }
    this._main.innerHTML = html;
    this._charts = CHARTS;
    this._updated.textContent = d && d.generated ? `Updated ${clock(stampMs(d.generated))}` : "";
    this._bind();
    const el = refocus && this._main.querySelector(refocus);
    if (el) el.focus();
  }

  _bind() {
    const root = this._main;
    for (const el of root.querySelectorAll("details[data-key]")) {
      el.addEventListener("toggle", () => {
        const key = el.dataset.key;
        if (el.dataset.def === "open") el.open ? this._open.delete("shut-" + key) : this._open.add("shut-" + key);
        else el.open ? this._open.add(key) : this._open.delete(key);
      });
    }
    for (const el of root.querySelectorAll("[data-toggle]")) {
      el.addEventListener("click", () => {
        const key = el.dataset.toggle;
        const help = this.shadowRoot.getElementById(key);
        const open = !this._open.has(key);
        if (open) this._open.add(key);
        else this._open.delete(key);
        el.setAttribute("aria-expanded", String(open));
        if (help) help.hidden = !open;
      });
    }
    for (const el of root.querySelectorAll("[data-view]")) {
      el.addEventListener("click", () => {
        this._view = el.dataset.view;
        this._render();
      });
    }
    for (const el of root.querySelectorAll("[data-goto]")) {
      el.addEventListener("click", () => {
        if (el.dataset.open) this._open.add(el.dataset.open);
        this._select(el.dataset.goto, false);
      });
    }
    for (const el of root.querySelectorAll("[data-control]")) {
      el.addEventListener("click", async () => {
        const ctl = this._control();
        if (!ctl) return;
        el.disabled = true;
        try {
          await this._hass.callService("switch", el.dataset.control === "on" ? "turn_on" : "turn_off", { entity_id: ctl.id });
        } catch (e) {
          console.warn("HPO: control switch failed", e);
        }
        this._fetch(true);
      });
    }
    for (const el of root.querySelectorAll("form[data-form]")) this._bindForm(el);
    for (const el of root.querySelectorAll("[data-call]")) {
      el.addEventListener("click", async () => {
        el.disabled = true;
        try {
          await this._hass.callService("heatpump_optimizer", el.dataset.call, {});
        } catch (e) {
          console.warn("HPO: action failed", e);
        }
        this._fetchedAt = 0;
        this._fetch(true);
      });
    }
    for (const svg of root.querySelectorAll("svg[data-chart]")) this._crosshair(svg);
  }

  /** A form that calls one of the integration's actions, then reloads the dashboard. */
  _bindForm(el) {
    const key = el.dataset.form;
    const st = (this._forms[key] = this._forms[key] || { values: {} });
    const read = () => {
      const data = {};
      for (const [name, value] of new FormData(el)) {
        st.values[name] = value;
        if (value === "") continue;
        data[name] = el.elements[name] && el.elements[name].type === "number" ? Number(value) : value;
      }
      return data;
    };
    el.addEventListener("input", () => {
      read();
      st.armed = false;
    });
    el.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      if (st.busy || (typeof el.reportValidity === "function" && !el.reportValidity())) return;
      const data = read();
      if (el.dataset.confirm && !st.armed) {
        Object.assign(st, { armed: true, msg: el.dataset.confirm, tone: "warn" });
        this._render();
        return;
      }
      Object.assign(st, { busy: true, armed: false, msg: "Working…", tone: "note" });
      this._render();
      try {
        await this._hass.callService("heatpump_optimizer", el.dataset.service, data);
        Object.assign(st, { msg: el.dataset.done || "Done.", tone: "ok", values: {} });
      } catch (e) {
        Object.assign(st, { msg: (e && e.message) || "That did not work.", tone: "bad" });
      }
      st.busy = false;
      this._fetchedAt = 0;
      this._render();
      this._fetch(true);
    });
  }

  /** Hover, touch and arrow-key readout for a chart with stops. */
  _crosshair(svg) {
    const c = this._charts[svg.dataset.chart];
    const out = this.shadowRoot.getElementById("ro-" + svg.dataset.chart);
    const cross = svg.querySelector(".cross");
    if (!c || !out || !cross || !c.stops.length) return;
    let at = -1;
    const show = (i) => {
      at = Math.max(0, Math.min(c.stops.length - 1, i));
      const [px, text] = c.stops[at];
      cross.setAttribute("x1", px.toFixed(1));
      cross.setAttribute("x2", px.toFixed(1));
      cross.setAttribute("visibility", "visible");
      out.textContent = text;
    };
    const hide = () => {
      at = -1;
      cross.setAttribute("visibility", "hidden");
      out.textContent = c.rest;
    };
    const nearest = (ev) => {
      const box = svg.getBoundingClientRect();
      const px = ((ev.clientX - box.left) * svg.viewBox.baseVal.width) / (box.width || 1);
      let best = 0;
      for (let i = 1; i < c.stops.length; i++) if (Math.abs(c.stops[i][0] - px) < Math.abs(c.stops[best][0] - px)) best = i;
      return best;
    };
    svg.addEventListener("pointermove", (ev) => show(nearest(ev)));
    svg.addEventListener("pointerdown", (ev) => show(nearest(ev)));
    svg.addEventListener("pointerleave", (ev) => ev.pointerType === "mouse" && hide());
    svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", (ev) => {
      const big = Math.max(1, Math.round(c.stops.length / 12));
      const to = { ArrowRight: at + 1, ArrowLeft: at < 0 ? c.stops.length - 1 : at - 1, PageUp: at - big, PageDown: at + big, Home: 0, End: c.stops.length - 1 }[ev.key];
      if (ev.key === "Escape") return hide();
      if (to == null) return;
      ev.preventDefault();
      show(to);
    });
  }
}

// ── Styles ───────────────────────────────────────────────────────────

const PANEL_CSS = `
  :host {
    display: block;
    min-height: 100%;
    background: var(--primary-background-color, #fafafa);
    color: var(--primary-text-color, #212121);
    font-family: var(--ha-font-family-body, var(--mdc-typography-font-family, var(--paper-font-body1_-_font-family, Roboto, "Noto Sans", sans-serif)));
    -webkit-font-smoothing: antialiased;
    --bg-card: var(--ha-card-background, var(--card-background-color, #fff));
    --fg: var(--primary-text-color, #212121);
    --fg2: var(--secondary-text-color, #727272);
    --line: var(--divider-color, rgba(0, 0, 0, 0.12));
    --accent: var(--primary-color, #03a9f4);
    --ok: var(--success-color, #43a047);
    --warn: var(--warning-color, #ffa600);
    --bad: var(--error-color, #db4437);
    --note: var(--info-color, #039be5);
  }
  .root {
    --s-indoor: #2a78d6; --s-heat: #eb6834; --s-out: #1baf7a; --s-aux: #e34948; --s-cool: #6250d6;
    --q1: #cde2fb; --q2: #86b6ef; --q3: #3987e5; --q4: #184f95;
  }
  .root.dark {
    --s-indoor: #4b93ea; --s-heat: #e56a35; --s-out: #22b582; --s-aux: #ea6c6c; --s-cool: #998ff0;
    --q1: #184f95; --q2: #256abf; --q3: #3987e5; --q4: #9ec5f4;
  }
  * { box-sizing: border-box; }
  a { color: var(--accent); }
  button { font: inherit; }
  :focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

  .top {
    position: sticky; top: 0; z-index: 2;
    background: var(--app-header-background-color, var(--primary-background-color, #fafafa));
    color: var(--app-header-text-color, var(--primary-text-color, #212121));
    border-bottom: var(--app-header-border-bottom, 1px solid var(--divider-color, rgba(0, 0, 0, 0.12)));
  }
  .toolbar { display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px); padding: 0 12px; }
  .menu-hidden ha-menu-button { display: none; }
  .toolbar h1 { flex: 1; margin: 0 0 0 8px; font-size: 20px; font-weight: 400; line-height: 1.2; }
  .updated { font-size: 12px; opacity: 0.75; font-variant-numeric: tabular-nums; }
  .tabs { display: flex; gap: 2px; padding: 0 8px; overflow-x: auto; scrollbar-width: none; }
  .tab {
    appearance: none; background: none; border: 0; border-bottom: 2px solid transparent; color: inherit; opacity: 0.72;
    padding: 10px 14px; min-height: 44px; font-size: 14px; font-weight: 500; cursor: pointer; white-space: nowrap;
  }
  .tab:hover { opacity: 1; }
  .tab[aria-selected="true"] { opacity: 1; border-bottom-color: var(--accent); }
  .tab:focus-visible { outline-offset: -2px; }

  .content { max-width: 1400px; margin: 0 auto; }
  .card {
    background: var(--bg-card);
    border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--line));
    border-radius: var(--ha-card-border-radius, 12px);
    box-shadow: var(--ha-card-box-shadow, none);
    padding: 16px; margin: 0 0 12px; min-width: 0;
  }
  .card-head { display: flex; align-items: baseline; gap: 12px; margin-bottom: 10px; }
  .card-head h2 { margin: 0; font-size: 16px; font-weight: 500; line-height: 1.3; flex: 1 1 0; min-width: 0; }
  .meta { font-size: 12px; color: var(--fg2); font-variant-numeric: tabular-nums; text-align: right; flex: 0 1 auto; }
  .narrow .card-head { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 2px 12px; }
  .narrow .card-head .meta { grid-row: 2; grid-column: 1 / -1; text-align: left; }
  .narrow .card-head .info { grid-row: 1; grid-column: 2; }
  .info {
    flex: none; align-self: center; width: 22px; height: 22px; border-radius: 50%; border: 1px solid var(--fg2); background: none;
    color: var(--fg2); font-size: 12px; font-weight: 700; font-style: italic; font-family: Georgia, serif; line-height: 1; cursor: pointer; padding: 0;
  }
  .info[aria-expanded="true"] { border-color: var(--accent); color: var(--accent); }
  .help { margin: -2px 0 12px; font-size: 13px; line-height: 1.5; color: var(--fg2); max-width: 75ch; }
  .row { display: grid; gap: 12px; margin-bottom: 12px; align-items: stretch; }
  .row > .card { margin: 0; }
  .r2 { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .r64 { grid-template-columns: minmax(0, 64fr) minmax(0, 36fr); }
  .one .row { grid-template-columns: minmax(0, 1fr); }

  .tiles, .tile-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px 20px; }
  .narrow .tiles, .narrow .tile-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .tile { min-width: 0; }
  .tile-label { font-size: 13px; color: var(--fg2); }
  .tile-value { font-size: 26px; font-weight: 400; line-height: 1.3; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
  .narrow .tile-value { font-size: 22px; }
  .tile-value small { font-size: 14px; margin-left: 3px; color: var(--fg2); }
  .tile-sub { font-size: 12px; color: var(--fg2); line-height: 1.4; }
  .empty { margin: 8px 0; font-size: 14px; color: var(--fg2); }
  .note { margin: 12px 0 0; font-size: 13px; color: var(--fg2); line-height: 1.5; }
  .muted, .hint { color: var(--fg2); }
  .hint { font-size: 13px; line-height: 1.45; margin: 4px 0 0; }

  .status { display: flex; gap: 16px 24px; flex-wrap: wrap; align-items: center; }
  .status-main { flex: 1 1 420px; min-width: 0; }
  .status-word { display: flex; align-items: center; gap: 8px; font-size: 13px; font-weight: 500; color: var(--fg2); }
  .dot { width: 10px; height: 10px; border-radius: 50%; background: var(--tone); flex: none; }
  .status-line { margin: 4px 0 0; font-size: 18px; line-height: 1.4; }
  .narrow .status-line { font-size: 16px; }
  .facts { margin: 8px 0 0; font-size: 14px; color: var(--fg); font-variant-numeric: tabular-nums; }
  .status-action { flex: 0 1 260px; }
  .status-action .hint { margin-top: 6px; font-size: 12px; }
  .tone-ok { --tone: var(--ok); }
  .tone-warn { --tone: var(--warn); }
  .tone-bad { --tone: var(--bad); }
  .tone-note { --tone: var(--note); }
  .btn {
    appearance: none; border: 1px solid var(--accent); background: none; color: var(--fg); border-radius: 18px;
    min-height: 36px; padding: 6px 16px; font-size: 14px; font-weight: 500; cursor: pointer;
  }
  .btn.primary { background: var(--accent); color: var(--text-primary-color, #fff); }
  .btn:disabled { opacity: 0.5; cursor: default; }
  .alert { display: flex; align-items: center; gap: 10px; margin: 0 0 12px; padding: 10px 14px; border-radius: 8px; font-size: 14px; background: color-mix(in srgb, var(--tone) 12%, var(--bg-card)); border: 1px solid color-mix(in srgb, var(--tone) 40%, transparent); }

  .figs { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px 24px; }
  .figs.two { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .evidence { margin: 12px 0 0; font-size: 13px; color: var(--fg2); line-height: 1.5; }
  .details-card .evidence { margin: 4px 0 10px; }
  .seg-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px; margin: 0 0 10px; }
  .seg { display: inline-flex; border: 1px solid var(--line); border-radius: 8px; overflow: hidden; flex: none; }
  .seg-btn { background: none; border: 0; margin: 0; padding: 6px 12px; font: inherit; font-size: 13px; color: var(--fg2); cursor: pointer; }
  .seg-btn + .seg-btn { border-left: 1px solid var(--line); }
  .seg-btn[aria-pressed="true"] { background: var(--accent); color: var(--text-primary-color, #fff); }
  .seg-note { margin: 0; font-size: 13px; color: var(--fg2); flex: 1 1 260px; }
  .link { background: none; border: 0; padding: 0; margin: 0; font: inherit; color: var(--accent); cursor: pointer; text-decoration: underline; }
  .one .figs { grid-template-columns: minmax(0, 1fr); }
  .fig { min-width: 0; }
  .fig-label { font-size: 13px; color: var(--fg2); }
  .fig-value { font-size: 26px; line-height: 1.3; font-variant-numeric: tabular-nums; }
  .fig-sub { font-size: 13px; font-variant-numeric: tabular-nums; }
  .fig-note { margin: 6px 0 0; font-size: 12px; color: var(--fg2); line-height: 1.45; }
  .pair { display: flex; flex-wrap: wrap; align-items: baseline; gap: 2px 8px; margin-top: 4px; font-variant-numeric: tabular-nums; }
  .pair b { font-size: 20px; font-weight: 400; }
  .pair .muted { font-size: 12px; flex-basis: 100%; }

  .stages { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px 20px; }
  .two .stages { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .narrow .stages { grid-template-columns: minmax(0, 1fr); }
  .stage { display: flex; gap: 10px; min-width: 0; }
  .stage .mark { flex: none; width: 22px; height: 22px; border-radius: 50%; display: grid; place-items: center; font-size: 13px; border: 2px solid var(--fg2); color: #fff; }
  .stage.done .mark { background: var(--ok); border-color: var(--ok); }
  .stage.now .mark { border-color: var(--note); background: conic-gradient(var(--note) 0 50%, transparent 0); }
  .stage-name { font-weight: 500; font-size: 14px; margin: 1px 0 6px; }
  .stage ul { list-style: none; margin: 0; padding: 0; }
  .stage ul li { font-size: 13px; line-height: 1.45; margin: 0 0 8px; color: var(--fg); }
  .stage ul li.ok { color: var(--fg2); }
  .tick { color: var(--ok); font-weight: 700; }
  .stage ul li .bar { margin: 4px 0 2px; }
  .est { display: block; font-size: 12px; color: var(--fg2); }
  .sr { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
  .bar { display: block; height: 6px; border-radius: 3px; background: color-mix(in srgb, var(--fg) 12%, transparent); overflow: hidden; }
  .bar i { display: block; height: 100%; background: var(--accent); border-radius: 3px; }

  .cov { display: grid; gap: 12px; }
  .cov-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 4px 10px; align-items: center; font-size: 13px; }
  .cov-row .bar { grid-column: 1 / -1; grid-row: 2; }
  .num { text-align: right; font-variant-numeric: tabular-nums; }

  .verdict { display: flex; align-items: center; gap: 10px; font-size: 18px; margin: 4px 0 12px; }
  .verdict .mark { width: 26px; height: 26px; border-radius: 50%; display: grid; place-items: center; background: var(--tone); color: #fff; font-size: 15px; font-weight: 700; flex: none; }
  .kv { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 6px 16px; margin: 0; font-size: 13px; }
  .kv dt { color: var(--fg2); }
  .kv dd { margin: 0; font-variant-numeric: tabular-nums; }
  .narrow .kv { grid-template-columns: minmax(0, 1fr); gap: 2px; }
  .narrow .kv dd { margin-bottom: 8px; }

  .legend { display: flex; flex-wrap: wrap; gap: 4px 14px; margin: 0 0 6px; font-size: 12px; color: var(--fg2); }
  .legend span { display: inline-flex; align-items: center; gap: 6px; }
  .legend-q { margin: 6px 0 0; }
  .key { display: inline-block; width: 16px; height: 0; border-top: 2px solid var(--fg2); }
  .key.k-dash { border-top-style: dashed; }
  .key.k-indoor { border-color: var(--s-indoor); }
  .key.k-out { border-color: var(--s-out); }
  .key.k-heat { border-color: var(--s-heat); }
  .key.k-cool { border-color: var(--s-cool); }
  .key.k-aux { border-color: var(--s-aux); }
  .key.k-sp { border-color: var(--fg); border-top-width: 1.5px; }
  .key.k-dot { width: 9px; height: 9px; border: 0; border-radius: 50%; background: var(--fg2); }
  .key.k-box { width: 11px; height: 11px; border: 0; border-radius: 2px; background: var(--fg2); }
  .key.k-dot.k-indoor, .key.k-box.k-indoor, .key.k-box.k-neg { background: var(--s-indoor); }
  .key.k-dot.k-heat, .key.k-box.k-heat { background: var(--s-heat); }
  .key.k-dot.k-cool, .key.k-box.k-cool { background: var(--s-cool); }
  .key.k-dot.k-aux, .key.k-box.k-aux, .key.k-box.k-pos { background: var(--s-aux); }
  .key.k-box.k-hatch { background: repeating-linear-gradient(45deg, var(--s-aux) 0 2px, color-mix(in srgb, var(--s-aux) 30%, transparent) 2px 4.5px); }
  .key.k-box.k-expect { background: none; border: 1.5px dashed var(--s-heat); }
  .key.k-box.k-expect.k-cool { border-color: var(--s-cool); }
  .key.k-faint { opacity: 0.4; }
  .key.k-ring { box-shadow: 0 0 0 1.5px var(--fg); }
  .key.k-dot.k-drift.k-ring { background: none; box-shadow: inset 0 0 0 2px var(--fg2); }
  .key.k-band, .key.k-fan { width: 14px; height: 10px; border: 0; border-radius: 2px; }
  .key.k-band { background: color-mix(in srgb, var(--fg) 13%, transparent); }
  .key.k-fan { background: color-mix(in srgb, var(--s-indoor) 24%, transparent); }
  .legend-q .key { width: 12px; height: 10px; border: 0; }
  .key.q0 { background: color-mix(in srgb, var(--fg) 7%, transparent); }
  .key.q1 { background: var(--q1); } .key.q2 { background: var(--q2); } .key.q3 { background: var(--q3); } .key.q4 { background: var(--q4); }

  .readout { min-height: 18px; margin: 0 0 4px; font-size: 12px; color: var(--fg); text-align: right; font-variant-numeric: tabular-nums; }
  .chart { display: block; max-width: 100%; height: auto; overflow: visible; touch-action: pan-y; }
  .chart[data-chart] { cursor: crosshair; border-radius: 4px; }
  .chart text { font-size: 11px; fill: var(--fg2); font-variant-numeric: tabular-nums; }
  .chart text.unit { fill: var(--fg); font-weight: 500; }
  .chart text.strong { fill: var(--fg); font-weight: 600; }
  .grid { stroke: var(--line); stroke-width: 1; }
  .axis { stroke: var(--fg2); stroke-width: 1; opacity: 0.6; }
  .mark { stroke: var(--fg2); stroke-width: 1; stroke-dasharray: 2 3; }
  .now, .cross { stroke: var(--fg); stroke-width: 1; }
  .cross { opacity: 0.6; pointer-events: none; }
  .future { fill: color-mix(in srgb, var(--fg) 3%, transparent); }
  rect.dear { fill: color-mix(in srgb, var(--warn) 14%, transparent); }
  .key.k-box.k-dear { background: color-mix(in srgb, var(--warn) 45%, transparent); }
  .advice { list-style: none; margin: 0; padding: 0; counter-reset: adv; }
  .advice li { display: flex; align-items: baseline; justify-content: space-between; gap: 16px; padding: 9px 0; border-bottom: 1px solid color-mix(in srgb, var(--line) 60%, transparent); }
  .advice li:last-child { border-bottom: 0; }
  .adv-what { font-size: 15px; }
  .adv-cost { font-size: 12px; color: var(--fg2); margin-top: 2px; }
  .adv-value { font-size: 20px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .after { margin-top: 12px; }
  .svc { margin: 12px 0 0; }
  .fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px 16px; }
  .field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--fg2); }
  .field.wide { grid-column: 1 / -1; }
  .field input, .field select {
    font: inherit; font-size: 14px; color: var(--fg); background: var(--bg-card); border: 1px solid var(--line); border-radius: 6px;
    padding: 7px 8px; min-width: 0; box-sizing: border-box; width: 100%;
  }
  .form-foot { display: flex; align-items: center; gap: 12px; margin-top: 12px; flex-wrap: wrap; }
  .form-msg { font-size: 13px; color: var(--tone, var(--fg2)); }
  .band { fill: color-mix(in srgb, var(--fg) 10%, transparent); }
  .fan { fill: color-mix(in srgb, var(--s-indoor) 18%, transparent); }
  .ln { fill: none; stroke-width: 2; stroke-linejoin: round; stroke-linecap: round; }
  .ln.thin { stroke-width: 1.5; }
  .ln.dash { stroke-dasharray: 6 4; }
  .ln.faint, .pt.faint, rect.faint { opacity: 0.4; }
  .ln.indoor { stroke: var(--s-indoor); }
  .ln.out { stroke: var(--s-out); }
  .ln.heat { stroke: var(--s-heat); }
  .ln.cool { stroke: var(--s-cool); }
  .ln.drift { stroke: var(--fg2); }
  .ln.sp { stroke: var(--fg); stroke-width: 1.5; }
  .pt { stroke: var(--bg-card); stroke-width: 1.5; fill: var(--fg2); }
  .pt.indoor { fill: var(--s-indoor); }
  .pt.heat { fill: var(--s-heat); }
  .pt.cool { fill: var(--s-cool); }
  .pt.aux { fill: var(--s-aux); }
  .pt.ring { stroke: var(--fg); }
  .pt.drift.ring { fill: none; stroke: var(--fg2); stroke-width: 2; }
  rect.fill { fill: var(--fg2); }
  rect.fill.heat { fill: var(--s-heat); }
  rect.fill.cool { fill: var(--s-cool); }
  rect.fill.aux { fill: var(--s-aux); }
  rect.fill.hatch { fill: url(#hpo-hatch); }
  rect.neg { fill: var(--s-indoor); }
  rect.pos { fill: var(--s-aux); }
  rect.expect { fill: none; stroke: var(--s-heat); stroke-width: 1.5; stroke-dasharray: 3 2; }
  rect.expect.cool { stroke: var(--s-cool); }
  .hatch-bg { fill: color-mix(in srgb, var(--s-aux) 30%, transparent); }
  .hatch-line { stroke: var(--s-aux); stroke-width: 2.5; }
  rect.q0 { fill: color-mix(in srgb, var(--fg) 6%, transparent); }
  rect.q1 { fill: var(--q1); } rect.q2 { fill: var(--q2); } rect.q3 { fill: var(--q3); } rect.q4 { fill: var(--q4); }
  .defs { position: absolute; }

  .statline { display: flex; flex-wrap: wrap; gap: 4px 18px; margin-top: 8px; font-size: 12px; color: var(--fg2); font-variant-numeric: tabular-nums; }
  .tbl-wrap { overflow-x: auto; }
  .tbl { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
  .tbl th { text-align: left; padding: 6px 12px 6px 0; font-size: 12px; font-weight: 500; color: var(--fg2); border-bottom: 1px solid var(--line); white-space: nowrap; }
  .tbl td { padding: 7px 12px 7px 0; border-bottom: 1px solid color-mix(in srgb, var(--line) 60%, transparent); white-space: nowrap; }
  .tbl tr:last-child td { border-bottom: 0; }
  .tbl .num { text-align: right; }
  .tbl td.wrap { white-space: normal; }
  .cell-sub { display: block; font-size: 12px; color: var(--fg2); }
  .tbl tr.strong td { font-weight: 600; }
  .tbl tr.planrow td { color: var(--fg2); }
  .tbl.facts tr td:last-child { color: var(--fg2); }
  .tbl.facts tr.good td:last-child { color: var(--ok); }
  .tbl.facts tr.bad td:last-child { color: var(--bad); }
  .mono { font-family: var(--code-font-family, ui-monospace, SFMono-Regular, Menlo, Consolas, monospace); font-size: 12px; white-space: normal; overflow-wrap: anywhere; }
  .inbar { display: inline-block; width: 56px; height: 8px; margin-right: 8px; vertical-align: middle; border-radius: 0 4px 4px 0; background: color-mix(in srgb, var(--fg) 8%, transparent); }
  .inbar i { display: block; height: 8px; border-radius: 0 4px 4px 0; background: var(--s-heat); }
  .narrow .tbl thead { display: none; }
  .narrow .tbl, .narrow .tbl tbody, .narrow .tbl tr, .narrow .tbl td { display: block; width: 100%; }
  .narrow .tbl tr { padding: 8px 0; border-bottom: 1px solid var(--line); }
  .narrow .tbl tr:last-child { border-bottom: 0; }
  .narrow .tbl td { display: flex; justify-content: space-between; gap: 12px; padding: 2px 0; border: 0; white-space: normal; text-align: right; }
  .narrow .tbl td::before { content: attr(data-label); color: var(--fg2); text-align: left; flex: none; max-width: 50%; }
  /* A column marked "wide" is extra detail: it is left off a phone. Never mark the figure a card exists for. */
  .narrow .tbl td:empty, .narrow .tbl .wide { display: none; }
  .narrow .tbl td:first-child { font-weight: 500; text-align: left; }
  .narrow .tbl td:first-child::before { content: none; }

  details { border-top: 1px solid var(--line); }
  details:first-of-type { border-top: 0; }
  summary { cursor: pointer; padding: 10px 0; font-size: 14px; font-weight: 500; list-style-position: inside; }
  summary::marker { color: var(--fg2); }
  .details-body { padding: 0 0 12px; }
  .details-card .card-head { margin-bottom: 0; }

  @media (prefers-reduced-motion: no-preference) {
    .tab, .btn, .info { transition: color 0.15s, background-color 0.15s, border-color 0.15s, opacity 0.15s; }
  }
`;

// The script can be evaluated twice in one tab (an update changes its URL
// while the old copy is still loaded); defining the element again throws.
if (!customElements.get("heatpump-optimizer-panel")) {
  customElements.define("heatpump-optimizer-panel", HeatPumpOptimizerPanel);
}
