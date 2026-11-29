# Troubleshooting and FAQ

[Back to the README](../README.md)

## Troubleshooting

| Problem | Likely cause | Fix |
|---------|-------------|-----|
| Savings show 0 kWh | Savings tier still in learning/projected phase | Wait for profiler confidence to build; check Learning Progress sensor |
| Profiler confidence not advancing | Not enough weather variety or HVAC cycling | Needs varied outdoor temperatures and HVAC runtime; history bootstrap accelerates this |
| Model confidence stuck at 0% | Profiler has not yet seen enough varied weather | Check that recorder history is available and that the outdoor temperature sensor is reporting; confidence grows fastest across a range of outdoor temperatures |
| Setpoint not changing | Optimizer paused or switch off | Check the Optimizer Enabled switch and Current Phase sensor |
| "Safe mode entered" event | Forecast data stale (>6 hours) | Verify weather entity is updating; check Source Health sensor |
| Override detected repeatedly | Manual thermostat adjustments | Increase `override_grace_period_hours` in Behavior options |
| Dashboard not appearing | Panel registration failed | Restart Home Assistant; check logs for frontend errors |
| Sensors show "unknown" | First update hasn't completed | Wait 5 minutes after restart; check integration logs |
| Thermal time constant reads `unmeasured` | Too few passive-drift observations, or the fitted slope is outside a credible range | Normal early on. Persistent cases usually mean the HVAC rarely turns off, or an open window is being recorded as drift; configure door/window sensors |

## FAQ

### Do I actually need all the optional sensors, occupancy tracking, and appliance configuration?

No — the integration works with just a thermostat and a weather entity. That's a fully functional setup. But each additional data source removes a source of ambiguity that the model would otherwise have to guess at, and the impact varies considerably by category.

**What works fine without extra sensors:**
The performance profiler learns HVAC efficiency from thermostat readings alone and can reach initial confidence within hours via history bootstrap. Savings tracking uses a default 3,500W power estimate multiplied by HVAC runtime. The optimizer runs correctly on weather-only forecasts. Most homes reach meaningful optimization within days on the bare minimum configuration.

**What each category actually buys you:**

| Category | Value if missing | Value when added |
|----------|-----------------|-----------------|
| **Outdoor temp sensor** | Uses weather forecast (~1°F typical error, sometimes 3–5°F on calm nights) | Direct measurement eliminates the forecast bias during critical morning pre-heat/cool windows when forecast error is largest |
| **Outdoor humidity + wind speed** | Wind chill and infiltration corrections default to zero | Improves COP estimation during cold snaps (wind drives more infiltration) and enables wet-bulb corrections for cooling efficiency |
| **HVAC power sensor** | Energy estimates use 3,500W default × runtime | Actual energy accounting within ~5%; enables aux heat BTU learning; catches COP degradation (dirty filter, low refrigerant) as learned capacity drops |
| **Solar irradiance** | Optimizer uses forecast cloud fraction for solar load weighting | Provides real-time measured sky condition for better scheduling on variable-cloud days; improves profiler's solar-condition classification accuracy |
| **Room temp sensors + occupancy** | Single thermostat reading, uniform comfort band | Prevents over-conditioning unoccupied zones; room weighting means the optimizer maintains comfort where people actually are, not at the thermostat location |
| **Calendar / presence** | Comfort band stays constant | Enables pre-conditioning before arrival (you come home to comfort, not the start of a cycle) and relaxed setpoints during long away periods |
| **Auxiliary appliances** | HPWH, dryer, oven loads appear as unexplained temperature anomalies | Profiler bins stay clean; prevents false tactical corrections |
| **Electricity rate / TOU schedule** | Optimizer minimizes runtime only; ignores price variation | Shifts runtime to off-peak hours; rate arbitrage savings can exceed COP-shift savings on aggressive TOU plans |
| **CO₂ intensity sensor** | Carbon accounting uses a flat average | Shifts runtime to genuinely cleaner grid hours; meaningful for solar households with time-varying grid carbon |

**The honest answer on bare-minimum operation:**

