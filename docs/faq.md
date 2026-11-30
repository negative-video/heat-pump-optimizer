# Troubleshooting and FAQ

[Back to the README](../README.md)

## Troubleshooting

| Problem | Likely cause | Fix |
|---------|-------------|-----|
| Savings figures are empty | The twin is still warming up, or its accuracy grade is poor | Check the `twin_grade` and `twin_days` attributes of **Learning progress**. The twin needs about a month of days; see [why it can be empty](#why-is-optimizer-savings-30-days-empty-or-based-on-the-plan) |
| Money figures are empty | No electricity rate | Set a rate entity or a flat rate under **Energy, price & carbon** |
| CO₂ figures are empty | No intensity sensor and no fixed intensity, or the sensor's unit is refused | Set **Fixed grid carbon intensity**, or use a sensor in g/kWh, kg/kWh, lb/MWh or t/MWh. See [Carbon intensity](configuration.md#carbon-intensity) |
| Profiler confidence not advancing | Not enough weather variety or HVAC cycling | Needs varied outdoor temperatures and HVAC runtime; the history replay speeds this up |
| **Learning progress** stuck near 0% | The profiler has not yet seen enough varied weather | Check that recorder history is available and that the outdoor temperature is reporting; confidence grows fastest across a range of outdoor temperatures |
| Setpoint not changing | Control off, paused, overridden, or still learning | Check the **Control** switch and the **Status** entity |
| "Safe mode entered" event | Forecast data stale (over 6 hours) | Check that the weather entity is updating. The `forecast_age_minutes` attribute of **Forecast error (average)** shows how old the forecast is |
| Override detected repeatedly | Manual thermostat adjustments | Increase the override grace period under **Advanced settings → Optimizer behavior** |
| Dashboard not appearing | Panel registration failed | Restart Home Assistant; check logs for frontend errors |
| Entities show "unknown" | The first update hasn't completed | Wait 5 minutes after restart; check the integration's logs |
| **Thermal time constant** is unknown | Too few passive-drift observations, or the fitted slope is outside a credible range (its `source` attribute says `unmeasured`) | Normal early on. Persistent cases usually mean the HVAC rarely turns off, or an open window is being recorded as drift |
| The meter check disagrees with the twin | See [below](#the-meter-check-disagrees-with-the-twin-which-is-right) | |

## FAQ

### Do I actually need all the optional sensors, occupancy tracking, and appliance configuration?

No. The integration works with just a thermostat and a weather entity, and that is a fully functional setup. Each additional data source removes something the model would otherwise have to guess at, and how much that matters varies a lot.

**What works without extra sensors:**
The performance profiler learns from thermostat readings alone and can reach initial confidence within hours via the history replay. The forecast, the House and Energy tabs and the twin all work. Energy is runtime times rated watts: 3,500 W unless you give tonnage, SEER or measured watts.

**What each one buys you:**

| Category | Without it | With it |
|----------|------------|---------|
| **Outdoor temperature sensor** | The weather forecast's outdoor temperature | A measured value for learning, the twin and the current hour of the forecast |
| **HVAC power sensor** | Energy from rated watts × runtime | Metered energy everywhere; the twin uses your measured watts; strip heat energy comes from the learned heat pump draw; the meter check works on real kWh |
| **Room temperature sensors** | The models learn from the thermostat's reading | The models learn from the house average (H); the thermostat's quirks become the offset (b). See [Room sensors](../README.md#room-sensors) |
| **Room occupancy (room-aware sensing)** | The feels-like temperature uses the plain room average | The feels-like temperature leans toward occupied rooms. The models never use occupancy weighting |
| **Attic temperature** | Daytime observations are not split into sunny and cloudy | Sunny and cloudy daytime rates are learned separately |
| **Wind speed** | No wind chill | Wind chill on the outdoor temperature that the **Aux heat threshold** learns from |
| **Calendar / presence** | The comfort range stays the same | The range widens when everyone is away, and the house is brought back before the first arrival |
| **Auxiliary appliances** | Their heat is part of the measured drift | Still part of the drift, and two diagnostics show what each appliance is doing |
| **Electricity rate** | No money figures | The twin's figures and the cost of a degree in money, priced hour by hour. The plan does not change |
| **CO₂ intensity (sensor or fixed figure)** | No CO₂ figures | The twin's figures in grams of CO₂, priced hour by hour. The plan does not change |

**The honest answer on bare-minimum operation:**

A thermostat and a weather entity give you the forecast, the measured model, the energy views and the twin. With control on, the plan sits at the comfort-band edge on most days and pre-conditions only when its simulation says that pays, mostly to keep strip heat off on cold mornings. Energy figures without a power sensor are only as good as the rated watts behind them.

The one addition that consistently moves the needle most is an **HVAC circuit power sensor** (a clamp meter or smart breaker on the air handler circuit). It makes every energy figure measured, gives the twin your real watts, and is what the meter check needs to be a real check. If you are only going to add one thing, that's it.

Room sensors come next if your thermostat sits somewhere unrepresentative or blends remote sensors (an Ecobee does). Occupancy and calendars matter most if your household's schedule varies from day to day. Auxiliary appliances only add visibility: their heat stays in what is learned either way.

---

### What does an attic temperature sensor do?

It tells sunny daytime hours from cloudy ones. In daylight, an attic more than 10°F warmer than outdoors marks an observation sunny, otherwise cloudy, and the profiler keeps separate rates for sunny, cloudy and night. When the planner simulates the forecast, each hour is classified from cloud cover (under 30% is sunny, otherwise cloudy) and read against the matching rates.

Without an attic sensor, night is still told apart by sun elevation, and daytime observations go into the overall tables.

A cheap Zigbee temperature sensor in the attic is enough. Earlier versions also used attic and crawlspace temperatures in a heat-transfer model of the ceiling and floor. That model was removed, and so was the crawlspace sensor option, which nothing read afterwards.

---

### How is the sun accounted for?

In two places:

- **The profiler** keeps sunny, cloudy and night rates (see the previous answer), so a sunny 40°F afternoon and a cloudy one are not averaged together.
- **The twin** fits how much sun on the roof and on one wall (the orientation that best explains your data) warms the house, using clear-sky sun scaled by the weather entity's cloud cover. Delayed versions of the same sun, with 2-hour and 8-hour lags, carry heat soaked into the attic and walls in the afternoon into the evening and night.

A **solar irradiance** sensor is recorded with each observation and shown on **Outdoor temperature used**, but it does not change either model today. The UV index sensor and the solar panel specifications that earlier versions offered for estimating irradiance were removed: nothing used them.

---

### Does the model rely on textbook building physics?

No. The profiler measures net rates of temperature change in your house at each outdoor temperature. The twin fits its handful of rates (drift, compressor, strips, sun) to your own hourly history. The thermal characterisation (drift slope, time constant, envelope conductance) is read off measured drift; only the thermal mass is seeded from floor area, and it only feeds those diagnostics.

Earlier versions ran a nine-parameter filter alongside the profiler, with a calibrator that tuned about a dozen textbook coefficients for it (infiltration per mph of wind, attic conductance, heat per occupant). Nine parameters cannot be identified from one measured temperature, so its estimates wandered instead of converging, and both were removed.

---

### Why does the optimizer only update every 5 minutes? My thermostat changes state faster than that.

Two separate mechanisms handle fast and slow events.

**Fast (instant):** The watchdog listens to the thermostat's state changes directly. HVAC mode changes (heat to cool), manual setpoint overrides, and thermostat unavailability are caught the moment they happen and trigger an immediate re-plan if needed.

**Slow (5-minute poll):** The tactical controller, energy accounting, the profiler and the twin's day records all run on the 5-minute tick. This is intentional: building thermal dynamics operate on hourly time constants, so indoor air temperature typically moves only 0.1–0.3°F per 5-minute interval. Sampling faster would give you several nearly identical readings per real observation, which adds noise without adding information. Ecobee reports at 5-minute resolution in any case, and at that granularity the per-step temperature deltas are close to quantization noise.

The weather forecast and electricity rates are hourly, and most outdoor sensors report every 1–5 minutes, so there is no faster signal to capture for learning and control.

---

### How fast does it learn? Other "smart" thermostats learn in a few days.

Most smart thermostats learn a *schedule*: when you typically adjust the temperature, and what setpoints you prefer. That can be inferred from a few days of usage. This integration learns your thermostat's schedule too (two days are enough for the forecast to follow it).

It also learns how your HVAC system actually performs at different outdoor temperatures, by recording observed rates of temperature change. That is fast too: the history replay runs up to 10 days of recorder data through the profiler on first setup, often reaching initial confidence within hours.

Two things take longer. The thermal characterisation (time constant, envelope conductance) needs passive-drift observations across a range of outdoor temperatures; it is a diagnostic and scheduling does not wait for it. The twin needs about a month of your days to fit and grade itself before it reports savings.

---

### I entered my system specs (tonnage, square footage, aux heat). How much does that actually help?

They do not change what the profiler learns: it measures performance directly. They make the energy figures right sooner:

| What you provide | What it sets |
|---|---|
| Tonnage (and SEER) | Rated watts without a power sensor: `tons × 12,000 / SEER`, or 850 W per ton without SEER. The twin uses it until it has measured watts |
| Home size | The thermal mass behind the envelope conductance reported with **Thermal time constant** |
| Aux heat type and capacity | Whether the strip heat entities exist, and the watts strip heat runtime counts at without a power sensor |

**Aux heat type and capacity** matter most. A 10 kW strip kit running for an hour is 10 kWh, several times what the compressor would use in the same hour, so leaving it at the generic figure can move a winter energy total a lot.

---

### Can the optimizer push my home's temperature outside my comfort range?

No. The comfort range and safety limits you configure are hard constraints, not targets. The optimizer works *within* the comfort band, shifting *when* it runs and how far toward one end of the band it pre-conditions, but it will never set a temperature outside that range. Safety limits (for example 45°F minimum, 90°F maximum) are absolute guardrails that take priority over the schedule under all conditions, including safe mode.

---

### Why do the savings numbers change over time, or sometimes go down?

The twin's figures are over its last 30 usable days, so they move as days come and go:

1. **Weather.** The optimizer has the most to work with on cold days where strip heat can be avoided. Mild, stable weather produces small figures.
2. **Grading.** The figures are divided by the twin's gain (how heavy or light its replay runs against your real runtime), and the gain is re-measured as days come and go. If the grade drops to poor, the figures are hidden until it recovers.
3. **Your usual schedule.** It is rebuilt from recent days the optimizer did not control, and kept per season. A change in your own habits changes what the optimizer is compared against.
4. **Which comparison.** With control on, the figure compares your usual schedule with what happened. With control off for the whole window, it says what following the plan would have saved. Switching changes the question.

A negative figure is honest: on that window the optimizer used more energy than your usual schedule would have, for example by protecting comfort on days the system could not keep up.

---

### Why is Optimizer savings (30 days) empty, or based on the plan?

- **Empty**: the twin's grade is not good or fair yet (`twin_grade` on **Learning progress**: warming up, idle or poor), or none of its last 30 usable days has a comparison run.
- **Based on the plan** (`arm: plan`): none of those days had the optimizer in control. The figure is what following the plan would have saved on the days it watched. That is the twin's estimate of what turning control on is worth.
- **Based on your usual schedule** (`arm: schedule`): days the optimizer controlled for 90% of the day or more, compared with your household's usual schedule. That comparison needs the usual schedule, which is built from days the optimizer did not control (at least five weekdays and two weekend days). Days controlled for between 10% and 90% of the day get neither comparison.

---

### How are the CO₂ figures worked out?

Hour by hour. The carbon intensity is read every five minutes and kept for each hour of each day, and each of the twin's runs is weighed by the intensity of the hours its energy fell in. A run that moves heating into a dirtier hour shows it in the CO₂ figure even if the kWh are the same.

With no sensor and a **Fixed grid carbon intensity**, every hour has the same intensity, so the CO₂ figure is the kWh figure times that number. The sensor's unit is converted (g/kWh, kg/kWh, lb/MWh, t/MWh); an indoor air CO₂ sensor in ppm or a fossil-fuel share in % is refused rather than read as g/kWh.

Carbon intensity and price are used for reporting only. The planner does not move runtime to cleaner or cheaper hours: the carbon and cost weights that earlier versions offered only reordered a diagnostic ranking and never reached the setpoints, so they were removed.

---

### The meter check disagrees with the twin. Which is right?

Neither is perfect, which is why there are two.

- **The twin** compares the same day with itself: your usual schedule and what happened, in one simulated house with the same weather. A model error appears on both sides and mostly cancels, but it is still a model.
- **The meter check** compares different days: metered energy on days the optimizer ran against a degree-day line fitted to days it did not. Anything else that changed between those days (occupancy, your setpoints, a new appliance, sun) lands in its figure, and its uncertainty grows with how scattered your days are.

They are said to agree when they are closer than their uncertainties added together. Early on, the meter check often has few days and a wide uncertainty. If they disagree for weeks, run an [A/B trial](services.md#heatpump_optimizerstart_ab_trial--stop_ab_trial--ab_trial_result): it alternates the optimizer on and off in blocks and measures both, which settles it.

---

### What happens when weather data goes stale or Home Assistant loses internet?

The integration enters **safe mode** when the weather forecast is more than 6 hours old. In safe mode:

- The planner stops making setpoint changes, and with control on the setpoint goes back to the plain comfort-band edge
- A `heatpump_optimizer_safe_mode_entered` event fires for your automations, and a repair issue appears
- The `forecast_age_minutes` attribute of **Forecast error (average)** keeps climbing

When fresh weather data returns, safe mode ends and a re-plan runs. The profiler and energy accounting keep running, since they only need the thermostat and temperature sensors.

---

### My utility bill shows more HVAC energy than the integration reports. Why?

A few possible reasons:

- **No power sensor configured.** Without an HVAC circuit power sensor, energy is estimated from rated watts multiplied by runtime. If your heat pump draws more (common with larger equipment or electric resistance backup), the estimate will be low. A clamp meter or smart breaker sensor fixes this.
- **Strip heat.** Without a power sensor, strip heat counts at the strip heat size you entered under **HVAC system**, or the generic fallback if you entered none. Enter the strip kit's kW rating.
- **Other HVAC loads.** Only the configured heat pump circuit is counted. Electric air handlers, supplemental duct heaters or zone equipment on other circuits are not.
- **Standby draw.** Without a power sensor, idle time counts as 0 W, but the air handler may draw a little all the time. That still shows on your bill.

---

### Why does model confidence sometimes drop after being high?

**Profiler confidence** can fall when outdoor conditions shift to temperature ranges the profiler hasn't observed yet. For example, the first warm week of spring may push outdoor temperatures above the profiler's cooling data, and confidence drops until observations fill in the new bins. This is expected and resolves as data accumulates.

The number in **Learning progress** is smoothed: it rises with the measurement immediately, but a dip has to exceed about 10 points before the display follows it down. The optimizer always reacts to the raw value, so it can pull back to conservative behavior before the dashboard number visibly changes.

Confidence can also fall after seasonal transitions or equipment changes (new filter, refrigerant recharge), because the profiler's coverage of the conditions it is now operating in is genuinely thinner. That is the behavior you want.

---

### Does the optimizer start working right away?

Once you turn on the **Control** switch, yes, as soon as the model is ready for the current weather. The profiler can reach initial confidence within hours via the history replay, and conservative control can begin as soon as it has enough coverage for the current heating or cooling mode. Until then **Status** reads **Learning**. There is no other waiting period.

Measuring what it saves takes longer. The twin needs about a month of days to fit and grade itself, and it measures the optimizer against your household's usual schedule, which it builds from days the optimizer did not control. If you turn control on from the first day, the days replayed from the recorder usually cover that; the `baseline_complete` event fires once it has a schedule.

---

### Can I import my Beestat data?

Yes, Beestat's 5-minute export, with the [`import_thermostat_history`](services.md#heatpump_optimizerimport_thermostat_history) service. It adds earlier seasons to the twin's fit and to the Energy tab's runtime views. The house temperature is rebuilt from the export's room sensor columns, and days without sensor data feed the runtime views only.

What you cannot import is a Beestat *temperature profile*, the summary of how fast the house changes temperature at each outdoor temperature. Earlier versions used one to seed the thermal model, and it was removed because it made the model worse. A profile lumps every heat source and loss into one number per outdoor temperature: solar gain through windows, body heat, appliances, wind, thermal mass. Its figures have the sun baked in: a heating rate inflated by solar help, a cooling rate deflated by solar load. The profiler avoids this by keeping sunny, cloudy and night observations apart, and with the history replay it typically reaches useful confidence within hours to days without any external profile.

---

### Does it work with multi-zone systems or mini-splits?

One entry manages one climate entity, and each thermostat can have only one entry. For multi-zone systems, the supported approaches are:

- **Single main zone**: configure only the primary zone's climate entity.
- **One entry per zone**: add an entry for each zone's thermostat. They operate independently and are unaware of each other; in overlapping spaces, one entry's pre-conditioning will affect the other's learning.
- **Mini-splits**: work well if the unit is exposed as a standard `climate` entity in Home Assistant. Mini-split zones with separate outdoor units are the best-supported multi-zone setup, since each zone's efficiency is independent. Units that only expose fan or swing controls without temperature feedback won't produce useful learning data.

---

### My thermostat is an Ecobee or Nest with remote sensors. Is learning corrupted by temperature blending?

Not with room sensors configured.

Ecobee and Nest sell remote sensors partly on the promise of comfort where you actually are. When you are in bed and the bedroom sensor is cooler than the living room, the thermostat quietly blends its reported temperature toward the occupied room, so it calls for heat sooner. That works well for comfort. But the reported temperature then moves 2–5°F with nobody touching anything, slowly, over hours, with no flag. A model that learned from that reading would take the change as the house warming or cooling.

With room sensors, the models learn from **H**, the equal-weight average of the rooms, which does not contain the thermostat's blended reading at all. What the thermostat reports above H is kept as **b**, the thermostat offset, by hour of day, so a nightly blend shows up as a change in b, not as drift. The plan, the forecast and the twin still simulate a thermostat comparing H + b with its setpoint, because that is what your thermostat does. The **Thermostat offset** diagnostic shows b now and its hourly profile; a value that shifts at night and comes back in the morning is the blending pattern.

A temperature sensor on the thermostat's own device can be one of the room sensors: it counts as one more room, and is set aside while only the fan runs. Check that it reports the built-in sensor's own reading and not the blended one, because integrations differ (HomeKit, for example, can expose the blended value). A blended reading would bring the blending back into H as one room's worth.

Earlier versions offered three blend mitigation modes (occupancy, schedule and median) and a blend-suspected sensor. With H and b kept apart there is nothing left for them to do, and they were removed. Room-aware sensing's occupancy weighting now feeds only the feels-like temperature, so the integration no longer rebuilds the same "Follow Me" effect inside itself.

Without room sensors, H is the thermostat's reading and b is 0, so blending is learned along with everything else. Two or three cheap room sensors are the fix.
