# Math

[Back to the README](../README.md)

Performance profiler, thermal characterisation, calibrator and aux heat learner.

## Performance Profiler
The profiler is the primary thermal model. It accumulates observed indoor temperature change rates (F/hr) into solar-aware 2D lookup tables, keyed by `(outdoor_temp_bin, solar_condition)`, across four HVAC modes.

### Observation recording

Each 5-minute coordinator cycle, the profiler records an observation if the interval is clean (no appliances active, no outliers):

```
delta_F_per_hr = (T_indoor_now - T_indoor_prev) / (interval_minutes / 60)
outdoor_bin = round(T_outdoor)
```

Outlier rejection: observations are discarded if `|T_indoor_now - T_indoor_prev| > 2.0 F` (per 5-min interval) or `|delta_F_per_hr| > 15.0 F/hr`.

### Solar condition classification

When an attic temperature sensor is available, the solar condition is classified from the attic-outdoor temperature delta:

| Condition | Criterion |
|-----------|-----------|
| **Sunny** | `T_attic - T_outdoor > 10.0 F` |
| **Cloudy** | `7.0 F < T_attic - T_outdoor <= 10.0 F` |
| **Night** | `T_attic - T_outdoor <= 7.0 F` |

Without an attic sensor, observations are stored in aggregate bins (no solar differentiation).

### Trendline generation

For each `(mode, solar_condition)` combination with enough data, a linear trendline is computed via least-squares regression across outdoor temperature bins:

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

Expected outdoor ranges per mode: cooling 65-100F, heating 0-55F, aux heat 0-35F, passive drift 20-90F.

Overall confidence is the minimum across modes with at least 30 observations. Modes with fewer observations are excluded -- this prevents seasonal modes (e.g., aux heat in spring) from dragging confidence to 0%.

Two values are derived from that minimum:

| Value | Used for | Behavior |
|-------|----------|----------|
| **Raw** | Activation tier and every other control decision | Follows the measurement exactly, up and down |
| **Displayed** | `Profiler Confidence` sensor, dashboard, log lines | High-water mark, clamped so it can never exceed raw by more than 10 percentage points |

The split exists so the displayed number stays calm while the optimizer stays honest. A high-water mark alone would let a stale score keep the optimizer aggressive after a season change, an HVAC repair, insulation work, or a partial model reset; clamping the mark to a bounded lead means the display tracks real regressions instead of ratcheting forever.

### History bootstrap

On first startup, the profiler replays up to 10 days of thermostat and weather history from Home Assistant's recorder. Each historical interval is processed identically to live data, including solar condition classification (computed from historical attic temperature or sun elevation). This allows the profiler to reach initial confidence within hours rather than weeks.

---

## Thermal Characterisation

> **Note:** This is a coarse diagnostic derived from measured data, not a model that drives scheduling. The performance profiler (above) does that.

Three numbers describe the building well enough for the planner's purposes, and each one is separately observable from data the profiler already collects.

Treating the house as a single node, passive drift with the HVAC off is

```
dT_in/dt = k * (T_out - T_in)
```

so the slope of the measured passive-drift trendline against outdoor temperature *is* `k`, and the time constant is its reciprocal:

```
tau = 1 / k
UA  = C * k
```

`C` (thermal mass) is seeded from conditioned floor area at 0.6 BTU/°F per square foot rather than estimated. A live estimate was never identifiable, and the only thing it feeds -- converting appliance BTU into degrees per hour -- is insensitive to the error a seed carries.

The house is not really one node; the maintainer's own data fits a two-node model (indoor coupled to both outdoor and attic) noticeably better. The derived figures are labelled as approximations and the `Thermal Time Constant` sensor reports `unmeasured` rather than a number when the profiler has too little passive data, or when the fitted slope falls outside a credible range.