A thermostat + weather entity gives you 70-80% of the value at 0% of the sensor complexity. The optimizer will shift runtime to efficient outdoor temperatures, pre-condition the house during mild mornings, and coast through peak hours -- all without any extra setup. The profiler converges within hours to days via history bootstrap, and energy estimates will carry +/-20-30% uncertainty instead of +/-5-10%.

The configuration that consistently moves the needle the most is an **HVAC circuit power sensor** (a clamp meter or smart breaker on the air handler circuit). It unlocks accurate energy accounting, aux heat BTU learning, and a direct signal for detecting equipment degradation. If you're only going to add one thing, that's it.

Occupancy and calendar integration matter most if your household has a consistent and irregular schedule — work-from-home some days, away others. For a home that's always occupied or always on a fixed schedule, a fixed comfort band works nearly as well.

Auxiliary appliances (especially a HPWH) are worth configuring if the appliance runs frequently and has a large thermal impact relative to your home's size. A 4,000 BTU/hr heat extraction from a HPWH in a small, well-insulated house will noticeably contaminate summer observations. In a large, leaky house it may be below the noise floor.

---

### What do attic and crawlspace temperature sensors actually do? Are they worth adding?

These are among the most impactful optional sensors for homes with unconditioned attics or crawlspaces, but they're easy to overlook because they don't appear in "smart home sensor" lists.

**What they do without sensors:**

Without configured sensors, the model omits the boundary heat transfer term entirely — it treats your ceiling and floor as perfect insulators. The derived envelope conductance then absorbs those loads: it reads as a leakier house than you have, because ceiling and floor conduction is being attributed to the walls. The profiler is unaffected -- it measures net rates whatever their cause -- so this is a diagnostic bias rather than a scheduling one, but it matters for homes where attic and floor loads are significant.

**What they do with sensors — two separate effects:**

*1. Boundary heat transfer (both sensors)*

The model applies a fixed conductance for each zone:
- Attic → ceiling: **50 BTU/hr/°F** above or below indoor air temperature
- Crawlspace → floor: **25 BTU/hr/°F**

These constants represent typical insulated assemblies. With a temperature sensor, the actual load becomes:

```
Q_attic   = 50 · (T_attic − T_air)
Q_crawl   = 25 · (T_crawl − T_air)
```

Without a sensor, both terms are zero. With a sensor, this load is accounted separately at every 5-minute interval instead of being folded into the envelope figure.

The difference is largest in summer, when an unventilated attic can reach 130–150°F. On a 95°F day with an indoor temp of 75°F, the unaccounted ceiling load from a 140°F attic is `50 × (140 − 75) = 3,250 BTU/hr` — roughly equivalent to a 1-ton ghost load that the model would otherwise try to explain with other parameters.

*2. Duct efficiency correction (attic sensor only)*

If your supply ducts run through the attic (common in forced-air systems), duct conduction loss scales with how far the attic deviates from indoor air temperature:

```
η_duct = max(0.5, 1 − 0.003 · |T_attic − T_air|)
```

At a 140°F attic with 75°F indoor air: `η_duct = max(0.5, 1 − 0.003 × 65) = 0.805` — the model treats the HVAC system as delivering only 80.5% of its rated capacity due to duct conduction losses. Without the attic sensor, `η_duct` defaults to 1.0 (no correction), so cooling runs longer than the model expects.

**Is it worth adding?**

For homes with a **vented attic and forced-air ducts in that attic**: absolutely yes. The summer duct correction alone can shift `Q_cool_base` estimates by 10–20%. The attic sensor is the single highest-impact sensor for homes built before 1990 with ductwork in the attic (which is the majority of forced-air homes in the US).

For homes with **conditioned attic space, spray-foam roof deck, or radiant/mini-split systems with no attic ducts**: the boundary term still applies, but the duct correction doesn't matter and the load is smaller. Still useful, but lower priority.

For homes with a **vented crawlspace**: the crawlspace sensor matters most in winter when the crawlspace can drop well below outdoor air temperature on calm, clear nights. An uninsulated floor over a 10°F crawlspace in a 70°F house represents `25 × (70 − 10) = 1,500 BTU/hr` of floor loss the model won't see without the sensor.

