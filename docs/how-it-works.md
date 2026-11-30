# How it works

[Back to the README](../README.md)

## Background

A heat pump's efficiency depends on the outdoor temperature. In mild conditions it may deliver 3 to 4 units of heating or cooling per unit of electricity; at a summer peak or on a cold winter morning that ratio falls, and below the heating balance point resistance strip heat takes over at roughly 1:1.

Most thermostats don't account for this. They react to the current temperature and run whenever the house drifts outside the setpoint, regardless of what the next twelve hours look like. This integration reads the forecast, works out which hours are cheapest to run in, and prefers those hours when scheduling, always inside the comfort range you define.

**How large is the effect, honestly?** Smaller than it first looks, and worth stating plainly rather than discovering later. The only thing a thermostat can observe is the *net* indoor temperature change while the HVAC runs, and that number mixes the machine's output with the envelope load pushing back at the same moment. In one measured 365-day profile, cooling moved the house about 3.2°F/hr at 75°F outdoor and about 2.2°F/hr at 96°F, which reads as a 1.5x efficiency spread. But passive drift at those same outdoor temperatures was +0.9°F/hr and +1.8°F/hr, so the compressor's own contribution was roughly 4.1°F/hr and 4.0°F/hr: nearly flat. Most of the apparent spread is the building, not the heat pump.

Pre-conditioning is also not free. Holding the house further from outdoor conditions raises the loss rate for as long as you hold it, and stored coolth or heat bleeds away on the order of the building's thermal time constant, which is a handful of hours for a typical home rather than a full day. Shifting runtime pays clearly when it displaces something genuinely expensive (resistance strip heat below the balance point, or an expensive time-of-use window) or when it buys comfort on a day the system would otherwise saturate. On a flat electricity rate, expect single-digit percent energy savings, with most of the value coming from not wasting energy on pointless setpoint swings.

## Overview

The integration learns how your HVAC system actually performs by recording observed temperature change rates across outdoor temperatures and solar conditions. This empirical performance profiler -- the primary thermal model -- builds lookup tables from your thermostat data, binned by outdoor temperature and solar condition (sunny, cloudy, night). On first setup, a history bootstrap replays up to 10 days of recorder data through the profiler, so it can reach initial confidence within hours rather than weeks.

From the profiler's measured passive-drift trendline the integration also derives a coarse thermal characterisation of the house: a drift slope, the time constant that follows from it, and an envelope conductance. These are single-node approximations and are labelled as such. Earlier versions ran a 9-state Extended Kalman Filter alongside the profiler; it was removed because nine parameters cannot be identified from one observed temperature, so its estimates random-walked instead of converging.

Three control layers run on top:

1. **Strategic planner** -- Re-optimizes the setpoint schedule every 1-4 hours from the weather forecast. Electricity rate and grid carbon intensity enter the hour ranking when you have configured those sources; on a flat tariff they change nothing, by construction.
2. **Tactical controller** -- Checks reality against the model every 5 minutes and nudges the setpoint if the house is drifting.
3. **Watchdog** -- Detects manual thermostat changes, mode switches, and sensor failures.

### The forecast when the integration is not in control

The indoor forecast is a simulation of the house under a setpoint schedule. With control on, that schedule is the plan. In monitor-only mode, while paused, during a manual override and before control has started, the thermostat runs its own program, so the forecast simulates that instead.

The program is read from what the thermostat did. The integration keeps each day's setpoints and reduces the recent days it was not controlling (up to 28, none older than 60 days) to a typical weekday and a typical weekend day in 15-minute slots: the most common mode, and the median setpoint. Two days are enough to start; weekdays and weekends get separate schedules once there are two of each. The setpoint in force now is held until the typical day next moves by half a degree or more, the way a thermostat holds a manual change until its next scheduled period. The thermostat's current mode is kept for the whole forecast.

Every forecast starts from the model's indoor temperature now. Right after a restart or a saved settings change, before the first five-minute update has run, that is the current sensor average plus the stored thermostat offset (the thermostat's own sensor on a new install).

Before there are two days to read a schedule from, the thermostat's current setpoint is held for the whole forecast. The `forecast_basis` attribute of the Optimization Schedule sensor says which one is in use: `thermostat`, `plan`, or in rare cases `passive` (drift only: control is on but the model is still in its learning tier).

### Performance Profiler

