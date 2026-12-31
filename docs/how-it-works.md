# How it works

[Back to the README](../README.md)

## Background

A heat pump's efficiency depends on the outdoor temperature. In mild conditions it may deliver 3 to 4 units of heating or cooling per unit of electricity. At a summer peak or on a cold winter morning that ratio falls, and below the heating balance point resistance backup heat takes over at roughly 1:1.

A thermostat reacts to the current temperature and runs whenever the house drifts outside the setpoint. This integration reads the weather forecast and can shift runtime to other hours, always inside the comfort range you define.

The saving from shifting runtime is small. A thermostat can only observe the net indoor temperature change while the HVAC runs, and that number mixes the machine's output with the load from outdoors. In one measured 365-day profile, cooling moved the house about 3.2°F/hr at 75°F outdoor and about 2.2°F/hr at 96°F, which reads as a 1.5x efficiency spread. Passive drift at those outdoor temperatures was +0.9°F/hr and +1.8°F/hr, so the compressor's own contribution was roughly 4.1°F/hr and 4.0°F/hr. Most of the apparent spread comes from the building.

Pre-conditioning also costs energy. Holding the house further from the outdoor temperature raises the loss rate for as long as it is held, and stored heat or cooling leaks away over the building's thermal time constant, which is a handful of hours for a typical home. Shifting runtime pays when it avoids resistance backup heat below the balance point, or when it keeps the house comfortable on a day the system would otherwise run flat out and still fall behind. The plan does not use electricity prices. Rates and carbon intensity are used only to price what the twin reports.

On a flat electricity rate, expect single-digit percent energy savings. The setpoints you choose usually matter more than when the system runs.

## The indoor temperature: H + b

A thermostat reports one spot in the house. An Ecobee also blends in whichever remote sensors it counts as occupied, and a thermostat near a west window reads warm in the afternoon. With room sensors configured, the integration keeps two quantities.

- H, the house temperature, is the equal-weight average of your room sensors. A stray sensor is screened out, and H does not step when a sensor drops out or returns. H is never weighted by occupancy. Every model learns from H.
- b, the thermostat offset, is the thermostat's reading minus H. It is kept as a profile by hour of day, because it follows the thermostat's comfort-setting schedule.

A real thermostat compares its own reading with its setpoint, so every simulated thermostat runs on H + b. That covers the plan, the forecast and every run of the twin. Comfort ranges, setpoints, the **Indoor temperature** entity and the panel's two-day chart are on the H + b scale, so they read as thermostat numbers.

With no room sensors, H is the thermostat's own reading and b is 0. Dropouts, stray sensors and fan-only running are covered in the [configuration guide](configuration.md#indoor-temperature-h--b) and the [math](math.md#indoor-signal-h--b).

## The learned model

### Performance profiler

The profiler records the observed rate of change of H every 5 minutes into lookup tables keyed by `(outdoor_temp, solar_condition)`, for four modes: compressor cooling, compressor heating, backup heat, and passive drift (no HVAC). It drives the forecast and the plan in the first two weeks. After that the twin's house model does, which also knows the heat the walls and furniture hold.

Solar condition is night when the sun is below the horizon. In daylight it is classified from the attic temperature sensor: sunny when the attic exceeds outdoor by more than 10°F, cloudy otherwise. Without an attic sensor, daytime observations go into the overall tables only.

On first setup, a history replay runs up to 10 days of recorder data through the profiler, so it can reach initial confidence within hours.

Backup heat is kept out of the compressor's tables. An interval is filed under backup heat when the thermostat, a sensor or the supply duct probe says strips were on, in live measurements and in the replay. A run helped by strips warms the house several times faster than the compressor alone, so mixing the two would make cold-weather warm-ups look quicker than they are.

