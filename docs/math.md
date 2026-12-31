# Math

[Back to the README](../README.md)

The indoor signal (H + b), the performance profiler, the thermal characterisation, the twin, the meter check, the A/B trial and the backup heat learner. All temperatures are in °F internally. A °C install converts at the edges.

## Indoor signal: H + b

Every path that reads indoor temperature (the live five-minute cycle, the history replay, the recorder backfills and the Beestat import) builds the same two quantities with the same code (`engine/indoor_signal.py`).

### Screening

Each cycle has the room readings `r_i` and the thermostat's reading `T`. The thermostat is included in the screen but is never averaged into H. With at least three readings in total:

```
m = median({r_i} ∪ {T})
r_i is held out when |r_i - m| > 6 F
a held-out sensor counts again after 12 consecutive cycles (1 hour) within 6 F
```

The median is taken over all readings, including the one being tested.

A cycle is not learned from when one kept sensor moved alone:

```
d_i = r_i(now) - r_i(previous cycle)        for each kept sensor, at least 3 of them
skip if any |d_i - median(d)| > 1 F
```

A cycle is also not learned from when the set of sensors making H changed since the last cycle.

### H, the house temperature

Each sensor `i` carries a remembered bias `beta_i`, its usual difference from the house. Over the kept sensors `K`, and the subset `K'` that already has a bias:

```
H = mean over K' of (r_i - beta_i)      if K' is not empty
H = mean over K of r_i                  otherwise

beta_i <- r_i - H                                   first time seen
beta_i <- beta_i + (1/288) * (r_i - H - beta_i)     afterwards (about a day at 5-minute cycles)
```

When every sensor answers, the biases sum to about zero and H is their plain mean. When one is missing, held out or set aside, H is computed from the others and does not step. A new sensor takes its bias from the others and joins without a step. No weight depends on occupancy.

With no room sensors answering, H is `T`.

### Fan-only running

When the thermostat reports `hvac_action = fan`, a 30-minute settle timer starts and is renewed for as long as only the fan runs. Heating or cooling clears it. While it runs:

- room sensors on the thermostat's own device are left out of H
- `T` is not included in the screen
- no offset sample is taken

With no room sensors, those cycles are not learned from.

### b, the thermostat offset

Each clean cycle gives a sample `s = T - H`. It is recorded in the slot of its local hour `h`:

```
n_h <- n_h + 1
b_h <- s                                              first sample
b_h <- b_h + max(1/n_h, 1/168) * (s - b_h)            afterwards (about two weeks of that hour)
```

The offset at time `t` is interpolated between hour centres:

```
p = hour(t) + minute(t)/60 - 0.5
b(t) = b_floor(p) + (p - floor(p)) * (b_floor(p)+1 - b_floor(p))      slots taken mod 24
```

An hour with no samples uses the mean of the known hours. With no samples at all, `b = 0`.

### Where each is used

