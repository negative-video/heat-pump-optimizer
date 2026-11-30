# How it works

[Back to the README](../README.md)

## Background

A heat pump's efficiency depends on the outdoor temperature. In mild conditions it may deliver 3 to 4 units of heating or cooling per unit of electricity; at a summer peak or on a cold winter morning that ratio falls, and below the heating balance point resistance strip heat takes over at roughly 1:1.

Most thermostats don't account for this. They react to the current temperature and run whenever the house drifts outside the setpoint, regardless of what the next twelve hours look like. This integration reads the forecast, works out which hours take the least energy per degree, and prefers those hours when it has a reason to shift runtime, always inside the comfort range you define.

**How large is the effect, honestly?** Smaller than it first looks, and worth stating plainly rather than discovering later. The only thing a thermostat can observe is the *net* indoor temperature change while the HVAC runs, and that number mixes the machine's output with the envelope load pushing back at the same moment. In one measured 365-day profile, cooling moved the house about 3.2°F/hr at 75°F outdoor and about 2.2°F/hr at 96°F, which reads as a 1.5x efficiency spread. But passive drift at those same outdoor temperatures was +0.9°F/hr and +1.8°F/hr, so the compressor's own contribution was roughly 4.1°F/hr and 4.0°F/hr: nearly flat. Most of the apparent spread is the building, not the heat pump.

Pre-conditioning is also not free. Holding the house further from outdoor conditions raises the loss rate for as long as you hold it, and stored coolth or heat bleeds away on the order of the building's thermal time constant, which is a handful of hours for a typical home rather than a full day. Shifting runtime pays clearly when it displaces something genuinely expensive, such as resistance strip heat below the balance point, or when it buys comfort on a day the system would otherwise saturate. An expensive time-of-use window is the other classic case, but this planner does not plan around prices: electricity rates and carbon intensity are used to price what the twin reports. On a flat electricity rate, expect single-digit percent energy savings, with most of the value coming from not wasting energy on pointless setpoint swings.

## Overview

The integration learns how your HVAC system actually performs by recording observed temperature change rates across outdoor temperatures and solar conditions. This empirical performance profiler, the model the planner runs on, builds lookup tables from the house temperature, binned by outdoor temperature and solar condition (sunny, cloudy, night). On first setup, a history replay runs up to 10 days of recorder data through the profiler, so it can reach initial confidence within hours rather than weeks.

From the profiler's measured passive-drift trendline the integration also derives a coarse thermal characterisation of the house: a drift slope, the time constant that follows from it, and an envelope conductance. These are single-node approximations and are labelled as such.

Three control layers run on top:

1. **Strategic planner**: re-plans the setpoint schedule every few hours (4 by default) from the weather forecast.
2. **Tactical controller**: checks reality against the plan every 5 minutes and nudges the setpoint if the house is drifting.
3. **Watchdog**: detects manual thermostat changes, mode switches, and sensor failures.