The profiler accumulates observed HVAC performance into solar-aware 2D lookup tables -- keyed by `(outdoor_temp, solar_condition)` -- across four modes: compressor cooling, compressor heating, auxiliary heat, and passive drift (no HVAC). Solar condition is classified from the attic temperature sensor: sunny when the attic exceeds outdoor by more than 10F, cloudy at 7-10F above outdoor, and night otherwise.

The rates it records are **net**: they include whatever the envelope was doing during the same interval. Subtracting the passive drift rate at the same outdoor temperature and solar condition recovers the machine's own contribution, which is far flatter across the outdoor range than the net rates imply. See [Background](#background) for a worked example. Treat a large net spread as mostly a statement about the building.

**Confidence** is the geometric mean of three factors per mode: coverage (fraction of the expected outdoor temp range with data), depth (total observation hours vs a 48-hour minimum), and quality (fraction of temperature bins with 6+ samples). Overall confidence is the minimum across modes with at least 30 observations. The profiler rejects outliers (temperature changes greater than 2F per 5-minute interval or rates exceeding 15F/hr) and skips observations while auxiliary appliances are active.

The number shown on the dashboard is lightly smoothed by a high-water mark, so it does not twitch every time a brand-new outdoor temperature bin opens with a single sample. That smoothing is bounded: the displayed value can never sit more than 10 percentage points above the raw measurement, so it follows real drops down. Activation tiers and every other behavioral decision read the raw value directly, never the smoothed one.

## Graduated Activation

Rather than waiting for a single global confidence score to reach a fixed threshold, the optimizer uses **graduated activation** to provide value sooner while being honest about what it knows:

| Tier | Requirements | Behavior |
|------|-------------|----------|
| **Learning** | Profiler accumulating initial observations. History bootstrap may complete this within hours. | Passive observation only. No thermostat changes. |
| **Conservative** | Profiler passive drift confidence >= 70% + at least 30 HVAC observations in active mode | Optimization active, but restrained: the optimizer works inside the inner 80% of your configured comfort range instead of the whole band. No aggressive pre-conditioning. Shorter lookahead window. |
| **Standard** | Profiler per-mode confidence >= 50% for the current HVAC mode | Full optimization with normal comfort bands. |
| **Confident** | Profiler overall confidence >= 70% | Aggressive pre-conditioning, rate arbitrage, full forecast lookahead. |

**Why does the conservative tier use a *narrower* band?** A wide comfort range is exactly what gives the optimizer room to pre-condition: the further a setpoint may sit from the middle of your range, the more aggressively it can push the house around. Restricting the optimizer to the inner 80% of your range is therefore the direct lever on how much it is allowed to do while the model is still thin. Your configured comfort range is never exceeded in any tier; the conservative tier simply declines to use all of it.

**Why graduated activation?** The profiler builds confidence by accumulating observations across outdoor temperature bins and solar conditions. It reaches useful confidence for current conditions quickly -- often within hours via history bootstrap -- because it only needs to cover the temperature ranges you're actually experiencing. Modes for conditions the home hasn't seen (e.g., cooling capacity in spring, aux heat in summer) are excluded from the confidence calculation until they accumulate enough data.

**Condition matching:** The optimizer only operates within temperature ranges it has observed. If outdoor conditions fall outside the profiler's data range for the current HVAC mode, the system automatically falls back to conservative behavior. The temperature profile chart in the dashboard shows exactly which conditions the model covers.

**Per-mode confidence:** The profiler tracks four modes independently: cooling, heating, auxiliary heat, and passive drift. Confidence per mode is the geometric mean of coverage (fraction of expected outdoor temp range with data), depth (total hours vs a 48-hour minimum), and quality (bins with 6+ samples). This means the profiler can be confident about cooling performance without needing any heating data, and vice versa.

## How savings tracking works

The integration maintains a counterfactual digital twin -- a parallel simulation of what your thermostat would have done without optimization, using the profiler's measured performance data against the same actual weather.

The digital twin uses a dual-setpoint thermostat model (separate heat and cool setpoints, matching how real thermostats operate) with baseline setpoints derived from your comfort configuration and occupancy mode. Solar-condition-aware passive drift calculations ensure the counterfactual accurately captures sunny vs cloudy day differences.

Each hour, it compares the optimizer's actual behavior against this baseline:

