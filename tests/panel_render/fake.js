// A fake Home Assistant and dashboard payload for rendering the panel.
//
// The payload has the shape coordinator_dashboard.py's dashboard_payload()
// returns (temperatures in °F, server-local stamps). Scenarios:
//   mature  heating season, controlling, two years of history, trusted twin,
//           a rate and a carbon intensity, the meter agreeing
//   fresh   minutes after install, watching, nothing learned, no rate or CO2

const H = 3600e3;
const TZ = "America/New_York";
// 14:20 local on the review date, fixed so screenshots are repeatable.
const NOW = Date.parse("2026-11-30T19:20:00Z");

let seed = 7;
function rnd() {
  seed = (seed * 16807) % 2147483647;
  return (seed - 1) / 2147483646;
}
const r1 = (v) => Math.round(v * 10) / 10;
const r2 = (v) => Math.round(v * 100) / 100;
const iso = (ms) => new Date(ms).toISOString();
const parts = new Intl.DateTimeFormat("en-CA", {
  timeZone: TZ, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
});
function local(ms) {
  const p = {};
  for (const x of parts.formatToParts(ms)) p[x.type] = x.value;
  return { stamp: `${p.year}-${p.month}-${p.day}T${p.hour}:${p.minute}`, hour: Number(p.hour) + Number(p.minute) / 60 };
}
const stamp = (ms) => local(ms).stamp;
const date = (ms) => stamp(ms).slice(0, 10);
const hourOf = (ms) => local(ms).hour;

const setpointAt = (ms) => (hourOf(ms) >= 22 || hourOf(ms) < 6.5 ? 64 : 68);
const outdoorAt = (ms) => 38 + 7 * Math.sin(((hourOf(ms) - 9) / 24) * 2 * Math.PI) + (rnd() - 0.5) * 1.2;

function chart(scale) {
  const bins = (lo, hi, f, nf) => {
    const out = {};
    for (let t = lo; t <= hi; t++) {
      const n = Math.max(0, Math.round(nf(t) * scale));
      if (n >= 1) out[t] = { mean_delta: r2(f(t) + (rnd() - 0.5) * 0.4), count: n };
    }
    return out;
  };
  const trend = (slope, intercept) => (scale >= 0.5 ? { slope, intercept } : null);
  return {
    resist: { bins: bins(18, 95, (t) => 0.044 * t - 3.0, (t) => (t < 25 || t > 90 ? 12 : 380)), trendline: trend(0.044, -3.0) },
    heat_1: { bins: bins(15, 58, (t) => 0.022 * t + 0.9, (t) => (t < 30 ? 30 : 140)), trendline: trend(0.022, 0.9) },
    cool_1: { bins: bins(62, 96, (t) => -0.02 * t - 0.4, (t) => (t < 70 ? 10 : 220)), trendline: trend(-0.02, -0.4) },
    auxiliary_heat_1: { bins: bins(12, 24, () => 2.6, () => 6), trendline: null },
    balance_points: {},
  };
}

/**
 * A checkpoint on the mature install: new windows 18 days ago, a tighter house since.
 * "checkpoint-early" is the same job five days in, before there is a result.
 */
function withCheckpoint(dash, early) {
  const day = (n) => date(NOW - n * 24 * H);
  const n = early ? 5 : 18;
  dash.checkpoint = {
    id: day(n + 2), date: day(n + 2), era_start: day(n), kind: "envelope", label: "new windows", work_days: 2,
    note: "Triple pane, whole house.", days: n, in_work_window: false, combined_with_previous: false, history: [],
    facts: early
      ? []
      : [
          { key: "time_constant", before: 19.0, now: 26.0, unit: "h", changed: true, better: true },
          { key: "drift_cold", before: 1.62, now: 1.18, unit: "deg_per_h", changed: true, better: true },
          { key: "heat_rate", before: 1.9, now: 2.0, unit: "deg_per_h", changed: false, better: null },
          { key: "kwh_per_hdd", before: 1.12, now: 0.84, unit: "kwh_per_dd", changed: true, better: true },
        ],
    meter: early
      ? { heat: { days_before: 30, days_after: 5 } }
      : { heat: { days_before: 34, days_after: 16, before: 1.12, after: 0.84, pct: 0.25, settled: true } },
    relearning: { model_pct: early ? 0.12 : 0.61, twin_days_needed: early ? 23 : 10, facts_ready: !early, facts_days_needed: early ? 9 : 0 },
    can_undo: true,
  };
  dash.twin.era = {
    since: day(n), trusted: true, prior_gain: 1.04, prior_days: 30,
    heat: early
      ? { days: 5, outside_range: 0, before_kwh: 96.0, actual_kwh: 74.0, saved_kwh: 22.0, saved_cost: 3.15, saved_co2_g: 8360, pct: 0.229, band: 0.11, settled: false, days_needed: 9 }
      : { days: 17, outside_range: 1, before_kwh: 331.0, actual_kwh: 247.0, saved_kwh: 84.0, saved_cost: 12.03, saved_co2_g: 31920, pct: 0.254, band: 0.07, settled: true, days_needed: 0 },
  };
  return dash;
}