A cheap zigbee temperature sensor (under $15) placed in the attic and/or crawlspace is likely one of the highest-return-per-dollar hardware additions for this integration.

---

### How does solar gain work, and what do the attic, UV index, and irradiance sensors actually change about it?

Solar gain is now modeled as two components that sum together:

1. **Direct solar gain** (through windows and walls): `Q_solar_peak × f_irradiance × sin(elevation)`
2. **Solar via attic** (roof absorption conducted indoors): `K_attic × max(0, T_attic − T_outdoor)`

#### The irradiance fraction hierarchy
The `f_irradiance` term (0.0–1.0) is computed from the best available data source, checked in this order:

| Priority | Source | Formula | When used |
|----------|--------|---------|-----------|
| 1 | Solar irradiance sensor (W/m²) | `min(1, irradiance / (1000 × sin(elev)))` | Direct pyranometer configured |
| 2 | Solar panel production | Same formula, using `production / (area × efficiency)` as irradiance | Panel specs configured in Solar Panels tab |
| 3 | UV index + cloud cover blend | `0.7 × UV_fraction + 0.3 × (1 − cloud_cover)` | UV index + weather entity available |
| 4 | UV index only | `UV_fraction` alone | UV index available, cloud cover unavailable |
| 5 | Cloud cover only | `1 − cloud_cover` | Weather entity only |
| 6 | Elevation only | `0.6` (reasonable average) | No weather data |

**Why UV index matters:** Cloud cover percentage measures *area coverage*, not *optical depth*. Thin high cirrus at 90% coverage barely attenuates solar radiation — UV index 4.58 has been observed at 90% cloud cover, nearly matching clear-sky levels. UV index directly measures the irradiance reaching the surface, making it a much better proxy.

#### Attic heat decomposition: solar vs weather

When an attic temperature sensor is configured and the sun is above the horizon, the optimizer decomposes attic heat transfer into two components:

- **Solar surplus**: `max(0, T_attic − T_outdoor)` — heat from the sun absorbed by the roof, conducted into the living space. Attributed to Q_solar.
- **Weather boundary**: the remainder — heat exchange driven by the outdoor-indoor temperature differential. Attributed to Q_boundary.

This decomposition means a sunny 85°F day with a 108°F attic is modeled differently from an overcast 85°F day with an 87°F attic. The first has significant solar-driven attic heating (23°F surplus); the second has almost none.

At night (sun below horizon), all attic heat transfer is attributed to Q_boundary as before.

**HVAC duct loss:** For systems with air handlers in unconditioned attics, duct losses caused by solar-heated attic air are tracked separately via the `duct_loss_solar_fraction` attribute. This is diagnostic — it does not change duct loss calculations, but shows what percentage of duct losses are solar-driven.

#### Solar panel-derived irradiance

If you have solar panels but no dedicated irradiance sensor, the optimizer can derive irradiance from your panel production data. In the **Solar Panels** configuration tab, enter:

- Total panel surface area (or per-panel area × number of panels)
- Panel efficiency coefficient (typically 0.18–0.22 for modern residential panels)

The optimizer computes: `irradiance_W_m² = production_watts / (panel_area_m² × efficiency)`

This derived irradiance feeds into the same hierarchy as a direct sensor reading (priority 2).

#### Sensor impact summary

| Configuration | Q_solar accuracy | Solar parameter convergence | Sensor attributes exposed |
|---|---|---|---|
| No optional sensors | Cloud cover only (f_irradiance = 1 − cloud%) | Slowest — `solar_gain_btu` entangled with attic heat | `irradiance_source: cloud` |
| UV index only | UV+cloud blend (much smoother) | Moderate | `irradiance_source: uv_blend` |
| Attic sensor only | Cloud cover, but attic solar properly separated | Faster — clean window/wall signal | `solar_via_attic_btu`, `attic_solar_portion_btu` |
| UV + attic | Best blend + proper decomposition | Fastest convergence | Full solar breakdown |
| Irradiance/panels + attic | Direct measurement + decomposition | Best possible | `irradiance_source: sensor` or `panel_derived` |