The recorded rates are net: they include the building's own drift during the same interval. Subtracting the passive drift rate at the same outdoor temperature and solar condition gives the machine's own contribution. [Background](#background) has a worked example.

The profiler rejects outliers: temperature changes greater than 2°F in a 5-minute interval, or rates above 15°F/hr.

### Confidence

Confidence per mode is the geometric mean of three factors: coverage (the fraction of the expected outdoor temperature range with data), depth (total observation hours against a 48-hour minimum), and quality (the fraction of temperature bins with 6 or more samples). Each of the four modes has its own confidence. Overall confidence is the minimum across modes with at least 30 observations, so a mode the house has not used yet (cooling in spring, backup heat in summer) does not count.

**Learning progress** shows a high-water mark of overall confidence that is never more than 10 percentage points above the raw value. Activation tiers and every other control decision use the raw value.

### Activation tiers

With the **Control** switch on, the integration starts changing the thermostat in stages. The current tier is the `activation_tier` attribute of **Learning progress**.

| Tier | Requirements | Behavior |
|------|-------------|----------|
| Learning | Fewer observations than the Conservative tier needs. The history replay may get past this within hours. | No thermostat changes. Status reads **Learning**. |
| Conservative | Passive drift confidence ≥ 70% and at least 30 observations in the current heating or cooling mode | The plan stays inside the inner 80% of your comfort range and does not include pre-arrival conditioning. |
| Standard | Overall confidence ≥ 50%, or confidence ≥ 50% for the current mode | Full use of your comfort range. |
| Confident | Overall confidence ≥ 70% | The same behavior as Standard. |

The Conservative tier uses a narrower band because the width of the band sets how far a setpoint can move from the middle of your range. Your configured comfort range is never exceeded in any tier.

### Thermal characterisation

From the passive-drift trendline the integration also derives a drift slope `k`, a time constant `tau = 1/k`, and an envelope conductance `UA = C * k`, where `C` is seeded from floor area. These are single-node approximations shown as diagnostics. They do not drive the plan. See [Thermal characterisation](math.md#thermal-characterisation).

## The forecast

The indoor forecast is a simulation of the house under a setpoint schedule. With control on, that schedule is the plan. With control off, while paused, during a manual override and before control has started, the thermostat runs its own program, so the forecast simulates that program.

The program is read from what the thermostat did. The integration keeps each day's setpoints and reduces the recent days it was not controlling (up to 28, none older than 60 days) to a typical weekday and a typical weekend day in 15-minute slots, using the most common mode and the median setpoint. Two days are enough to start. Weekdays and weekends get separate schedules once there are two of each. The setpoint in force now is held until the typical day next moves by half a degree or more, as a thermostat holds a manual change until its next scheduled period. The thermostat's current mode is kept for the whole forecast.

Before there are two days to read a schedule from, the thermostat's current setpoint is held for the whole forecast.

Every forecast starts from H + b now. Right after a restart or a saved settings change, before the first five-minute update has run, H is built from the current room readings and b comes from the stored hourly profile. With no room sensors it is the thermostat's own reading.

The top of the panel also says when heating or cooling starts next: the likely time and a range. The range is meant to hold 8 starts in 10. It is narrow just before a scheduled step and wide when the house is levelling off near the point where the thermostat starts. The integration checks each range against the start that came and adjusts the next ones, so a home that is often changed by hand gets wider ranges. How they have done is under **Details** on the same tab.

The `forecast_basis` attribute of the **Status** and **Next change** entities says which schedule is in use: `thermostat`, `plan`, or `passive` (drift only, when control is on but the model is still learning).

## The plan

### Three control layers

1. The strategic planner runs every few hours (4 by default). It fetches the weather forecast (from the service that has been closest to your outdoor sensor, see [Configuration](configuration.md#weather-services)), builds the setpoint schedule and decides when to re-plan.
2. The tactical controller runs every 5 minutes. It compares the predicted indoor temperature with the measured one and applies damped corrections when they diverge. An error above 3°F (a window open, a party) puts it in a "disturbed" state.
3. The watchdog is event-driven. It detects manual thermostat changes, mode changes and an unavailable thermostat. After a manual override it starts a grace period before control resumes.

### The schedule

By default the schedule is flat. It sits at the edge of the comfort range for the current mode, which is what a plain thermostat does. Pre-conditioning is added only in two cases.

- In cooling, when the flat plan's simulation shows the temperature going above the comfort ceiling with the compressor already running 100% of the time. Higher compressor efficiency earlier in the day is not a trigger, because stored cooling leaks away before the afternoon peak.
- In heating, when hours below the heat balance point are coming, where compressor pre-heat replaces backup heat runtime.

In either case the planner simulates a small set of candidates (start 2-6 hours before the event, depth 1-3°F into the range) and picks the best one by comfort excursion first and energy second. The flat plan is always a candidate.

There is a third case when electricity prices change through the day (a time-of-use tariff or an hourly price forecast): pre-conditioning ahead of an expensive block, so the system coasts through it. The candidates are priced hour by hour and ranked by comfort first and cost second, and one is used only if the day comes out at least 3% cheaper than the flat plan. See [Planning around expensive hours](configuration.md#planning-around-expensive-hours).

The plan's projected saving (the `projected_savings_pct` attribute of **Next change**) is measured against the flat plan. A normal day reports 0.0%, and a day with pre-cooling to protect comfort can report slightly negative. With varying prices the same sensor carries `projected_cost` and `projected_flat_cost`. Carbon intensity does not enter the plan.

## How the twin reports savings

The twin answers three questions, each in kWh, money and CO₂.

1. What did the integration save? On days it controlled, this is what your usual schedule would have used, minus what was used. On days it did not control, this is what following its plan would have saved.
2. What do your setpoints save against holding a fixed temperature? The reference temperature is 72°F by default, set under **Configure → House and equipment**.
3. What does one degree cost, in each direction?

### The runs

The twin is a model of your house fitted from its own hourly history: how fast it drifts toward the outdoor temperature, how much the compressor and the strips add at each outdoor temperature, and how sun on the roof and walls keeps adding heat for hours afterwards (see the [math](math.md#the-twin)). The twin learns from H, and its simulated thermostat compares H + b with the setpoints.

The simulated thermostat is learned too, from your own heating runs: how far below the setpoint it starts the compressor and where it stops, how much lower it reads than the house while the compressor runs, how early it starts for a scheduled step, and when it brings backup heat in and lets it go. These decide which hours get backup heat, and strips draw about three times what the compressor does. Each is learned on its own evidence and has a plain default until then. See [What is learned about your thermostat](configuration.md#what-is-learned-about-your-thermostat).

At the end of each day the twin replays that day several times with the same weather.

| Run | Setpoints |
|-----|-----------|
| Replay | Your real setpoints. Every other run is compared with this one, and it is the twin's accuracy test. |
| Usual schedule | Your household's typical weekday or weekend schedule. Run on days the integration controlled (90% of the day or more). |
| Plan | The integration's plan as recorded. Run on days it did not control (10% of the day or less). |
| Reference | The reference temperature held all day, in each hour's real mode. On auto (heat_cool) days the heat and cool setpoints keep at least 2°F apart. |
| 1° warmer, 1° cooler | Your real setpoints a degree either way. On auto days the setpoints keep a 2°F gap. |

A simulated run is only compared with another simulated run, so a model error appears on both sides of each subtraction. Energy is runtime multiplied by fixed watt figures that are the same in every run. The watt figures are measured from your power sensor once there are 10 hours of compressor running with a reading, and rated otherwise. The degree is 1°C on a Celsius install.

### Hourly pricing

Each day keeps its hourly electricity price, its hourly grid carbon intensity and, with a power sensor, its metered energy by hour. Each run's energy is priced at the hours it falls in, so a run that moves heating into a more expensive or more carbon-intensive hour shows the difference. A day recorded without a price or an intensity is priced at the current rate and the current (or fixed) intensity.

### The grade

Every day the replay run's energy is compared with your real runtime energy. Over the last 30 usable days the twin reports a gain (replay energy over real, shown as **Twin bias**), the same ratio for compressor hours and strip hours, a daily error, and a grade.

| Grade | Means |
|-------|-------|
| Warming up | Fewer than 7 usable days |
| Idle | Under 10 kWh of real runtime energy in the window |
| Good | Gains within 10% and daily error within 20% |
| Fair | Gains within 25% and daily error within 35% |
| Poor | Neither |

Backup heat changes a lot from day to day, so its ratio is judged only once strips have run, for real or in the replay, on 10 of those days. Until then the grade rests on the rest and can be Fair at best.

Savings figures are shown only for Good or Fair. Each figure is divided by the gain, so a twin that reads 10% high does not report 10% more savings. Each carries an uncertainty band of at least 10%.

### How long it takes

The fit needs about four weeks of days before the twin can simulate one. Days are split into two halves (alternate days), and each day is simulated by the half that did not include it. The recorder backfill supplies your last ten days at the start. An imported [Beestat export](services.md#heatpump_optimizerimport_thermostat_history) with room sensor data adds earlier seasons to the fit. The twin's figures and grade still use only days it recorded itself.

The usual schedule is built from recent days the integration did not control (at least five weekdays and two weekend days, none older than 60 days) and kept per season, so it remains available after months of control. `baseline_complete` fires the first time the usual schedule is available.

### The figures

- **Optimizer savings (30 days)** answers question 1 over the twin's last 30 usable days.
- That entity's `reference_kwh` attribute answers question 2.
- **Cost of one degree today** (**Energy for one degree today** without a rate) answers question 3. It is looked up by today's full-day mean outdoor temperature (the hours so far and the forecast) in 5°F bins of past days. Until the grade is Good or Fair, a degree-day fit of your actual energy supplies the kWh.
- The savings entity's `total_kwh` attribute is question 1 summed over every stored day the integration controlled, once the grade is Good or Fair.

### What would save most

The panel's Savings section ranks a few changes by what they would save over a month of the recent weather. Each is the twin running the last three weeks of real days again with one thing changed, compared with the same days run as they were:

| Change | The run |
|--------|---------|
| A degree less comfort | The one-degree figure above, over a month. |
| Another setback depth | The best depth from the setback runs against your schedule's own depth. |
| A later warm-up | Each morning step up in the heat setpoint an hour later. |
| No early start | The thermostat does not start early for a scheduled step. Only where it is seen to. |
| A lower strip lockout | Backup heat locked out 5°F further down. Only where a lockout is known. |

Beside the saving, each line says what it costs: the extra time the house spends more than a degree off the setpoints it was really given, and the change in backup heat. A change that moves the energy by less than the twin can tell is "too small to tell yet". That limit is the largest of three: the twin's miss against your meter, its daily error divided by the square root of the days it ran, and 1%. The setback card uses the same limit. A lower backup heat lockout also waits until backup heat has been checked. All of these stay in the drawer, with the changes that would use more. The list is heating season only for now. Nothing here changes the thermostat.

### Rate plans

Comparing rate plans needs no model. The whole-home meter is kept hour by hour, so the hours the house really used are priced twice: under your rates and under the plan you enter in the panel, under Savings (or with [`compare_rate_plan`](services.md#heatpump_optimizercompare_rate_plan--clear_rate_plan)). Only days with at least 20 metered hours count, and at least 14 such days are needed. A yearly figure is given only with 330 days or more, since a plan that wins in winter can lose in summer. Without a whole-home meter the heat pump's own hours are priced instead, and the card says it covers heating and cooling only. The one assumption is that you would use power at the same times.

## The meter check

The meter check compares the twin's figure for question 1 with metered energy.

- Every day's metered HVAC energy (or runtime energy without a power sensor) is recorded with its heating and cooling degree-days (65°F base). Days the integration controlled 10% of the day or less are baseline days. A straight line through them gives kWh per degree-day for heating and for cooling. Each line needs 5 days with at least one degree-day before it is used.
- On days the integration controlled 90% of the day or more, metered energy is compared with what the line expects for that weather. **Meter check (30 days)** is the saving over the last 30 such days, with an uncertainty from the line's scatter. Days between 10% and 90% count in neither group.
- The meter agrees with the twin when the two figures are closer than their uncertainties added together (the twin's band plus the regression's uncertainty, never less than 1 kWh). The panel's **Meter check** drawer, under Accuracy, shows the two side by side.
- The [`start_ab_trial`](services.md#heatpump_optimizerstart_ab_trial--stop_ab_trial--ab_trial_result) service alternates control on and off in blocks and compares metered kWh per degree-day for each. A finished A/B trial is the strongest check available.

The meter check needs both kinds of days, so it has a result only after a period with control off and then a period with control on.

## Checkpoints

A checkpoint marks a day the house or its equipment changed. The days before it are one era, the days after it another. Code: `learning/checkpoints.py` (the record and the arithmetic) and `coordinator_checkpoint.py` (applying one).

### Why a reset is not enough

Most of what is learned falls into two kinds:

- **Undated sums.** The profiler's bins and the twin's fit are running totals. A day cannot be taken back out of them, so they cannot be split at a date. A checkpoint keeps the old ones whole and starts new ones.
- **Dated records.** Twin day records, hourly power readings, energy days and runtime days each carry their date. A checkpoint deletes none of them. Each store is told the first day of the current era and reads from there.

Three paths would otherwise put the old house back into the new model, and each is closed:

| Path | What a checkpoint does |
|------|------------------------|
| History replay after a reset or a reload (10 days of recorder history) | Replays reach back no further than the era's first day. A checkpoint made today replays nothing. |
| Re-pricing stored days on every start | After an equipment change, days before the checkpoint keep their watts. |
| A Beestat import of older days | Imported days from before the checkpoint are simulated on the old model and stay out of the new fit and today's statistics. |

### The comparison

The twin keeps the old fit as the prior model, with how it scored against the meter over its last 30 days (its gain and its daily error) and the range of daily mean outdoor temperatures it was seen at, for heating and cooling days apart.

For each day of the new era, the prior model is run with the day's real setpoints, weather and sun. That run is stored on the day as the `before` arm. The change is then:

```
before = sum of the prior model's energy on those days / prior gain
saved  = before - metered or runtime energy actually used
```

Dividing by the prior gain corrects for how far the old model ran from the meter while it was current. After an equipment change the prior model's runtime is priced at the old equipment's watts.

The margin is the old model's daily error times `sqrt(1/n + 1/m)`, where `n` is the days compared and `m` the days the gain came from, and never less than 5%. A change inside the margin, or fewer than 14 days, is reported as not settled, and the panel shows no number. Days whose mean outdoor temperature falls more than 3°F outside what the old house was seen at are counted and left out.

The cross-check fits energy per degree-day through the origin on each side, over days whose degree-days both sides cover, with at least 7 days each. A difference under 10% is called scatter.

### Taking one back

The latest checkpoint stores the profiler, the backup heat learner, the duct detector, the power fit and the twin's earlier era state. Removing it puts those back. The twin's old fit returns and the days since are added to it. When a second checkpoint is added, the first lets its stored learners go, so only the latest can be taken back.

## Data flow

```
Climate Entity (thermostat)
    |
ThermostatAdapter (read state, detect overrides, write setpoints)
    |
Coordinator (5-min update cycle)
    |-- SensorHub (weather, room sensors, occupancy, power, rate, carbon intensity)
    |-- IndoorSignal (H, the house temperature, and b, the thermostat offset)
    |-- ApplianceManager (auxiliary appliance state)
    |-- AuxHeatLearner (learns HP baseline watts and when backup heat starts)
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