| Quantity | Used by |
|----------|---------|
| `H` | The performance profiler, the history replay, the twin's fit and its day records |
| `H + b(t)` | Every simulated thermostat (the plan, the forecast of the thermostat's own schedule, the twin's runs), the **Indoor temperature** entity, comfort ranges and setpoints, the forecast error |
| `b(t)` | The **Thermostat offset** diagnostic |
| `air` | What moving air does to both readings during a run ([The air](#the-air)). Added to `H + b(t)` in every simulated thermostat |

A simulated thermostat integrates the physics on H and, at each 5-minute step, compares `H + b(t)` with its setpoint, latching on beyond `setpoint ± differential/2` and off on the other side (the differential is at least 0.2°F). Temperatures go in and come out on the `H + b` scale, so callers work in thermostat numbers.

---

## Performance profiler

The forecast and the plan run on the twin's [house model](#the-house-model) once it has 14 days. Until then, and for a mode the house has run too little (20 hours of heating or cooling, 5 of strips), they use the profiler. It accumulates observed rates of change of H (°F/hr) into lookup tables keyed by `(outdoor_temp_bin, solar_condition)`, across four HVAC modes: cooling, heating, backup heat and passive drift.

### Observation recording

Each 5-minute cycle, the profiler records an observation if the interval is clean:

```
delta_F_per_hr = (H_now - H_prev) / (interval_minutes / 60)
outdoor_bin = round(T_outdoor)
```

Observations are discarded if `|H_now - H_prev| > 2.0 F` (per 5-min interval) or `|delta_F_per_hr| > 15.0 F/hr`. An interval more than 50% off the expected five minutes is skipped, and so is any cycle the indoor signal marks as not to be learned from. Passive drift is recorded only while the thermostat's mode is not off.

Intervals with backup heat running (from the aux override, the duct sensor, the thermostat's `hvac_action` or its `aux_heat` attribute) are recorded as backup heat, never as compressor heating.

### Solar condition classification

| Condition | Criterion |
|-----------|-----------|
| Night | Sun elevation ≤ 0 |
| Sunny | Daylight and `T_attic - T_outdoor > 10.0 F` |
| Cloudy | Daylight and `T_attic - T_outdoor ≤ 10.0 F` |

Without an attic sensor, daytime observations go into the overall bins only. When simulating the forecast, each hour is classified from cloud cover: under 30% is sunny, more is cloudy, and the sun below the horizon is night.

### Trendline generation

For each `(mode, solar_condition)` combination with enough data, a linear trendline is computed by least squares across outdoor temperature bins:

```
delta_F_per_hr = slope * T_outdoor + intercept
```

Trendlines require at least 5 distinct outdoor temperature bins each containing 6+ samples.

### Confidence metric

Confidence per mode is the geometric mean of three factors:

```
coverage = (bins_with_data / expected_range_bins)
depth    = min(1.0, total_hours / 48.0)
quality  = (bins_with_6plus_samples / bins_with_data)

mode_confidence = (coverage * depth * quality) ^ (1/3)
```

Expected outdoor ranges per mode: cooling 65-100F, heating 0-55F, backup heat 0-35F, passive drift 20-90F.

Overall confidence is the minimum across modes with at least 30 observations. Modes with fewer observations are excluded, so a mode that is out of season (backup heat in spring) does not pull confidence to 0%.

Two values are derived from that minimum:

| Value | Used for | Behavior |
|-------|----------|----------|
| Raw | Activation tier and every other control decision | Follows the measurement exactly, up and down |
| Displayed | **Learning progress**, the panel, log lines | High-water mark, clamped so it can never exceed raw by more than 10 percentage points |

Control decisions use the raw value, so a stale high-water mark cannot hold a tier after a season change, an HVAC repair, insulation work or a partial model reset.

### History replay

On first startup, the profiler replays up to 10 days of thermostat, room sensor and weather history from Home Assistant's recorder. Each historical interval goes through the same indoor signal and the same recording as live data, including solar condition classification from historical attic temperature and sun elevation.

---

## Thermal characterisation

This is a coarse diagnostic derived from measured data. It does not drive scheduling.

Treating the house as a single node, passive drift with the HVAC off is

```
dT_in/dt = k * (T_out - T_in)
```

so the slope of the measured passive-drift trendline against outdoor temperature is `k`, and the time constant is its reciprocal:

```
tau = 1 / k
UA  = C * k
```

`C` (thermal mass) is seeded from conditioned floor area at 0.6 BTU/°F per square foot. It is not estimated from data, and it feeds only these diagnostics.

A house is not one node, so the derived figures are labelled as approximations. **Thermal time constant** is unknown (its `source` attribute says `unmeasured`) when the profiler has too little passive data, or when the fitted slope falls outside a credible range.

---

## The twin

The twin (`engine/twin.py`, `engine/twin_house.py`, `learning/twin_ledger.py`) replays each finished day under several schedules. A simulated run is only compared with another simulated run of the same model.

### The house model

All rates in °F per hour, on H:

```
drift = k * (T_out - T_in) + c + s . sun(t) + g * (T_stored - T_in)
heat  = a_h + b_h * T_out + drift          compressor heating (net)
cool  = a_c + b_c * T_out + drift          cooling (net)
aux   = heat + a_x                         strips on top of the compressor
```

`sun(t)` has five features: clear-sky sun on the roof and on one wall, the same two through a 2-hour lag, and their sum through an 8-hour lag. The wall's azimuth is picked from eight compass directions by which fits the data best. Clear-sky sun is scaled by cloud cover with the Kasten-Czeplak factor `1 - 0.75 * cloud^3.4` (1 when cloud cover is unknown). The lags model heat that the attic and walls absorb in the afternoon and release in the evening and overnight.

`T_stored` is the temperature of the walls, floors and furniture, taken as the indoor temperature through a 12-hour lag:

```
dT_stored/dt = (T_in - T_stored) / 12 h
```

It carries on from day to day. A house warmed quickly falls back because `T_stored` is still behind, and one that has been warm all day stays warm after the heat stops. A negative `g` is not possible, so the fit is then made without it.

Each simulated run keeps its own `T_stored`. The live model is refused if it is not physical: `k` below its minimum, or a mode that heats or cools the wrong way in the weather it ran in.

### The air

When a run starts, the air around the sensors moves before the house changes, and the reading can go the wrong way first. The reading is taken as the house plus two terms that build up while air is blown and die away after:

```
reading = H + f_1 * u_1 + f_2 * u_2
u_i' = (1 - u_i) / tau_i   while blowing      tau = 8 and 30 minutes
u_i' = -u_i / tau_i        otherwise
```

`f` is learned per mode (heat, cool, fan alone) from the last 60 starts that followed 30 minutes of still air, by how far the reading had moved 5, 10, 20, 30 and 40 minutes in, less what the machine and the drift had really done. It needs 10 starts. Strips warm the air the compressor alone leaves cool, so minutes with strips count as still air. An imported export reads the house with other sensors, so its starts are learned from separately and used only for imported days.

### The next start

The compressor starts when the thermostat's reading is `on` short of its setpoint and stops `off` past it. Both are learned from this thermostat's own runs, for heating and cooling apart, once there are 20 (1°F apart in all until then). `on` is the median. So is `off` for heating. For cooling it is the mean, because some runs end at the setpoint and others go on past it to dry the house.

The forecast starts from the house on the thermostat's scale, `H + b`. What the thermostat reads beyond that now, `r`, fades: at `m` minutes it still decides on `H + b + r * exp(-m / 120)`.

With nothing running the forecast is off by about `s(m) = 0.47 * sqrt(m / 60)` °F after `m` minutes. The first start is looked for with the house `z * s(m)` nearer to it:

| Run | `z` |
|---|---|
| Soonest | 1.6 |
| Likely, which the published forecast uses | 0.5 |
| Latest | -0.4 |

`z` is above 0 for the likely start because any wobble toward the start sets it off, so half of all starts come before the expected line gets there.

The range runs from the soonest less a margin to the latest plus a margin. The margins stand for what no simulation knows, such as a setpoint changed by hand. They are 45 and 60 minutes until 20 ranges have been held against the start that came. From then on each is what 9 in 10 of the last 100 starts needed, between 5 minutes and 3 hours. The range looks 12 hours ahead. It is worked out again every half hour, and when the setpoints, the mode or who is in charge change.

### The fit

Each usable stretch of two hours gives one row, the one across midnight included:

```
y = (H_top(h+2) - H_top(h)) / 2               change from the top of one hour to two later, F per hour
x = [f_h, f_h*T_out, f_c, f_c*T_out, f_a, T_out - H_mean, 1, sun_1..sun_5, T_stored - H_mean]
```

where `f_h`, `f_c`, `f_a` are the fractions of the time the compressor heated, cooled, and the strips ran. Hours too cold for the compressor, with the strips heating alone, count in `f_a` and not in `f_h`. What moving air did to the readings at either end is taken out of `y`. The 13 coefficients are solved by least squares with a tiny scale-free ridge, from running sums of `XᵀX` and `Xᵀy`.

- Days are split into two folds by day parity. Each day is simulated by the fold that does not contain it.
- The sums decay with a one-year half-life, so winter coefficients are still available after a summer.
- The integration's own days from the last 60 can count for more than the rest, because an imported export reads the house with other sensors. Older days are tried at weights from 1 down to 0.003. Each is scored by predicting one fold's recent hours from the other fold, and the largest weight within 5% of the best is used. It needs a recent day in each fold. Imported days are always simulated with every day weighed by age alone.
- Days summed by 0.15.4 or earlier hold no `T_stored`. They still count, with `g = 0`, until the days kept, or the same export imported again, cover at least half as many.
- A day enters the fit with at least 20 hours of rows and outdoor readings for 80% of its hours.
- A fold is used once it has 14 valid days and at least 20 hours of runtime in the mode that carries most of the day being simulated. With two folds, that is about four weeks of days.

Backup heat in a simulated run follows a rule learned from at least 10 real strip starts: strips come on once the compressor has been heating without a break for the median runtime seen before real starts, and only at or below the 99th-percentile outdoor temperature seen at a start. Without enough starts, strips come on when the house is still 1.5°F below target near the heat balance point.

### The runs

| Run | Schedule | Days |
|-----|----------|------|
| `replay` | The real setpoints | Every simulated day |
| `reference` | The reference setpoints held, in each row's real mode. On heat_cool rows `cool = max(ref_cool, ref_heat + 2)` | Every simulated day |
| `warmer` | Real setpoints a degree toward comfort (heat up, cool down) | Every simulated day |
| `setback` | Real setpoints a degree the other way | Every simulated day |
| `plan` | The integration's plan as recorded | Controlled ≤ 10% of the day, and the plan covers all but 2 hours of it |
| `schedule` | The household's typical schedule | Controlled ≥ 90% of the day, once a typical schedule exists |

The degree is `step = 1` on a °F install and `1.8` on a °C one. On heat_cool rows the shifted setpoints keep at least 2°F apart: the side that matters that day (heating or cooling, by runtime) moves and the other is moved to keep the gap.

The typical schedule is built from the most recent days the integration controlled for no more than 10% of the day, at most 28 of them and none older than 60 days, with at least 5 weekdays and 2 weekend days. Per 15-minute local slot, separately for weekdays and weekends: the most common mode, then the median heat and cool setpoints among days in that mode. The last one built is kept per season (heating or cooling), so it remains available through a long period of control.

Consecutive days continue from the previous day's end temperature and stored heat for each run. The first day of a chain is a warm-up day and is not counted.

### Energy

Runtime becomes energy with watt constants that are the same in every run of a day:

```
E = h_heat * P_heat + h_cool * P_cool + h_aux * P_aux        kWh, hours of each
```

`h_heat` already includes the hours the strips ran alongside the compressor, and `P_aux` is the strip draw on top. `P_heat` and `P_cool` are measured (the metered kWh over compressor-on, strip-off hours with a power reading in the last 30 days) once there are 10 such hours, rated otherwise. `P_aux` is the configured strip size, or 10 kW.

### Hourly price and carbon

Each day keeps hourly means of the electricity price `p(h)` and the grid carbon intensity `c(h)`. For a run with hourly energy `e(h)`:

```
p_run = sum_h p(h) * e(h) / sum_h e(h)        energy-weighted price of that run
c_run = sum_h c(h) * e(h) / sum_h e(h)        energy-weighted intensity

cost_run = E_run * p_run
co2_run  = E_run * c_run
```

An hour with no price uses the mean of the day's known hours. The actual day is priced on metered energy where it has readings, runtime otherwise. A day with no price at all uses the current rate (or the current or fixed intensity).

### Accuracy and the grade

The window `W` is the last 30 valid days the twin recorded itself (imported days excluded). A valid day was simulated, is not a warm-up day, has at least 1,200 covered minutes and outdoor readings for 80% of its hours.

```
g = sum E_replay / sum E_actual                  gain (Twin bias = (g - 1) * 100%)
w = sum |E_replay - E_actual| / sum E_actual     daily error
g_comp = compressor hours, replay / actual
g_aux  = strip hours, replay / actual            (needs 2 h of real strip runtime and 10 days
                                                  with strips, real or replayed)
```

| Grade | Condition |
|-------|-----------|
| `warming_up` | fewer than 7 days in W |
| `idle` | `sum E_actual < 10 kWh` |
| `good` | every gain within ±10% of 1 and `w ≤ 0.20` |
| `fair` | every gain within ±25% of 1 and `w ≤ 0.35` |
| `poor` | otherwise |

When strips ran 2 h or more, real or replayed, but `g_aux` is not available, the grade is `fair` at best. The 10 days come from one winter of a real house. Over the whole winter the replay's strip hours were 1.04 of the real ones, but two days with strips picked at random landed within ±25% only 58% of the time, and ten days about 90%.

Savings figures are published only for `good` and `fair`.

### The figures

Each day's difference between a run and the replay is divided by the clamped gain, so a twin that reads high does not inflate its savings:

```
g_c = clamp(g, 0.67, 1.5)
D_run       = sum over W of (E_run - E_replay) / g_c
D_run_cost  = sum over W of (cost_run - cost_replay) / g_c      likewise for CO2
band = min(0.50, max(0.10, |g - 1|, |k - 1|))
```

| Figure | Formula | Sign |
|--------|---------|------|
| Optimizer effect, days it ran | `D_schedule` | positive: your usual schedule would have used more |
| Optimizer effect, days it watched (only when no day in W has a `schedule` run) | `-D_plan` | positive: following the plan would have used less |
| Savings vs reference | `D_reference` | positive: holding the reference would have used more |
| Lifetime | `D_schedule` over every stored valid day with a `schedule` run | |

Each comes in kWh, money and grams of CO₂. The reference percentage is `D_reference / sum max(0, E_actual + d_reference)`.

### One degree, both ways

For each valid day of the current season (heating when heating runtime exceeds cooling, and a day with no runtime counts as heating below a 60°F mean), from the last 120:

```
up_day   = (E_warmer - E_replay) / g_c      a degree more comfort costs
down_day = (E_replay - E_setback) / g_c     a degree back saves
```

Days are binned by their mean outdoor temperature in 5°F bins, and a bin needs at least 2 days. Today's figure is the bin of today's full-day mean outdoor temperature: the hourly means so far, then the forecast for the rest of the day. Money and CO₂ are binned the same way from each day's hourly pricing.

Before the grade is `good` or `fair`, or when today's bin is empty, a degree-day fit of the actual energy supplies the kWh (`source: regression`):

```
E_day = intercept + slope * max(0, B - T_out)              heating, balance point B searched over 45-70 F
up    = slope * (max(0, B + step - T_out) - max(0, B - T_out))
down  = slope * (max(0, B - T_out) - max(0, B - step - T_out))
```

(cooling mirrors it, with `B` over 60-80°F). Its money and CO₂ use the window's energy-weighted price and intensity. Where the fit is good (`R² ≥ 0.5`) and at least 10 days have both figures positive, `k = sum twin / sum regression` measures how far the two differ, and enters the band.

---

## The meter check

The meter check (`learning/energy_baseline.py`) compares the twin's optimizer effect with metered energy, using a degree-day regression.

### Day records

Each local day records its HVAC energy (metered where there is a power sensor, runtime times watts otherwise), its mean outdoor temperature `T̄`, and the fraction of the day the integration was writing setpoints.

```
CDD = max(0, T̄ - 65)
HDD = max(0, 65 - T̄)
```

A day is usable with at least 1,200 covered minutes and outdoor readings for 80% of them. It is a baseline day when the integration controlled 10% of it or less, an optimized day at 90% or more, and mixed (unused) in between.

### The regression

Over usable baseline days, separately for heating (`HDD ≥ 1`) and cooling (`CDD ≥ 1`):

```
kWh = slope * DD + intercept
```

A slope is published once its mode has 5 days. Under 10 days the line goes through the origin. From 10 days, it has an intercept. A negative slope falls back to the origin fit, clamped at zero. The baseline `base_kWh` is the larger intercept, and the scatter `sigma` is the mean absolute residual.

```
expected(day) = kwh_per_cdd * CDD + kwh_per_hdd * HDD + base_kWh
```

### The 30-day figure

Over the last 30 usable optimized days with at least one degree-day:

```
saved       = sum expected - sum actual
saved_pct   = saved / sum expected
uncertainty = sigma * days
```

### Agreement

With the twin's optimizer effect `D` (kWh) and its band:

```
agrees = |D - saved| <= max(|D| * band + uncertainty, 1 kWh)
```

### The A/B trial

Usable days inside the trial are assigned the same way as the meter check's: on when the integration controlled 90% of the day or more, off at 10% or less, mixed days skipped. Days with under 1 degree-day are skipped too. For each day, `kWh / degree-days`, then:

```
difference = mean_off - mean_on                          positive: the optimizer used less
se = sqrt(var_on / n_on + var_off / n_off)               sample variances
t  = difference / se
conclusive when n_on >= 4, n_off >= 4 and |t| >= 2
```

---

## Backup heat learner

When a heat pump switches to backup or emergency heat, the circuit draws 2–3× more power as resistive strips run alongside, or in place of, the compressor. The learner tracks what the heat pump alone draws and when the strips tend to come on.

Detection uses the first available source: the backup heat override entity, then the supply duct temperature (above 110°F, or above 100°F and rising faster than 3°F a minute, while heating), then the thermostat's `hvac_action` (`aux_heating` or `emergency_heating`), then its `aux_heat` attribute.

### 1. Heat pump baseline watts

During every 5-minute interval where the system is heating and backup heat is not active, the HVAC power (the power sensor's reading, or the estimate for heating without one) updates an exponential moving average:

```
W_hp = W_circuit                              first sample
W_hp = 0.05 * W_circuit + 0.95 * W_hp         afterwards
```

It counts as learned after 12 samples. The slow average keeps a single cold-snap reading or a compressor startup surge from moving it far.

The `today_kwh` attribute of **Backup heat energy** uses it:

```
kWh_strip += (W_circuit - W_hp) * interval_minutes / 60 / 1000      while strips run and W_circuit > W_hp
```

### 2. Activation threshold

On each rising edge of backup heat, the learner records the effective outdoor temperature (wind-chill adjusted when a wind speed is known, below 50°F and above 3 mph) and updates:

```
T_threshold = T_eff                                   first event
T_threshold = 0.2 * T_eff + 0.8 * T_threshold         afterwards
```

The default before learning is 25°F, and it counts as learned after 3 events. This is the `below_learned_f` attribute of **Backup heat expected**.