- **Runtime savings** -- Fewer total runtime minutes while maintaining comfort
- **COP savings** -- Runtime shifted to outdoor temperatures where the heat pump is more efficient
- **Rate arbitrage** -- Runtime shifted to cheaper electricity hours (requires rate sensor or TOU schedule)
- **Carbon shifting** -- Runtime shifted to hours when the grid is cleaner (requires CO2 intensity sensor)

Savings accuracy improves over time:

| Tier | When | Panel layout | Meaning |
|------|------|-------------|---------|
| **Learning** | First hours-days | Retrospective chart, progress cards, milestone checklist, today's snapshot (no savings) | Profiler accumulating initial data; savings suppressed |
| **Estimated** | ~Day 1-3+ | Savings panel with +/-uncertainty label in amber, rough indoor forecast | Profiler reaching confidence; counterfactual active |
| **Simulated** | ~Days 3-7+ | Full savings panel + forecast, counterfactual digital twin fully operational | Profiler confident, accurate counterfactual |
| **Calibrated** | Week 2+ | Full panel including thermal profile card with position bars and narrative | Profiler high-confidence with a measured baseline |

## Architecture

### Three-Tier Control

1. **Strategic planner (Layer 1)** — Runs every 1–4 hours. Fetches weather forecast, generates optimized setpoint schedule, decides when to re-optimize.

2. **Tactical controller (Layer 2)** — Runs every 5 minutes. Compares predicted indoor temperature against reality. Applies damped corrections when they diverge. Detects "disturbed" states (window open, large party) when error exceeds 2°F.

3. **Watchdog controller (Layer 3)** — Event-driven. Detects manual overrides, mode changes, and thermostat unavailability. Triggers a grace period on override before resuming.

### Thermal Model

**Primary: Performance Profiler** -- Empirical lookup tables of observed temperature change rates, binned by `(outdoor_temp, solar_condition)` across four HVAC modes. The profiler drives all scheduling decisions. See [Performance Profiler](#performance-profiler) in the Math section for details.

**Diagnostic: coarse thermal characterisation** -- A drift slope `k` read straight off the profiler's passive-drift trendline, the time constant `tau = 1/k` that follows from it, and an envelope conductance `UA = C * k` where `C` is seeded from floor area. Single-node approximations, reported as such. See [Thermal Characterisation](math.md#thermal-characterisation) in the Math section.

### Schedule Optimization

**Flat by default.** The schedule sits at the comfort-band edge appropriate to the mode, which is what a plain thermostat does and is the right answer on most days. Pre-conditioning is a gated event, not a continuous mapping from an efficiency ranking onto the comfort band.

The gates are deliberately narrow:

- **Cooling** opens only when the unit is predicted to *saturate* -- when the flat plan's simulated coast leaves the comfort ceiling with the compressor already at 100%. It does not open because the compressor is more efficient earlier. On this house, closed-loop replay against ten days of real data showed deeper and longer pre-cooling losing energy every time, with comfort never at risk: stored coolth leaks away before the afternoon peak.
- **Heating** opens when hours below the heat balance point are coming, where compressor pre-heat displaces resistance strip runtime. This is where pre-conditioning has a real payoff.

When a gate opens, the window is chosen by simulating a small candidate set (start 2-6 hours before the event, depth 1-3°F into the band) and picking the best simulated outcome by comfort excursion first and energy second. The flat plan is always in the candidate set, so it wins whenever pre-conditioning would not pay.

Savings are quoted against the flat plan rather than a midpoint setpoint, so a normal day honestly reports 0.0%, and a saturation day where the planner spends energy to protect comfort can report slightly negative. Electricity rate and grid carbon enter the hour ranking when configured; on a flat tariff they change nothing.

### Data Flow

```
Climate Entity (thermostat)
    |
ThermostatAdapter (read state, detect overrides, write setpoints)
    |
Coordinator (5-min update cycle)
    |-- SensorHub (weather, occupancy, power, solar)
    |-- ApplianceManager (auxiliary appliance state tracking)
    |-- AuxHeatLearner (learns HP baseline watts; derives Q_aux_resistive from circuit power)
    |-- PerformanceProfiler (primary model: empirical HVAC performance bins)
    |-- StrategicPlanner --> ScheduleOptimizer (profiler-driven heuristic)
    |-- TacticalController (drift correction)
    |-- WatchdogController (override detection)
    |-- CounterfactualSimulator (profiler-based digital twin)
    |-- SavingsTracker (energy/cost/CO2 accounting; uses learned HP baseline for aux kWh)
    |
Sensor Entities (50+)
```