---

### The model uses estimates for solar gain, wind infiltration, occupancy heat, and boundary zone conductance. How accurate are these for my specific house?

The thermal model relies on about a dozen physics coefficients — wind infiltration per mph, attic ceiling conductance, COP degradation slope, heat per occupant, etc. — that are initialized to textbook averages from ASHRAE and building science literature. These are reasonable starting points, but every home is different.

**Why the defaults vary per home:**

Your home's wind exposure depends on orientation, tree coverage, and air sealing quality. A well-sealed new-build might see 10× less infiltration per mph than a drafty 1960s ranch. Attic conductance depends on your actual insulation R-value and attic ventilation — a spray-foamed attic at R-49 conducts far less heat than a blown fiberglass attic at R-13. COP degradation slopes are equipment-specific: a variable-speed heat pump degrades more gently than a fixed-speed unit. Even "350 BTU/hr per occupant" is an average — it varies with activity level and body mass.

**What happens without adaptation:**

The profiler sidesteps this problem entirely -- it measures what happens empirically without trying to model the underlying physics. The derived envelope conductance, by contrast, absorbs whatever these coefficients get wrong, which makes it an *effective* value rather than a physical one -- fine as a coarse diagnostic, not a number to quote.

**How the coefficient calibrator fixes this:**

A daily calibration pass analyzes the past 24–72 hours of prediction errors (innovations), tagged with environmental context — wind speed, attic temperature, occupancy count, HVAC mode, outdoor temperature. Using sensitivity-weighted ridge regression, it identifies which coefficients are biased for your home and computes bounded correction multipliers.

If the model consistently over-predicts heat loss on windy days, the wind infiltration coefficient is adjusted downward. If nighttime prediction error correlates with attic temperature, the attic conductance is adjusted. If the HVAC capacity prediction is systematically wrong at extreme outdoor temperatures, the COP degradation slopes are tuned.

The calibrator also detects "natural experiments" — periods where confounders are minimized and a single effect dominates. A calm, clear night with nobody home and HVAC off isolates the pure building envelope. A windy night compared to that baseline isolates wind infiltration. These high-confidence windows provide supplementary calibration when they occur.

**Safeguards:**

- Corrections are rate-limited to 20% per day per coefficient and smoothed with an exponential moving average
- All multipliers are bounded to 20%–500% of the textbook default (no physically nonsensical values)
- Ridge regularization biases the regression toward "no change" when data is ambiguous
- The calibrator ships in observe-only mode by default — it logs what it *would* adjust to diagnostic sensors, but doesn't apply changes until you explicitly enable it

---

### Why does the optimizer only update every 5 minutes? My thermostat changes state faster than that.

Two separate mechanisms handle fast vs. slow events.

**Fast (instant):** The watchdog listens to `state_changed` events from the thermostat directly. HVAC mode changes (heat→cool), manual setpoint overrides, and thermostat unavailability are all caught the moment they happen and trigger an immediate re-optimization if needed.

**Slow (5-minute poll):** The tactical controller, savings accounting, and profiler all run on the 5-minute tick. This is intentional — building thermal dynamics operate on hourly time constants, so indoor air temperature typically moves only 0.1–0.3°F per 5-minute interval. Sampling faster would give you multiple nearly-identical readings per real observation, which adds noise without adding information. Ecobee reports at 5-minute resolution in any case, and at that granularity the per-step temperature deltas are close to quantization noise; the profiler window-averages for exactly this reason.

In practice, the weather forecast (hourly), electricity rates (hourly), and most outdoor sensors (1–5 minute reporting intervals) don't change faster than the coordinator polls anyway — so there's no faster signal to capture for the learning and control path.

---

### How fast does the optimizer learn? Other "smart" thermostats learn in a few days.

Most smart thermostats learn a *schedule* -- when you typically adjust the temperature, and what setpoints you prefer. That can be inferred from a few days of usage.

This integration takes a different approach: the **performance profiler** learns your HVAC system's actual efficiency at different outdoor temperatures by recording observed temperature change rates. It doesn't need to model the physics of why -- it just measures what happens. This is much faster: history bootstrap can replay up to 10 days of recorder data through the profiler on first setup, often reaching initial confidence within hours.