function build(scenario) {
  if (scenario.startsWith("checkpoint")) {
    const base = buildBase("mature");
    // A house that never cools past 4° overnight: the deeper runs are the same run, and the amounts are small.
    base.twin.setback.rows = [0, 0.14, 0.19, 0.19, 0.19].map((k, i) => ({ depth: 2 * i, saved_kwh: i ? k * 5 : 0, saved_cost: i ? r2(k * 0.72) : 0, aux_h: i ? 0.4 : 0.3, late_h: i ? 0.6 : 0.1 }));
    return withCheckpoint(base, scenario === "checkpoint-early");
  }
  return buildBase(scenario);
}

function buildBase(scenario) {
  seed = 7;
  const mature = scenario === "mature";
  const now = NOW;
  const hour0 = Math.floor(now / H) * H;

  // Hourly archive: 21 days mature, 2 days fresh (the history replay)
  const hours = [];
  const nHours = mature ? 24 * 21 : 30;
  let tin = 66.5;
  for (let i = nHours; i >= 1; i--) {
    const t = hour0 - i * H;
    const sp = setpointAt(t);
    const out = outdoorAt(t);
    const warmup = sp > setpointAt(t - H) || (sp === 68 && tin < sp - 1);
    const need = Math.max(0, Math.min(60, warmup ? 60 : (50 - out) * (sp === 64 ? 0.7 : 1.5) + (rnd() - 0.5) * 16));
    const aux = warmup && out < 36 ? Math.round(10 + rnd() * 20) : 0;
    tin += (sp - 0.3 - tin) * (warmup ? 0.35 : 0.5) + (rnd() - 0.5) * 0.2;
    hours.push([stamp(t).slice(0, 13), r1(tin), r1(out), Math.round(need), 0, aux, sp, mature ? 1 : 0]);
  }
  const openHour = [stamp(hour0).slice(0, 13), r1(tin), r1(outdoorAt(now)), 9, 0, 0, setpointAt(now), mature ? 1 : 0];

  // Daily roll-up
  const nDays = mature ? 640 : 1;
  const days = [];
  for (let i = nDays; i >= 1; i--) {
    const ms = now - i * 24 * H;
    const doy = (new Date(ms).getUTCMonth() * 30.4 + new Date(ms).getUTCDate()) / 365;
    const out = r1(55 - 24 * Math.cos((doy - 0.05) * 2 * Math.PI) + (rnd() - 0.5) * 10);
    const heat = r2(Math.max(0, 0.55 * (56 - out) + (rnd() - 0.5) * 2.2));
    const aux = out < 36 ? r2(rnd() * (40 - out) * 0.12) : 0;
    const cool = r2(Math.max(0, 0.5 * (out - 68) + (rnd() - 0.5) * 2));
    days.push({ d: date(ms), out, heat, cool, aux, ctl: mature && i < 60 ? 1 : 0, n: 24 });
  }

  // Forecast and plan, hourly for the next day
  const forecast = [];
  const entries = [];
  let fin = tin;
  for (let i = 0; i < 24; i++) {
    const t = hour0 + i * H;
    const sp = setpointAt(t);
    const out = r1(outdoorAt(t) - 2);
    const hvac = fin < sp - 0.2;
    fin += hvac ? 1.1 : -(fin - out) / 28 + 0.1;
    forecast.push({ time: iso(t), indoor: r1(fin), outdoor: out, hvac, comfort_min: sp === 64 ? 63 : 67, comfort_max: sp === 64 ? 70 : 72, spread: [r2(-0.4 - 0.07 * i), r2(0.3 + 0.05 * i)] });
    entries.push({ start: iso(t), end: iso(t + H), target_temp: sp, mode: "heat", reason: `${out.toFixed(0)}°F outdoor: ${hvac ? "recovering" : sp === 64 ? "coasting" : "maintaining"} (target ${sp.toFixed(1)}°F)` });
  }
  let rec = hour0;
  while (Math.abs(hourOf(rec) - 6) > 0.01) rec += H;

  // Thermostat setpoints over the last day, as the twin's rows give them
  const setpoints = [];
  for (let t = now - 25 * H, last = null; t <= now; t += 5 * 60e3) {
    const sp = setpointAt(t);
    if (sp !== last) setpoints.push([iso(t), "heat", sp, null]);
    last = sp;
  }

  const twinDaily = days.slice(-60).map((x) => ({ d: x.d, actual: r2(x.heat * 3.1 + x.aux * 9), replay: r2(x.heat * 3.1 * (0.93 + rnd() * 0.14) + x.aux * 9), out: x.out, controlled: x.ctl, warmup: false, valid: true, source: "live" }));
  const leads = [[1, 0.28, 0.42], [3, 0.5, 0.86], [6, 0.66, 1.25], [12, 0.8, 1.55], [24, 0.88, 1.8]];
  const recoveries = [];
  for (let i = mature ? 12 : 0; i >= 1; i--) {
    const dd = date(now - i * 24 * H);
    const minutes = rnd() < 0.3 ? 0 : Math.round(30 + rnd() * 120);
    const startMin = 6 * 60 + minutes;
    recoveries.push({ start: `${dd}T06:00`, from: 64, to: 68, in: r1(63.6 + rnd()), out: r1(28 + rnd() * 16), heat: minutes, aux: rnd() < 0.15 ? 20 : 0, ctl: true, planned_start: `${dd}T06:00`, deadline: `${dd}T07:30`, arrived: `${dd}T${String(Math.floor(startMin / 60)).padStart(2, "0")}:${String(startMin % 60).padStart(2, "0")}`, minutes });
  }

  const degree = mature
    ? {
        season: "heat", step_f: 1,
        up: { today_kwh: 1.42, today_cost: 0.2, today_co2_g: 540, month_kwh: 44.1, month_cost: 6.32, month_co2_g: 16800, month_share: 0.07, month_days: 30, month_source: "twin", source: "twin", bins: [20, 25, 30, 35, 40, 45, 50].map((bin) => ({ bin, kwh: r2(Math.max(0.15, (58 - bin) * 0.042)), cost: null, co2_g: null, n: 5 })) },
        down: { today_kwh: 1.31, today_cost: 0.19, today_co2_g: 498, month_kwh: 41.0, month_cost: 5.87, month_co2_g: 15600, month_share: 0.065, month_days: 30, month_source: "twin", source: "twin", bins: [] },
        k: 1.06, fit: { balance: 57, slope: 0.62, intercept: 0.3, r2: 0.86 },
      }
    : { season: "heat", step_f: 1, up: { today_kwh: null, today_cost: null, today_co2_g: null, source: null, bins: [] }, down: { today_kwh: null, today_cost: null, today_co2_g: null, source: null, bins: [] }, k: null, fit: null };
  Object.assign(degree, { today_kwh: degree.up.today_kwh, today_cost: degree.up.today_cost, source: degree.up.source, bins: degree.up.bins });

  const twin = mature
    ? {
        grade: "good", days: 30, days_needed: 7, gain: 1.04, daily_error: 0.12, indoor_mae: 0.4, comp_gain: 1.03, aux_gain: 1.08, imported: null,
        watts: { heat: 2900, cool: 2400, aux: 9600 },
        reference: { heat_f: 68, cool_f: 76, saved_kwh: 61.4, saved_cost: 8.74, saved_co2_g: 23300, pct: 0.09, band: 0.1, days: 30 },
        effect: { key: "schedule", kwh: 38.2, cost: 5.47, co2_g: 14500, days: 28, band: 0.1 },
        arms: [
          { key: "reference", label: "Holding 68 F", short: "Hold 68", kwh_day: 23.4, aux_h: 0.5, indoor_mean: 68, off_setpoint_h: 0.1, days: 30 },
          { key: "schedule", label: "Your usual schedule", short: "Schedule", kwh_day: 22.0, aux_h: 0.4, indoor_mean: 66.4, off_setpoint_h: 0.3, days: 28 },
          { key: "warmer", label: "1° warmer", short: "+1°", kwh_day: 22.1, aux_h: 0.35, indoor_mean: 67.1, off_setpoint_h: 0.4, days: 30 },
          { key: "setback", label: "1° cooler", short: "-1°", kwh_day: 19.4, aux_h: 0.25, indoor_mean: 65.2, off_setpoint_h: 0.4, days: 30 },
          { key: "replay", label: "Twin, your setpoints", short: "Twin", kwh_day: 20.7, aux_h: 0.3, indoor_mean: 66.1, off_setpoint_h: 0.4, days: 30 },
          { key: "actual", label: "Actual", short: "Actual", kwh_day: 20.6, aux_h: 0.31, indoor_mean: 66.0, off_setpoint_h: null, days: 30 },
        ],
        degree,
        setback: {
          season: "heat", step_f: 1, comfort_f: 68, hours: 7.5, starts: [1350], ends: [360], from_schedule: true, own_depth_f: 4, days: 20, hold_kwh: 23.4, hold_cost: 3.35,
          rows: [
            { depth: 0, saved_kwh: 0, saved_cost: 0, aux_h: 0.3, late_h: 0.1 },
            { depth: 2, saved_kwh: 1.1, saved_cost: 0.16, aux_h: 0.35, late_h: 0.3 },
            { depth: 4, saved_kwh: 1.9, saved_cost: 0.27, aux_h: 0.6, late_h: 0.8 },
            { depth: 6, saved_kwh: 1.6, saved_cost: 0.23, aux_h: 1.2, late_h: 1.6 },
            { depth: 8, saved_kwh: 0.7, saved_cost: 0.1, aux_h: 2.1, late_h: 2.4 },
          ],
        },
        aux: { days: days.slice(-30).map((x) => ({ d: x.d, recovery: rnd() < 0.4 ? r2(rnd() * 0.8) : 0, cold: x.out < 42 ? r2(rnd() * 0.6) : 0, other: rnd() < 0.15 ? 0.1 : 0 })), window: { classes: { recovery: 2.4, cold: 1.1, other: 0.2 }, kwh: { recovery: 22, cold: 10 }, cost: { recovery: 3.15, cold: 1.43, other: 0 }, share: 0.06 }, kwh_label: "fitted" },
        yoy: [{ month: "2026-10", total: -0.06, house: -0.02, setpoints: -0.04, n: 31, within_noise: false, band: 0.05 }, { month: "2026-11", total: null, house: null, setpoints: null, within_noise: true, band: 0.07, n: 29 }],
        daily: twinDaily,
        by_outdoor: [20, 30, 40, 50].map((bin) => ({ bin, error: r2((rnd() - 0.4) * 0.12), n: 7 })),
        by_hour: [], by_hour_mode: "heat",
        model: { days_needed: 0 }, rate: 0.1432, co2: 380,
        lifetime: { kwh: 212.5, cost: 30.4, co2_g: 80700, days: 58, since: date(now - 60 * 24 * H) },
      }
    : {
        grade: "warming_up", days: 0, days_needed: 7, gain: null, daily_error: null, indoor_mae: null, comp_gain: null, aux_gain: null, imported: null,
        watts: { heat: 3500, cool: 3500, aux: 10000 },
        reference: { heat_f: 68, cool_f: 76, saved_kwh: null, saved_cost: null, saved_co2_g: null, pct: null, band: 0.1, days: 0 },
        effect: null, arms: [], degree, aux: { days: [], window: {}, kwh_label: "assumed" }, yoy: [], daily: twinDaily.slice(-1),
        by_outdoor: [], by_hour: [], by_hour_mode: "heat", model: { days_needed: 14 }, rate: null, co2: null, lifetime: null,
      };

  const energyDays = mature ? days.slice(-120).map((x, i) => ({ d: x.d, kwh: r2(x.heat * 3.1 + x.aux * 9 + x.cool * 2.4), out: x.out, label: i > 60 ? "optimized" : i > 55 ? "mixed" : "baseline" })) : [];
  const status = mature ? "controlling" : "watching";
  const kwhToday = mature ? 9.4 : 0.6;
  return {
    verification: mature
      ? {
          leads: leads.map(([lead, mae, nc]) => ({ lead, n: 640, mae, bias: r2(-mae * 0.4), p90: r2(mae * 2.1), no_change_mae: nc })),
          spread: { coverage: 0.91, samples: 3200 },
          by_hour: Array.from({ length: 24 }, (_, hour) => ({ hour, n: 30, bias: r2(Math.sin(hour / 3.8) * 0.35 - 0.05), mae: 0.3 })),
          by_outdoor: [20, 25, 30, 35, 40, 45, 50, 55].map((bin) => ({ bin, n: 40, bias: r2((rnd() - 0.55) * 0.7), mae: 0.35 })),
          samples: 3200, span_days: 30, controlled_fraction: 0.9, window_days: 30,
        }
      : { leads: [], by_hour: [], by_outdoor: [], samples: 0, span_days: 0, controlled_fraction: 0, window_days: 30 },
    hours,
    days: mature ? days : [],
    today: { d: date(now), out: 39.1, heat: mature ? 3.4 : 0.5, cool: 0, aux: mature ? 0.4 : 0, ctl: mature ? 1 : 0, n: 14 },
    fit: mature ? { balance: 56, slope: 0.55, intercept: 0.1, r2: 0.9, sd: 1.1, n: 640 } : null,
    aux_day_hours: 0.25,
    recoveries,
    open_recovery: null,
    energy: {
      days: energyDays, source: mature ? "measured" : "profile_seed", kwh_per_hdd: mature ? 1.12 : 0, kwh_per_cdd: mature ? 0.84 : 0,
      baseline_days: mature ? 55 : 0, optimized_days: mature ? 59 : 0, days_until_fit: mature ? 0 : 14,
    },
    // The whole-home meter fit: learned on a mature install, not set up on a fresh one.
    power: mature
      ? {
          meter: "utility:grid_consumption", meter_lag_hours: 10.4, meter_error: null, hours_recorded: 1440,
          strip_hours_estimated: { [date(now - 2 * 24 * H)]: 0.6 },
          fit: {
            heat: [
              { lo: null, hi: 15, mean_temp: null, hours: 0, kw: 3.62, se: null, source: "borrowed" },
              { lo: 15, hi: 25, mean_temp: 21.3, hours: 96, kw: 3.62, se: 0.11, source: "fitted" },
              { lo: 25, hi: 35, mean_temp: 30.4, hours: 212, kw: 3.48, se: 0.08, source: "fitted" },
              { lo: 35, hi: 45, mean_temp: 39.6, hours: 180, kw: 3.36, se: 0.09, source: "merged" },
              { lo: 45, hi: 55, mean_temp: 48.1, hours: 14, kw: 3.36, se: 0.09, source: "merged" },
              { lo: 55, hi: null, mean_temp: null, hours: 0, kw: null, se: null, source: null },
            ],
            cool: [0, 1, 2, 3, 4].map(() => ({ lo: null, hi: null, mean_temp: null, hours: 0, kw: null, se: null, source: null })),
            strip_kw: 8.9, strip_se: 0.3, strip_hours: 41, side: { mini_split: { kw: 1.18, se: 0.1, hours: 120 } },
            hours: 1380, days: 58, r2: 0.81, shifts: {},
          },
        }
      : { meter: null, meter_lag_hours: null, meter_error: null, hours_recorded: 0, strip_hours_estimated: {}, fit: null },
    plan: {
      recovery: [{ mode: "heat", start: stamp(rec), deadline: stamp(rec + 1.5 * H), night_floor: 66, day_floor: 68, strip_minutes: 15, energy_kwh: 24.2, configured_night_floor: 64, configured_strip_minutes: 45, configured_energy_kwh: 26.0 }],
      controlling: mature, monitor_only: !mature, forecast_basis: mature ? "plan" : "thermostat",
      // Heating already on the mature install, so nothing starts next there.
      next_start: mature ? null : { mode: "heat", earliest: iso(NOW + 1.2 * H), likely: iso(NOW + 2 * H), latest: iso(NOW + 4 * H), usual_from: iso(NOW + 1.6 * H), usual_to: iso(NOW + 2.5 * H) },
      next_start_record: mature ? { count: 100, within: 81, typical_off_min: 25, usual_count: 100, usual_within: 52 } : null,
    },
    twin,
    meter_check: mature
      ? { twin_kwh: 38.2, twin_days: 28, twin_arm: "schedule", measured_kwh: 41.0, measured_pct: 7.9, measured_days: 24, measured_uncertainty_kwh: 12.4, agrees: true, ab_trial: { active: false, completed: false, optimizer_on_days: 0, optimizer_off_days: 0, verdict: "not enough data yet", difference_pct: null } }
      : { twin_kwh: null, twin_days: null, twin_arm: null, measured_kwh: null, measured_pct: null, measured_days: 0, measured_uncertainty_kwh: null, agrees: null, ab_trial: { active: false, completed: false, optimizer_on_days: 0, optimizer_off_days: 0, verdict: "not enough data yet" } },
    now: {
      status, indoor: r2(tin), house: r2(tin - 0.4), thermostat: Math.round(tin), offset: 0.4, outdoor: r1(outdoorAt(now)), outdoor_source: "entity",
      humidity: 41, feels_like: r1(tin - 0.6), hvac_mode: "heat", hvac_action: mature ? "heating" : "idle", setpoint: 68, setpoint_low: null, setpoint_high: null,
      target_setpoint: 68, next_action: "Target 64°F at 10:00 PM", phase: mature ? "maintaining" : "learning", aux_active: false,
      monitor_only: !mature, paused: false, override: false, energy_today_kwh: kwhToday, energy_source: mature ? "measured" : "estimated",
      aux_kwh_today: mature ? 1.2 : 0, cost_today: mature ? r2(kwhToday * 0.1432) : null, rate: mature ? 0.1432 : null, co2_intensity: mature ? 380 : null,
    },
    schedule: { entries, forecast, weather: forecast.map((p) => ({ time: p.time, outdoor: p.outdoor, humidity: 60, cloud_cover: 0.4 })), basis: mature ? "plan" : "thermostat", label: "flat", savings_pct: 6, rates: mature ? forecast.map((p) => [p.time, hourOf(Date.parse(p.time)) >= 15 && hourOf(Date.parse(p.time)) < 18 ? 0.34 : 0.115]) : [] },
    model: {
      confidence: mature ? 82 : 3, observations: mature ? 71976 : 120,
      modes: mature
        ? { resist: { confidence: 96, observations: 56210 }, heat_1: { confidence: 74, observations: 4777 }, cool_1: { confidence: 61, observations: 14988 }, auxiliary_heat_1: { confidence: 22, observations: 60 } }
        : { resist: { confidence: 4, observations: 120 } },
      chart: chart(mature ? 1 : 0.02),
      time_constant_h: mature ? 26.4 : null, heating_rate: mature ? 1.43 : null, cooling_rate: mature ? -2.1 : null,
      aux_threshold: mature ? 27.5 : null, aux_threshold_learned: mature, aux_threshold_source: "learned", mae: mature ? 0.31 : null, bias: mature ? -0.08 : null,
      prediction_error: 0.1, tactical: { state: "on_track", correction: 0 },
    },
    learning: {
      history_replayed: true, model_pct: mature ? 82 : 3, schedule_days: mature ? 60 : 1, schedule_days_needed: 2,
      archive_days: mature ? 640 : 1, archive_days_needed: 10, usual_schedule: mature ? ["heat"] : [],
    },
    inputs: {
      sources: {
        healthy: 5, total: 6, status: "degraded",
        sources: {
          weather_primary: { entity_id: "weather.home", status: "active" },
          thermostat: { entity_id: "climate.thermostat", status: "ok", unavailable_count: 0 },
          outdoor_temp: { source: "entity:sensor.outdoor_temperature", stale: false, status: "ok" },
          outdoor_humidity: { source: "forecast", stale: false, status: "ok" },
          power: mature ? { status: "ok", value: 2450 } : { status: "unavailable", value: null },
        },
      },
      indoor: { value: r1(tin), source: "average", stale: false, entity_count: 3, entities: ["sensor.living_room_temperature", "sensor.bedroom_temperature", "sensor.office_temperature"], thermostat_entities: ["sensor.thermostat_temperature"] },
      outdoor: { value: r1(outdoorAt(now)), source: "entity", stale: false, entity_count: 1, entities: ["sensor.outdoor_temperature"] },
      power_entity: mature ? "sensor.heat_pump_power" : null,
      rate: mature ? 0.1432 : null,
      weather: mature
        ? {
            using: "weather.home", days: 14, days_needed: 5, samples: 1290,
            sources: [
              { entity_id: "weather.home", name: "Home", mae: 2.14, bias: 0.6, leads: [{ lead: 3, mae: 1.7 }, { lead: 6, mae: 2.0 }, { lead: 12, mae: 2.3 }, { lead: 24, mae: 2.6 }] },
              { entity_id: "weather.other", name: "Other service", mae: 3.4, bias: 2.2, leads: [{ lead: 3, mae: 2.6 }, { lead: 6, mae: 3.2 }, { lead: 12, mae: 3.7 }, { lead: 24, mae: 4.1 }] },
            ],
          }
        : null,
    },
    recent: { hour: openHour, setpoints },
    // What to change, what is coming and which rate plan (coordinator_advice.py).
    advice: mature
      ? {
          unit: "cost", miss: 0.02, season: "heat",
          items: [
            { key: "degree", saved_kwh: 60.0, saved_cost: 8.59, share: 0.08, real: true, days: 30, season: "heat" },
            { key: "later", saved_kwh: 27.0, saved_cost: 3.87, share: 0.04, real: true, days: 20, aux_h: -0.1, short_h: 0.8, minutes: 60 },
          ],
          small: [{ key: "no_early", saved_kwh: 3.0, saved_cost: 0.43, share: 0.004, real: false, days: 20, aux_h: 0.0, short_h: 0.3 }],
          costs: [{ key: "strips_lower", saved_kwh: -12.0, saved_cost: -1.72, share: -0.014, real: false, days: 20, aux_h: -0.3, short_h: 0.5, from_f: 35, to_f: 30 }],
        }
      : null,
    rate_compare: mature
      ? {
          scope: "home", days: 200, from: date(now - 200 * 24 * H), to: date(now - 24 * H), kwh: 8099, full_year: false,
          current: { name: "current", energy_cost: 1159.78, fixed_cost: 0, total: 1159.78, per_month: 176.5, avg_rate: 0.1432, hvac_cost: 463.9, windows: [{ name: "base", rate: 0.1432, kwh: 8099, share: 1, hvac_kwh: 3240 }] },
          other: {
            name: "Time-of-use", energy_cost: 1024.74, fixed_cost: 78.85, total: 1103.59, per_month: 167.95, avg_rate: 0.1265, hvac_cost: 409.89,
            windows: [
              { name: "base", rate: 0.115, kwh: 6020, share: 0.743, hvac_kwh: 2408 },
              { name: "off-peak", rate: 0.08, kwh: 1440, share: 0.178, hvac_kwh: 576 },
              { name: "peak", rate: 0.34, kwh: 639, share: 0.079, hvac_kwh: 256 },
            ],
          },
          difference: -56.19, difference_per_month: -8.55, difference_per_year: null, difference_pct: -0.048,
        }
      : null,
    outlook: {
      strip: mature ? { start: iso(now + 10 * H), end: iso(now + 10 * H + 50 * 60e3), minutes: 50, lowest_outdoor: 24.0, kwh: 8.2, cost: 1.17, basis: "plan" } : null,
      windows: { on: false, reason: "not_cooling", gap_f: 28.0, hours: 0, until: null },
      cooler_outside: null,
    },
    unit: "F",
    generated: stamp(now),
  };
}