Alongside them, the **twin** replays each finished day to report what the optimizer and your setpoints save, and the **meter check** tests that figure against your metered energy. See [How the twin reports savings](#how-the-twin-reports-savings) and [The meter check](#the-meter-check).

## The indoor temperature: H + b

A thermostat reports one spot in the house, and often not even that: an Ecobee blends in whichever remote sensor it thinks is occupied, and a thermostat by a west window reads the afternoon sun as if the whole house felt it. With room sensors configured, two quantities are kept apart:

- **H, the house temperature**: the equal-weight average of your room sensors, screened for a stray sensor and steady as sensors come and go. It is never weighted by occupancy. Every model learns from H.
- **b, the thermostat offset**: what the thermostat reads minus H, kept as a profile by hour of day, because it follows the comfort-setting schedule.

Every simulated thermostat runs while H + b is on the wrong side of its setpoint, because that is what the real one compares. That covers the plan, the forecast of your thermostat's own schedule, and every run of the twin. Comfort ranges, setpoints, the **Indoor temperature** entity and the Today tab are on that scale, so they stay thermostat numbers.

Before this split, learning used an average with the thermostat in it plus a one-day running offset, so a nightly change in what an Ecobee blends became a slow ramp the model learned as drift. In a simulation, a 2–5°F nightly blend shift showed up as 0.04–0.10°F/h of false drift, against a real drift of about 0.15°F/h. H does not move at all in that case.

With no room sensors, H is the thermostat's own reading and b is 0. The details, including how dropouts, strays and fan-only running are handled, are in the [configuration guide](configuration.md#indoor-temperature-h--b) and the [math](math.md#indoor-signal-h--b).

### The forecast when the integration is not in control

The indoor forecast is a simulation of the house under a setpoint schedule. With control on, that schedule is the plan. With control off, while paused, during a manual override and before control has started, the thermostat runs its own program, so the forecast simulates that instead.

The program is read from what the thermostat did. The integration keeps each day's setpoints and reduces the recent days it was not controlling (up to 28, none older than 60 days) to a typical weekday and a typical weekend day in 15-minute slots: the most common mode, and the median setpoint. Two days are enough to start; weekdays and weekends get separate schedules once there are two of each. The setpoint in force now is held until the typical day next moves by half a degree or more, the way a thermostat holds a manual change until its next scheduled period. The thermostat's current mode is kept for the whole forecast.

Every forecast starts from H + b now. Right after a restart or a saved settings change, before the first five-minute update has run, H is built from the current room readings and b comes from the stored hourly profile; with no room sensors it is the thermostat's own reading.

Before there are two days to read a schedule from, the thermostat's current setpoint is held for the whole forecast. The `forecast_basis` attribute of the **Status** and **Next change** entities says which one is in use: `thermostat`, `plan`, or in rare cases `passive` (drift only: control is on but the model is still learning).

### Performance Profiler

The profiler accumulates observed HVAC performance into solar-aware 2D lookup tables, keyed by `(outdoor_temp, solar_condition)`, across four modes: compressor cooling, compressor heating, auxiliary heat, and passive drift (no HVAC). Solar condition is night when the sun is below the horizon; in daylight it is classified from the attic temperature sensor: sunny when the attic exceeds outdoor by more than 10°F, cloudy otherwise. Without an attic sensor, daytime observations go into the overall tables only.

The rates it records are **net**: they include whatever the envelope was doing during the same interval. Subtracting the passive drift rate at the same outdoor temperature and solar condition recovers the machine's own contribution, which is far flatter across the outdoor range than the net rates imply. See [Background](#background) for a worked example. Treat a large net spread as mostly a statement about the building.

**Confidence** is the geometric mean of three factors per mode: coverage (fraction of the expected outdoor temp range with data), depth (total observation hours vs a 48-hour minimum), and quality (fraction of temperature bins with 6+ samples). Overall confidence is the minimum across modes with at least 30 observations. The profiler rejects outliers (temperature changes greater than 2°F per 5-minute interval or rates exceeding 15°F/hr).

The number shown in **Learning progress** is lightly smoothed by a high-water mark, so it does not twitch every time a brand-new outdoor temperature bin opens with a single sample. That smoothing is bounded: the displayed value can never sit more than 10 percentage points above the raw measurement, so it follows real drops down. Activation tiers and every other behavioral decision read the raw value directly, never the smoothed one.

## Graduated Activation

Rather than waiting for a single global confidence score to reach a fixed threshold, the optimizer uses **graduated activation** to provide value sooner while being honest about what it knows. These tiers apply once the **Control** switch is on; the current one is the `activation_tier` attribute of **Learning progress**.

| Tier | Requirements | Behavior |
|------|-------------|----------|
| **Learning** | Profiler accumulating initial observations. The history replay may get past this within hours. | No thermostat changes. Status reads **Learning**. |
| **Conservative** | Passive drift confidence ≥ 70% and at least 30 observations in the current heating or cooling mode | Control on, but restrained: the optimizer works inside the inner 80% of your comfort range instead of the whole band, and does not plan pre-arrival conditioning. |
| **Standard** | Overall confidence ≥ 50%, or confidence ≥ 50% for the current mode | Full use of your comfort range. |
| **Confident** | Overall confidence ≥ 70% | The same behavior as Standard today. |

**Why does the conservative tier use a *narrower* band?** A wide comfort range is exactly what gives the optimizer room to pre-condition: the further a setpoint may sit from the middle of your range, the more aggressively it can push the house around. Restricting the optimizer to the inner 80% of your range is therefore the direct lever on how much it is allowed to do while the model is still thin. Your configured comfort range is never exceeded in any tier; the conservative tier simply declines to use all of it.

**Why graduated activation?** The profiler builds confidence by accumulating observations across outdoor temperature bins and solar conditions. It reaches useful confidence for current conditions quickly, often within hours via the history replay, because it only needs to cover the temperature ranges you are actually experiencing. Modes for conditions the home hasn't seen (cooling in spring, aux heat in summer) are excluded from the confidence calculation until they accumulate enough data.

**Per-mode confidence:** The profiler tracks four modes independently: cooling, heating, auxiliary heat, and passive drift. This means it can be confident about cooling without any heating data, and the reverse.

## How the twin reports savings

The twin answers three questions, each in kWh, money and CO₂:

1. **What did the optimizer save?** On days it ran, what your usual schedule would have used, minus what was used. On days it only watched, what following its plan would have saved.
2. **What do your setpoints save against holding a fixed temperature?** The reference is 72°F by default, set under **HVAC system**.
3. **What does one degree cost, both ways?** "One more degree of comfort costs X a day; one degree back saves Y."

### One simulated house, compared only with itself

The twin is a simple model of your house fitted from its own hourly history: how fast it drifts toward outdoors, how much the compressor and the strips add at each outdoor temperature, and how sun on the roof and walls keeps arriving for hours after it falls (see the [math](math.md#the-twin)). It learns from H, like every other model, and its simulated thermostat compares H + b with the setpoints.

At the end of each day it replays that day several times with the same weather:

| Run | Setpoints |
|-----|-----------|
| **Replay** | Your real setpoints. The yardstick for every other run, and the twin's accuracy test. |
| **Usual schedule** | Your household's typical weekday or weekend schedule. Days the optimizer controlled (90% of the day or more). |
| **Plan** | The optimizer's plan as recorded. Days it did not control (10% of the day or less). |
| **Reference** | The reference temperature held all day, in each hour's real mode. On auto (heat_cool) days the heat and cool setpoints keep at least 2°F apart. |
| **1° warmer, 1° cooler** | Your real setpoints a degree either way. On auto days the setpoints keep a 2°F gap instead of crossing, as a real thermostat insists. |

A simulated house is only ever compared with another run of the same simulated house, so a model error appears on both sides of each subtraction. Energy comes from runtime times fixed watt figures that are the same in every run: measured from your power sensor once there are 10 hours of compressor running with a reading, rated otherwise. The degree is your own: 1°C on a Celsius install.

### Priced hour by hour

Each day keeps its hourly electricity price, its hourly grid carbon intensity and, with a power sensor, its metered energy by hour. Each run's energy is priced at the hours it falls in, so a run that moves heating into a pricier or dirtier hour shows it. A day recorded without a price or an intensity is priced at the current rate and the current intensity (or the fixed one).

### Grading itself

Every day the replay run's energy is compared with your real runtime energy. Over the last 30 usable days the twin reports a gain (replay energy over real, shown as **Twin bias**), the same ratio for compressor hours and strip hours, a daily error, and a grade:

| Grade | Means |
|-------|-------|
| **Warming up** | Fewer than 7 usable days |
| **Idle** | Under 10 kWh of real runtime energy in the window |
| **Good** | Gains within 10% and daily error within 20% |
| **Fair** | Gains within 25% and daily error within 35% |
| **Poor** | Neither |

Savings figures are shown only for **good** or **fair**. They are divided by the gain, so a twin that runs 10% heavy does not report 10% more savings, and each carries an uncertainty band of at least 10%.

### How long it takes

The twin's fit needs about four weeks of your days before it can simulate one: days are split into two halves (alternate days), and each day is simulated by the half that never saw it. The recorder backfill gives it your last ten days at the start. An imported [Beestat export](services.md#heatpump_optimizerimport_thermostat_history) with room sensor data adds earlier seasons to the fit; the twin's figures and grade still use only days it recorded itself.

The usual schedule is built from recent days the optimizer did not control (at least five weekdays and two weekend days, none older than 60 days) and kept per season, so after months of control the twin still has something to compare against. `baseline_complete` fires the first time it is known.

### The figures

- **Optimizer savings (30 days)**: question 1, over the twin's last 30 usable days.
- **Savings vs reference (30 days)**: question 2.
- **One degree, energy today** and **Cost of one degree today**: question 3, looked up by today's full-day mean outdoor temperature (the hours so far and the forecast) in 5°F bins of past days. Until the twin is trusted, a degree-day fit of your actual energy stands in for the kWh.
- **Optimizer savings total**: question 1 summed over every stored day the optimizer ran, once the twin is trusted.

## The meter check

The twin is a model, so the integration also keeps what the meter says and uses it to check the twin's figure for what the optimizer saved.

- **The regression.** Every day's metered HVAC energy (or runtime energy without a power sensor) is recorded with its heating and cooling degree-days (65°F base). Days the optimizer controlled 10% of the day or less are baseline days, and a straight line through them gives kWh per degree-day for heating and cooling. Each needs 5 days with at least one degree-day before it is used.
- **The comparison.** On days the optimizer controlled 90% of the day or more, metered energy is compared with what the line expects for that weather. **Meter check (30 days)** is the saving over the last 30 such days, with an uncertainty from the line's scatter. Mixed days count in neither.
- **Agreement.** The meter agrees with the twin when the two figures are closer than their uncertainties added together (the twin's band plus the regression's uncertainty, never less than 1 kWh). The Energy tab's Meter check card shows the two side by side.
- **The A/B trial.** The [`start_ab_trial`](services.md#heatpump_optimizerstart_ab_trial--stop_ab_trial--ab_trial_result) service alternates the optimizer on and off in blocks and compares metered kWh per degree-day for each. It is the strongest check there is when one has been run.

The meter check needs both kinds of days, so it only has something to say once you have run with control off for a while and then with it on.

## Architecture

### Three-Tier Control

1. **Strategic planner (Layer 1)**: runs every few hours. Fetches the weather forecast, builds the setpoint schedule, decides when to re-plan.
2. **Tactical controller (Layer 2)**: runs every 5 minutes. Compares the predicted indoor temperature with reality and applies damped corrections when they diverge. Detects "disturbed" states (a window open, a party) when the error exceeds 2°F.
3. **Watchdog controller (Layer 3)**: event-driven. Detects manual overrides, mode changes, and thermostat unavailability. Starts a grace period on override before resuming.

### Thermal Model

**Primary: Performance Profiler.** Empirical lookup tables of observed temperature change rates, binned by `(outdoor_temp, solar_condition)` across four HVAC modes. The profiler drives all scheduling decisions. See [Performance Profiler](#performance-profiler).

**The twin house model.** A small linear model fitted from the house's hourly history, used only to replay finished days for the twin's figures. See [The twin](math.md#the-twin).

**Diagnostic: coarse thermal characterisation.** A drift slope `k` read straight off the profiler's passive-drift trendline, the time constant `tau = 1/k` that follows from it, and an envelope conductance `UA = C * k` where `C` is seeded from floor area. Single-node approximations, reported as such. See [Thermal Characterisation](math.md#thermal-characterisation).

### Schedule Optimization

**Flat by default.** The schedule sits at the comfort-band edge appropriate to the mode, which is what a plain thermostat does and is the right answer on most days. Pre-conditioning is a gated event, not a continuous mapping from an efficiency ranking onto the comfort band.

The gates are deliberately narrow:

- **Cooling** opens only when the unit is predicted to *saturate*: when the flat plan's simulated coast leaves the comfort ceiling with the compressor already at 100%. It does not open because the compressor is more efficient earlier. On this house, closed-loop replay against ten days of real data showed deeper and longer pre-cooling losing energy every time, with comfort never at risk: stored coolth leaks away before the afternoon peak.
- **Heating** opens when hours below the heat balance point are coming, where compressor pre-heat displaces resistance strip runtime. This is where pre-conditioning has a real payoff.

When a gate opens, the window is chosen by simulating a small candidate set (start 2-6 hours before the event, depth 1-3°F into the band) and picking the best simulated outcome by comfort excursion first and energy second. The flat plan is always in the candidate set, so it wins whenever pre-conditioning would not pay.

The plan's projected saving (the `projected_savings_pct` attribute of **Next change**) is quoted against the flat plan rather than a midpoint setpoint, so a normal day honestly reports 0.0%, and a saturation day where the planner spends energy to protect comfort can report slightly negative. Electricity rates and carbon intensity do not enter the plan.

### Data Flow

```
Climate Entity (thermostat)
    |
ThermostatAdapter (read state, detect overrides, write setpoints)
    |
Coordinator (5-min update cycle)
    |-- SensorHub (weather, room sensors, occupancy, power, rate, carbon intensity)
    |-- IndoorSignal (H, the house temperature, and b, the thermostat offset)
    |-- ApplianceManager (auxiliary appliance state)
    |-- AuxHeatLearner (learns HP baseline watts and when strip heat starts)
    |-- PerformanceProfiler (primary model: empirical HVAC performance bins, learned from H)
    |-- StrategicPlanner --> ScheduleOptimizer (profiler-driven, simulated on H + b)
    |-- TacticalController (drift correction)
    |-- WatchdogController (override detection)
    |-- TwinLedger (day records, the twin's runs, hourly price and carbon, the figures)
    |-- EnergyBaseline + SavingsTracker (HVAC energy, the meter check regression)
    |-- ABTrial (optional on/off experiment)
    |
Entities (about 30) and the sidebar panel
```