The coarse thermal characterisation (time constant, envelope conductance) sharpens over a longer window, since it needs passive-drift observations across a range of outdoor temperatures. It is a diagnostic; scheduling does not wait for it.

---

### I entered my system specs (tonnage, square footage, aux heat). How much does that actually help?

With the profiler-primary architecture, system specs matter less for initial optimization timeline -- the profiler reaches confidence from observed thermostat data and history bootstrap, regardless of whether you provide specs. But specs still help in two areas:

**Energy accounting from day one:** Tonnage combined with SEER derives rated power draw (`W_rated = tons x 12,000 / SEER`), which gives accurate energy and cost estimates immediately rather than relying on the 3,500W flat default. This is the most visible benefit.

**What the specs are used for:**

| What you provide | Parameter seeded | Starting uncertainty | Without it |
|---|---|---|---|
| Tonnage | Q_cool, Q_heat | +/-10% of rated capacity | +/-316% (essentially unconstrained) |
| Home sq ft | C_air (thermal mass) | +/-30% | Wide open |

The profiler does not need any of this -- it measures performance directly. The specs improve energy accounting and seed the thermal-mass figure.

**Aux heat type and capacity** remains the most impactful spec. Without a circuit power sensor there is no way to separate strip heat from compressor heat, so a cold snap that ran the strips reads as a heat pump that suddenly got stronger. Declaring `electric_strip` with the strip's kW rating keeps that runtime attributed correctly.

---

### Can the optimizer push my home's temperature outside my comfort range?

No. The comfort range and safety limits you configure are hard constraints, not targets. The optimizer works *within* the comfort band -- shifting *when* it runs and how far toward one end of the band it pre-conditions -- but it will never set a temperature outside that range. Safety limits (e.g., 50F min, 85F max) are enforced as absolute guardrails that take priority over the schedule under all conditions, including safe mode.

---

### Why do the savings numbers change over time, or sometimes go down?

Savings are measured against a *counterfactual baseline* -- what your old thermostat routine would have done that same day, simulated using the profiler's measured performance data. The baseline and profiler are still being refined during the first week or two.

Three things cause reported savings to change:

1. **Profiler coverage** -- As the profiler accumulates observations across more outdoor temperatures and solar conditions, its performance predictions become more accurate, which improves counterfactual accuracy.
2. **Optimizer confidence** -- When profiler confidence is low, the optimizer is conservative (it doesn't pre-condition as aggressively), so actual savings are smaller. As confidence grows, the optimizer takes better advantage of efficient hours and real savings improve.
3. **Seasonal variation** -- A cold March looks nothing like a mild November to the counterfactual. The optimizer's advantage is largest when there's a meaningful spread between efficient and inefficient hours (big daily temperature swings, variable grid prices). Mild, stable weather naturally produces smaller savings.

The `Savings Accuracy Tier` sensor tells you how much to trust the current numbers. During `learning` and `estimated` tiers, treat the figures as directional, not precise.

---

### Why do daily savings show small values while cumulative totals stay at zero?

During the early learning period, you may notice `Energy Saved Today`, `Cost Saved Today`, and `CO2 Avoided Today` reporting small, noisy values each day -- but `Energy Saved Cumulative`, `Cost Saved Cumulative`, and `CO2 Avoided Cumulative` remain stuck at zero. This is intentional.

**Daily sensors** record hourly savings regardless of the current accuracy tier. Before the baseline template is built, they use a ratio-based fallback (estimated baseline-to-actual multiplier) that produces rough numbers. These are diagnostic — they show the savings tracker is running, but the values aren't reliable because the optimizer isn't actually controlling the thermostat yet. The daily totals reset at local midnight each day, so nothing accumulates.

**Cumulative sensors** are gated by the accuracy tier. While the tier is `learning` or `projected`, cumulative totals are intentionally blocked from accumulating. This prevents phantom savings (from the noisy ratio fallback) from inflating your all-time numbers before the optimizer has earned them. When the tier eventually upgrades to `estimated` (after baseline capture completes on Day 7+), any previously recorded phantom data is explicitly reset to zero — and from that point forward, savings are accumulated using the counterfactual simulator rather than the ratio fallback.

**In short:** the daily sensors are "best effort" diagnostics during learning. The cumulative sensors wait until the integration can actually measure savings it caused. If you see daily numbers but zero cumulative totals, the system is working correctly — it's just being honest about what it knows.

---

### What happens when weather data goes stale or Home Assistant loses internet?

The integration enters **safe mode** when the weather forecast is more than 6 hours old. In safe mode:

- The strategic optimizer stops making setpoint changes
- The thermostat holds its last setpoint
- A `heatpump_optimizer_safe_mode_entered` event fires for your automations
- The `Source Health` sensor shows degraded status

When fresh weather data returns, safe mode exits automatically and a re-optimization runs. The tactical controller and the profiler continue operating normally during safe mode since they only need the thermostat and temperature sensors, not the forecast.

---

### My utility bill shows more HVAC energy than the integration reports. Why?

A few possible reasons:

- **No power sensor configured** — Without an HVAC circuit power sensor, the integration estimates energy from a default wattage (3,500W) multiplied by runtime. If your actual heat pump draws more (common with larger equipment or electric resistance backup), the estimate will be low. Adding a clamp meter or smart breaker sensor fixes this.
- **Aux/emergency heat** — Before the `AuxHeatLearner` has enough samples (12+ non-aux heating intervals), it uses the same 3,500W default for the baseline. If your system runs aux heat frequently, the first week or two of energy estimates will undercount. Once learned, strip wattage is derived from the actual circuit power delta.
- **Other HVAC loads** — The integration only tracks your primary heat pump circuit. Electric air handlers, supplemental duct heaters, or separate zone controllers on different circuits won't be counted.
- **Standby draw** — Some power sensors report standby draw from the air handler even when the compressor is off. The integration uses the thermostat's `hvac_action` to gate power accounting, so standby may not be included in its figures but would still appear on your utility bill.

---

### Why does model confidence sometimes drop after being high?

**Profiler confidence** can decrease when outdoor conditions shift to temperature ranges the profiler hasn't observed yet. For example, the first warm week of spring may push outdoor temps above the profiler's cooling data range and confidence drops until observations fill in the new bins. This is expected and resolves as the profiler accumulates data in the new conditions.

The displayed number is smoothed: it rises with the measurement immediately, but a dip has to exceed about 10 points before the display follows it down. The optimizer always reacts to the raw value, so it can pull back to conservative behavior before the dashboard number visibly changes.

Confidence can also fall after seasonal transitions or equipment changes (new filter, refrigerant recharge), because the profiler's coverage of the conditions it is now operating in is genuinely thinner than it was. That is the behaviour you want: the displayed value is smoothed, but control reads the raw number and becomes more conservative.

---

### Does the optimizer start working right away?

Yes. The profiler can reach initial confidence within hours via history bootstrap, and conservative optimization can begin as soon as the profiler has enough coverage for the current HVAC mode. There is no mandatory waiting period before the optimizer starts controlling setpoints.

**Baseline capture** still runs in the background to build a picture of your normal thermostat routine for savings comparisons. This takes 7 days to cover a full week (including weekend patterns). During that time, the optimizer is already active -- you just won't see accurate savings numbers until the baseline completes and the counterfactual simulator has a reference to compare against.

---

### I have a Beestat temperature profile. Why can't I import it to speed things up?

Earlier versions of this integration supported importing a [Beestat](https://beestat.io/) temperature profile to seed the thermal model. This was removed because Beestat profiles actually *hurt* model accuracy.

A Beestat profile measures one thing: how fast your indoor temperature changes at each outdoor temperature, broken out by HVAC mode. But those measurements **lump together every heat source and loss mechanism into a single number**. When your house cools at 0.5°F/hr with the HVAC off on a 40°F day, that rate reflects:

- Heat loss through the building envelope (walls, windows, attic)
- Solar radiation warming the house through south-facing windows
- Body heat from occupants
- Appliance waste heat (cooking, dryers, electronics)
- Wind-driven infiltration varying hour to hour
- Thermal mass buffering temperature swings

Beestat's figures already have solar gain baked into them: an R-value that includes it, a heating capacity inflated by solar assistance, a cooling capacity deflated by solar opposition. The profiler avoids the problem by binning observations by solar condition (sunny, cloudy, night) and keeping them separate, rather than fitting one number that averages across all three.

The current approach -- the performance profiler with solar-aware 2D binning -- avoids this problem entirely by measuring performance under specific conditions (outdoor temp + solar condition) rather than trying to decompose the underlying physics. Combined with history bootstrap (which replays your Home Assistant recorder data through the profiler on first startup), the integration typically reaches meaningful confidence within hours to days without any external profile.

---

### Does it work with multi-zone systems or mini-splits?

One integration instance manages one climate entity. For multi-zone systems, the supported approaches are:

- **Single main zone** -- Configure only the primary zone's climate entity; configure the other zones as auxiliary appliances if they affect the conditioned space's temperature.
- **Multiple instances** -- Install separate integration instances for each zone (each with its own config entry). They operate independently but are unaware of each other -- in overlapping spaces, one instance's pre-conditioning will affect the other's model learning.
- **Mini-splits** -- Work well if the unit is exposed as a standard `climate` entity in Home Assistant. Mini-split zones with separate outdoor units are the best-supported multizone configuration since each zone's efficiency is independent. Units that only expose fan/swing controls without temperature feedback won't produce useful learning data.

---

### My thermostat is an Ecobee or Nest with satellite sensors. Is learning corrupted by temperature blending?

Smart thermostats like Ecobee and Nest sell satellite sensors partly on the promise of comfort where you actually are, not just where the thermostat is. When you're in bed at night and the bedroom sensor is warmer than the living room thermostat, the thermostat's firmware quietly blends its reported temperature upward — toward the occupied room. This is a deliberate comfort feature, and it works well for that purpose: the thermostat calls for heat sooner because it "feels" colder than the main sensor actually reads.

The problem is that this blending is invisible to any software reading the thermostat. From this integration's perspective, the thermostat simply reports a temperature that's 2–5°F warmer than the actual air near it — slowly, over several hours, with no flag or warning. That corrupts the thermal model: if the thermostat says it's warmer overnight than it actually is, the model infers that your home holds heat unusually well, and adjusts its learned building parameters accordingly. The effect compounds over days.

**If you suspect this is happening**, the `Cross-Sensor Temp Spread` diagnostic sensor is the best first check. Add one or more additional room temperature sensors, then watch the spread between those and your thermostat overnight. A sustained divergence of 2–5°F during sleeping hours that collapses in the morning is the signature pattern.

Adding room sensors is the main fix: the model then learns from the average of every indoor sensor, so the thermostat's blended reading is one voice among several. Its occasional jumps barely move the average, and the long-run difference between the thermostat and the average is tracked separately so setpoints keep their meaning.

**To go further**, go to **Configure → Indoor Temp Blending** and choose a mode that takes the thermostat out of the average when blending is likely:

- **Occupancy-Based** — Uses the thermostat's own occupancy sensor. When the thermostat's area is unoccupied but people are home, the thermostat reading is excluded and the integration relies on your other room sensors. This is the most precise option for Ecobee/Nest users because it directly detects the condition that triggers blending.

- **Time Schedule** — Excludes the thermostat reading during a configured window (e.g., 10pm–8am). No extra hardware required. Works well for households with a regular sleep schedule; less useful if your schedule varies.

- **Multi-Sensor Median** — Requires at least 3 indoor sensors. All sensors (including the thermostat) are pooled; any that deviate too far from the median are excluded. This handles thermostat blending, sensors cooled by nearby appliances, and kitchen sensors spiking during cooking — all by the same mechanism. The most hardware-intensive option but the most automatic.

> **Note for gas/propane stove users:** A kitchen sensor near the stove will read high during cooking and get excluded in median mode — just like a blending thermostat would. This is intentional. The model won't see the local spike as "the house is warm," and the stove's heat will propagate to other sensors naturally over time.