Earlier versions ran a 9-state Extended Kalman Filter here, estimating envelope resistance, two capacitances, an internal coupling, two HVAC capacities, a solar gain and two temperatures. Nine parameters cannot be identified from a single observed temperature: whichever parameter absorbed residual error changed with conditions, so the estimates random-walked rather than converged (R-value went 12.7 to 36.2 to 5.2 across three days on the maintainer's install). It was removed in favour of the above.

### Governing equations

```
C_air  · dT_air/dt  = Q_env + Q_coupling + Q_hvac + Q_solar + Q_internal + Q_boundary + Q_appliances
C_mass · dT_mass/dt = R_int_inv · (T_air - T_mass)
```

Where each heat flow term (in BTU/hr) is:

| Term | Expression | Meaning |
|------|-----------|---------|
| Q_env | `UA · φ · (T_out_eff - T_air)` | Envelope heat flow (conduction + infiltration) |
| Q_coupling | `R_int_inv · (T_mass - T_air)` | Internal coupling between air and thermal mass |
| Q_hvac | See [HVAC model](#hvac-capacity-model) | Heating or cooling output |
| Q_solar | `Q_solar_peak · f_irradiance · sin(elevation) + K_attic · max(0, T_attic - T_out)` | Solar heat gain: direct (windows/walls) + via attic (roof absorption). See [irradiance hierarchy](faq.md#the-irradiance-fraction-hierarchy) |
| Q_internal | `800 + 350 · n_people` BTU/hr | Occupant and appliance base load |
| Q_boundary | `K_attic · min(T_attic - T_out, 0) · ... + K_crawl · (T_crawl - T_air)` | Buffer zone heat transfer (excludes solar-driven attic heat during daytime) |
| Q_appliances | Configured per-appliance BTU/hr | Auxiliary appliance thermal loads |
| Q_aux_resistive | `(W_circuit - W_hp_learned) · 3.412` when aux active and W_circuit > W_hp_learned; else 0 | Resistive strip heat output, derived from circuit power minus learned HP baseline |

**Definitions:**

- `UA = R_inv · A_envelope` — whole-building conductance (per-area conductance × envelope area, BTU/hr/°F)
- `φ = min(4, 1 + 2·n_open_doors + 0.025·v_wind + 0.02·√|T_out_eff - T_air|)` — infiltration multiplier including wind, open doors, and buoyancy-driven stack effect (dimensionless, capped at 4×)
- `T_out_eff = T_out - 3°F` during precipitation (evaporative cooling correction), otherwise `T_out`
- `R_int_inv` — air-to-mass coupling conductance (BTU/hr/°F)
- `K_attic = 50 · (A/2000)`, `K_crawl = 25 · (A/2000)` BTU/hr/°F — boundary zone conductances, scaled by envelope area relative to 2000 ft² baseline
- `Q_solar_peak` — peak solar gain at clear-sky noon (BTU/hr), from the profiler's solar-condition bins

### HVAC capacity model

HVAC output depends on operating mode and degrades with outdoor temperature:

**Cooling** (Q_hvac is negative, removes heat):

```
Q_hvac = -Q_cool_base · η_cool · η_humidity · η_SHR · η_pressure · η_duct
```

**Heating** (Q_hvac is positive, adds heat):

```
Q_hvac = Q_heat_base · η_heat · η_pressure · η_duct
```

Where the correction factors are:

| Factor | Expression | Condition |
|--------|-----------|-----------|
| η_cool | `max(0.1, 1 - 0.012 · (T_out - 75))` | Capacity loss ~1.2%/°F above 75°F |
| η_heat | `max(0.1, 1 - 0.015 · (75 - T_out))` | Capacity loss ~1.5%/°F below 75°F |
| η_humidity | `max(0.8, 1 - (RH_out - 50) / 500)` | Outdoor humidity > 50% reduces cooling COP |
| η_SHR | `max(0.65, 1 - (RH_in - 50) / 100)` | Indoor humidity > 50%: more latent, less sensible cooling |
| η_pressure | `(P / 1013.25)^0.1` | Altitude/weather pressure correction |
| η_duct | `max(0.5, 1 - 0.003 · |T_attic - T_air|)` | Duct loss when attic temp diverges from conditioned air |

All correction factors default to 1.0 when the corresponding sensor data is unavailable.

### Time integration

The continuous equations are integrated using an exponential decay (matrix exponential) method rather than forward Euler. This is unconditionally stable even at extreme parameter values:

**Air node:**

```
λ_air = UA · φ + R_int_inv + K_boundary
α = λ_air · C_inv · Δt

If α > 0:
  T_eq = (sum of all forcing terms) / λ_air
  T_air(t+Δt) = T_air(t) · e^(-α) + T_eq · (1 - e^(-α))
```

**Mass node:**

```
β = R_int_inv · C_mass_inv · Δt
T_mass(t+Δt) = T_mass(t) · e^(-β) + T_air(t) · (1 - e^(-β))
```

This exponential integration avoids the oscillation problems that forward Euler exhibits when `λ·Δt` approaches 2, which can happen with large conductance values or long time steps.

### Thermodynamic validity

Every physical model component has been reviewed against building science standards and literature. The table below summarizes the assessment:

| Component | Verdict | Reference / Notes |
|-----------|---------|-------------------|
| Two-node RC model | **Correct** | ISO 13786 validated; 2R2C is the standard approach for residential thermal simulation |
| COP degradation (η_cool, η_heat) | **Approximately correct** | Slopes match AHRI 210/240 test data for single-speed units; variable-capacity heat pumps degrade more gently (~0.008-0.012/°F vs the modeled 0.015) |
| Solar gain geometry | **Correct** | `sin(elevation)` is the geometrically correct factor for direct-beam irradiance on a horizontal surface; diffuse radiation (~10-20% of total) is omitted but absorbed into the learned `Q_solar_peak` parameter |
| Infiltration model | **Correct** | Wind coefficient (2.5%/mph) is within ASHRAE Fundamentals Ch. 26 range for residential; stack effect (buoyancy-driven leakage ∝ √ΔT) is included per ASHRAE guidance; infiltration capped at 4× to prevent parameter corruption |
| Internal heat gain | **Correct** | 350 BTU/hr per occupant matches ASHRAE 90.1; 800 BTU/hr appliance base load is within the residential range documented in IECC |
| Boundary zone conductance | **Approximately correct** | K_attic=50 BTU/hr/°F corresponds to ~2000 ft² ceiling at R-30 insulation; scales with configured home area to generalize across home sizes |
| Exponential integration | **Correct** | Analytical solution to the first-order linear ODE; unconditionally stable for any time step and parameter values |
| Linearized LP optimizer | **Deprecated** | Superseded by profiler-driven heuristic optimizer in v0.2.0 |
| Duty cycle model | **Correct for energy** | Time-integral of heat input (∫Q·dt) is identical whether delivered as pulsed on/off or continuous partial capacity over 1-hour bins |
| Counterfactual simulator | **Excellent** | Uses profiler's measured performance data with dual-setpoint thermostat model -- essential for honest savings attribution |

**Known limitations:**

- **Single-zone assumption** — the model treats the home as one air volume. Multi-zone or multi-story homes with significant temperature stratification are not fully captured.
- **No explicit latent heat** — humidity effects on cooling capacity are modeled via sensible heat ratio (SHR) correction, but the model does not track absolute humidity or enthalpy.
- **Linear COP degradation** — real heat pump performance curves are slightly concave, especially near defrost thresholds (30-40°F). The profiler measures net rates per outdoor-temperature bin and so sidesteps this for scheduling; it still affects the modeled energy attribution.
- **No auto mode-switching** -- the optimizer assumes a single HVAC mode (heat or cool) per optimization horizon. Per-hour balance point suppression prevents unnecessary heating when the house is warming passively (and vice versa), but shoulder season days requiring both modes within 24 hours may still need manual intervention.

---

## Coefficient Calibrator

> **Inactive as of the EKF removal.** The calibrator was built to tune coefficients that the Extended Kalman Filter consumed. With the filter gone, nothing feeds it innovations and nothing reads its multipliers. The code and its persisted state are retained because the same machinery could be repointed at profiler residuals, which is a genuinely useful thing to do, but it is not currently doing anything. This section describes the original design.

~10 hardcoded physics coefficients vary significantly between homes. Without adaptation, whichever learned parameter is most flexible absorbs all coefficient errors, producing systematic prediction bias under novel conditions.

The coefficient calibrator was a slow outer loop running on a different timescale from the fast filter. The filter ran every 5 minutes and never knew the calibrator existed; the calibrator ran daily, analyzed conditioned innovations, and adjusted the coefficients the filter consumed — architecturally identical to how weather data flows in.

### Two-timescale architecture

```
Fast EKF (5-min) → conditioned innovations → Slow Calibrator (daily)
                                                   ↓
                                           CoefficientStore multipliers
                                                   ↓
                                           Fast EKF reads calibrated values
```

The calibrator never touched the filter's internal state vector, covariance, or process noise. It adjusted the *environment* the filter operated in. The timescale separation (daily vs. 5-minute) kept the two layers from fighting each other.

### Sensitivity-weighted ridge regression

Each conditioned innovation record includes the full thermal load context: wind speed, attic temperature, occupancy count, HVAC mode, outdoor temperature, etc. The coefficient sensitivity `s_k(t)` = ∂T_air_pred/∂θ_k is computed analytically:

| Coefficient | Sensitivity |
|---|---|
| Wind infiltration | `s = UA · v_wind · (T_out_eff − T_air) · Δt` |
| Attic conductance | `s = A_scale · (T_attic − T_air) · Δt` |
| COP cooling | `s = −Q_cool · (T_out − T_ref) / (1 − α·ΔT) · Δt` |
| COP heating | `s = Q_heat · (T_ref − T_out) / (1 − α·ΔT) · Δt` |
| Internal base gain | `s = Δt` |
| Per-person gain | `s = n_people · Δt` |

The daily calibrator builds the sensitivity matrix J (N × K) and solves:

```
δ = (JᵀJ + λI)⁻¹ Jᵀe
```

where `e` is the innovation vector and `λ` is a regularization parameter (default 1.0) that biases toward no change when data is ambiguous. This is standard ridge regression, solvable in microseconds.

Corrections are applied as bounded multiplicative updates with EMA smoothing:

```
multiplier_new = β · multiplier_old + (1 − β) · (multiplier_old + α · clamp(δ_k, ±0.20))
```

### Calibratable coefficients

| Tier | Coefficient | Default | Observable when |
|---|---|---|---|
| 1 | Wind infiltration | 0.025/mph | Windy vs. calm periods |
| 1 | Attic conductance | 50 BTU/hr/°F | Attic sensor present |
| 1 | Crawlspace conductance | 25 BTU/hr/°F | Crawlspace sensor present |
| 1 | Internal gain (base) | 800 BTU/hr | Empty house, HVAC off |
| 1 | COP cooling slope | 0.012/°F | Cooling at various outdoor temps |
| 1 | COP heating slope | 0.015/°F | Heating at various outdoor temps |
| 2 | Stack effect | 0.02/√°F | Calm cold nights |
| 2 | Per-person heat gain | 350 BTU/hr | Occupancy transitions |
| 2 | Precipitation offset | 3.0°F | Rainy periods |

Tier 1 coefficients are calibrated via the general regression. Tier 2 coefficients are calibrated opportunistically when data permits.

### Natural experiment detection

The calibrator scans for windows where confounders are minimized:

| Experiment | Conditions | Isolates |
|---|---|---|
| Pure envelope | Night, HVAC off, empty house, calm, dry | Envelope baseline |
| Wind isolation | Same as above but wind > 8 mph | Wind infiltration |
| Occupancy isolation | Night, HVAC off, 0 vs. 2+ people | Internal heat gain |
| COP curve | Active HVAC at varied outdoor temps | COP degradation slopes |

### Safeguards

- **Rate limiting**: Max 20% change per day per coefficient
- **Hard bounds**: Multipliers clamped to [0.2, 5.0] (20%–500% of default)
- **Regularization**: Ridge λ=1.0 biases toward no change
- **EMA smoothing**: β=0.8 dampens oscillation
- **Cold-start holdoff**: No calibration until 72 hours of data; natural experiments require 7 days
- **Dry-run by default**: Ships in observe-only mode — logs proposed adjustments to diagnostic sensors without applying them

---

## Aux Heat Learner

When a heat pump switches to auxiliary or emergency heat, the circuit draws 2–3× more power as resistive heating strips engage alongside (or instead of) the compressor. If this extra heat is not accounted for, a cold snap that ran the strips reads as a heat pump that suddenly got stronger, poisoning the learned heating capacity.

**Detection methods** -- The integration detects aux heat using the first available source (in priority order):

1. **Override entity** -- A binary_sensor or input_boolean you create (Options > Equipment > Aux heat override)
2. **Supply duct temperature** -- A temperature sensor in your ductwork (Options > Equipment > Supply duct temperature sensor). The integration computes the derivative internally and detects aux heat when: supply air exceeds 110F, or exceeds 100F with a rise rate above 3F/min. Heat pump supply air is typically 90-105F; resistive strips produce 120-140F. This replaces the need for manual HA derivative + template binary_sensor setup
3. **Thermostat hvac_action** -- `aux_heating` or `emergency_heating` reported by the climate entity
4. **Thermostat attribute** -- Some thermostats expose an `aux_heat` attribute

The `AuxHeatLearner` solves this by learning two quantities adaptively:

### 1. Heat pump baseline watts

During every 5-minute coordinator interval where the HVAC is running in heating mode and aux heat is **not** active, the measured circuit power is used to update an Exponential Moving Average:

```
On first non-aux heating sample:
    W_hp = W_circuit          (cold-start seed)

On subsequent samples:
    W_hp = α_hp · W_circuit + (1 − α_hp) · W_hp
```

Where:
- `W_hp` — learned heat pump baseline power draw (watts)
- `W_circuit` — measured HVAC circuit power at this interval (watts)
- `α_hp = 0.05` — slow decay (adapts over ~20 samples; 1 − (1 − 0.05)^20 ≈ 64% weight on recent 20 observations)
- Default before learning: `W_hp = 3,500 W` (flat default) — or `tons × 850 W` / `(tons × 12,000) / SEER` when system specs are provided
- Considered "learned" once ≥ 12 non-aux heating samples have been observed

The slow EMA is intentional. A fast EMA would let a single cold-snap reading corrupt the estimate; a slow one smooths out compressor surge at startup and partial-capacity operation.

### 2. Resistive strip BTU output

When aux heat is active and circuit power is available:

```
Q_aux_resistive = (W_circuit − W_hp) · 3.412    [BTU/hr]
                  (clamped to ≥ 0)
```

The `3.412` factor converts watts to BTU/hr (1 W = 3.412 BTU/hr). This works because resistive heating is 100% efficient — every watt above the heat pump's baseline goes directly to heat output.

When **no power sensor is configured** but the user has declared `aux_heat_type = electric_strip` and provided `aux_heat_kw`, that capacity is used directly as a fixed prior:

```
Q_aux_resistive = aux_heat_kw × 3,412    [BTU/hr]
```

This keeps strip heat output from being attributed to the compressor during aux intervals — an important correction for installs without a clamp meter.

This `Q_aux_resistive` value is accounted each interval as a known exogenous load, treated identically to `Q_appliances`: the temperature rose this interval because of a known resistive load of X BTU/hr, so the interval is attributed to the strips rather than to the compressor or the envelope.

### 3. Aux activation threshold learning

Separately from the BTU accounting, the learner also tracks **when** aux heat activates to predict future occurrences. On each aux heat rising edge, it records an `AuxHeatEvent` with the effective outdoor temperature (wind-chill adjusted), outdoor humidity, setpoint delta, and how long the heat pump ran alone before aux kicked in.

The activation threshold is updated as an EMA over recorded effective outdoor temperatures:

```
On first event:
    T_threshold = T_eff_outdoor       (seed)

On subsequent events:
    T_threshold = α_aux · T_eff_outdoor + (1 − α_aux) · T_threshold
```

Where:
- `T_threshold` — learned effective outdoor temp below which aux heat is likely (°F)
- `α_aux = 0.2` — faster decay (adapts over ~10 events)
- Default before learning: `T_threshold = 25°F` (conservative; below freezing)
- Considered "learned" once ≥ 3 events have been observed

### 4. Savings accounting and the counterfactual gap

The savings tracker uses `W_hp` (learned baseline) to compute actual aux kWh:

```
W_resistive  = W_circuit − W_hp
kWh_aux_actual = W_resistive · (interval_minutes / 60) / 1000
```

The **counterfactual simulator** (baseline model) uses a rough proxy for the baseline's aux consumption:

```
W_resistive_proxy ≈ Q_heat_base · 0.293071      [watts]
```

(`0.293071` = 1 BTU/hr / 3.412 W·hr/BTU.) This proxy assumes the baseline would have run the same capacity in full-resistive mode, which is a known approximation. Actual "avoided aux kWh" in the savings decomposition is therefore an estimate. Metered energy (what the house actually drew) is measured, and the headline savings figure uses that rather than this decomposition.

---

### Counterfactual digital twin

The counterfactual simulator runs a parallel "shadow house" using the profiler's measured performance data. It uses a dual-setpoint thermostat model matching how real thermostats operate:

```
if T_virtual > setpoint_high + deadband: mode = cooling, apply profiler cool delta
if T_virtual < setpoint_low  - deadband: mode = heating, apply profiler heat delta
else:                                    mode = idle, apply profiler passive drift
```

Baseline setpoints are derived from the user's comfort configuration and current occupancy mode (home/away/sleep). Passive drift uses the profiler's solar-condition-aware `resist` trendlines, so the counterfactual correctly distinguishes sunny vs cloudy days.

Savings = baseline runtime - optimized runtime, computed using the same profiler model and actual weather conditions.

### COP and power estimation

Electrical power draw at each hour:

```
Power_W = (capacity_BTU / COP) · 0.293071

COP_cool = max(1.0, 3.5 · (1 - 0.012 · (T_out - 75)))
COP_heat = max(1.0, 3.0 · (1 - 0.015 · (75 - T_out)))
```

Energy and cost for each hour:
```
kWh[t] = u[t] · Power_W[t] / 1000
cost[t] = kWh[t] · electricity_rate[t]
CO₂[t] = kWh[t] · carbon_intensity[t]
```