/** A fake hass: the registry holds the Control switch and one sensor. */
function hass(scenario, { celsius = false, dark = false, control = true } = {}) {
  const mature = scenario !== "fresh";
  const states = {
    "switch.heat_pump_optimizer_control": { entity_id: "switch.heat_pump_optimizer_control", state: mature ? "on" : "off", attributes: {} },
    "sensor.heat_pump_optimizer_status": { entity_id: "sensor.heat_pump_optimizer_status", state: mature ? "controlling" : "watching", attributes: {} },
    "climate.thermostat": { entity_id: "climate.thermostat", state: "heat", attributes: {} },
  };
  const entities = {
    "sensor.heat_pump_optimizer_status": { entity_id: "sensor.heat_pump_optimizer_status", platform: "heatpump_optimizer", translation_key: "status" },
  };
  if (control) entities["switch.heat_pump_optimizer_control"] = { entity_id: "switch.heat_pump_optimizer_control", platform: "heatpump_optimizer", translation_key: "control" };
  return {
    states,
    entities,
    config: { unit_system: { temperature: celsius ? "°C" : "°F" }, currency: celsius ? "EUR" : "USD", time_zone: TZ },
    locale: celsius
      ? { language: "en-GB", number_format: "decimal_comma", time_format: "24", time_zone: "local" }
      : { language: "en-US", number_format: "language", time_format: "language", time_zone: "local" },
    language: celsius ? "en-GB" : "en-US",
    themes: { darkMode: dark },
    dockedSidebar: "docked",
  };
}

module.exports = { build, hass, NOW, TZ };
