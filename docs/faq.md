# Troubleshooting and FAQ

[Back to the README](../README.md)

## Troubleshooting

| Problem | Likely cause | Fix |
|---------|-------------|-----|
| Savings figures are empty | The twin is still warming up, or its accuracy grade is poor | Check the `twin_grade` and `twin_days` attributes of **Learning progress**. The twin needs about a month of days. See [why it can be empty](#why-is-optimizer-savings-30-days-empty-or-based-on-the-plan) |
| Money figures are empty | No electricity rate | Set a rate entity or a flat rate under **Configure → Data sources → Meter, price and carbon** |
| CO₂ figures are empty | No intensity sensor and no fixed intensity, or the sensor's unit is refused | Set **Fixed carbon intensity (g/kWh)**, or use a sensor in g/kWh, kg/kWh, lb/MWh or t/MWh. See [Carbon intensity](configuration.md#carbon-intensity) |
| Profiler confidence not advancing | Not enough weather variety or HVAC cycling | Needs varied outdoor temperatures and HVAC runtime. The history replay speeds this up |
| **Learning progress** stuck near 0% | The profiler has not yet seen enough varied weather | Check that recorder history is available and that the outdoor temperature is reporting. Confidence grows fastest across a range of outdoor temperatures |
| Setpoint not changing | Control off, paused, overridden, or still learning | Check the **Control** switch and the **Status** entity |
| "Safe mode entered" event | Forecast data stale (over 6 hours) | Check that the weather entity is updating. The `forecast_age_minutes` attribute of **Forecast error (average)** shows how old the forecast is |
| Override detected repeatedly | Manual thermostat adjustments | Increase **Pause after a manual change (hours)** under **Configure → The plan → Control behavior** |
| Dashboard not appearing | Panel registration failed | Restart Home Assistant and check the logs for frontend errors |
| Entities show "unknown" | The first update has not completed | Wait 5 minutes after restart, then check the integration's logs |
| **Thermal time constant** is unknown | Too few passive-drift observations, or the fitted slope is outside a credible range (its `source` attribute says `unmeasured`) | Normal early on. Persistent cases usually mean the HVAC rarely turns off, or an open window is being recorded as drift |
| The meter check disagrees with the twin | See [below](#the-meter-check-disagrees-with-the-twin-which-is-right) | |

## FAQ

### Do I need the optional sensors, occupancy tracking and appliance configuration?

No. A thermostat and a weather entity are enough for the forecast, the house chart, the twin and control. Without a power sensor, energy is runtime times rated watts: 3,500 W unless you give tonnage, SEER or measured watts.

| Addition | Without it | With it |
|----------|------------|---------|
| Outdoor temperature sensor | The weather forecast's outdoor temperature | A measured value for learning, the twin and the current hour of the forecast |
| HVAC power sensor | Energy from rated watts × runtime | Metered energy everywhere. The twin uses your measured watts, backup heat energy comes from the learned heat pump draw, and the meter check works on real kWh |
| Room temperature sensors | The models learn from the thermostat's reading | The models learn from the house average (H), and the thermostat's quirks become the offset (b). See [Room sensors](what-to-connect.md) |
| Room occupancy (room-aware sensing) | The feels-like temperature uses the plain room average | The feels-like temperature leans toward occupied rooms. The models never use occupancy weighting |
| Attic temperature | Daytime observations are not split into sunny and cloudy | Sunny and cloudy daytime rates are learned separately |
| Wind speed | No wind chill | Wind chill on the outdoor temperature that the backup heat threshold learns from |
| Calendar / presence | The comfort range stays the same | The range widens when everyone is away, and the house is brought back before the first arrival |
| Appliances | Their heat is part of the measured drift | Still part of the drift, and two diagnostics show what each appliance is doing |
| Electricity rate | No money figures | The twin's figures and the cost of a degree in money, priced hour by hour. The plan does not change |
| CO₂ intensity (sensor or fixed figure) | No CO₂ figures | The twin's figures in grams of CO₂, priced hour by hour. The plan does not change |

If you add one thing, add an HVAC circuit power sensor (a clamp meter or smart breaker on the air handler circuit). Room sensors come next if your thermostat sits somewhere unrepresentative or blends remote sensors, as an Ecobee does. Occupancy and calendars matter most if your household's schedule varies from day to day.

### What does an attic temperature sensor do?

It separates sunny daytime hours from cloudy ones. In daylight, an attic more than 10°F warmer than outdoors marks an observation as sunny, and the profiler keeps separate rates for sunny, cloudy and night. When the planner simulates the forecast, each hour is classified from cloud cover (under 30% is sunny) and uses the matching rates.

Without an attic sensor, night is still identified by sun elevation, and daytime observations go into the overall tables. A cheap Zigbee temperature sensor in the attic is enough.

### How is the sun accounted for?

- The profiler keeps sunny, cloudy and night rates (see the previous answer), so a sunny 40°F afternoon and a cloudy one are not averaged together.
- The twin fits how much sun on the roof and on one wall (the orientation that best explains your data) warms the house, using clear-sky sun scaled by the weather entity's cloud cover. Copies of the same sun delayed by 2 hours and 8 hours carry afternoon heat stored in the attic and walls into the evening and night.

A solar irradiance sensor is recorded with each observation and shown on **Outdoor temperature used**, but it does not change either model.

### Why does the integration update only every 5 minutes?

Thermostat state changes are handled as they happen. HVAC mode changes, manual setpoint changes and the thermostat becoming unavailable trigger a re-plan if needed.

Control, energy accounting, the profiler and the twin's day records run every 5 minutes. Indoor temperature typically moves 0.1–0.3°F in that time, so faster sampling would add nearly identical readings. Ecobee reports at 5-minute resolution, and the weather forecast and electricity rates are hourly.

### How long does learning take?

- The thermostat's schedule takes two days, which is enough for the forecast to follow it.
- Heating and cooling rates often reach initial confidence within hours, because first setup replays up to 10 days of recorder data through the profiler.
- The thermal characterisation (time constant, envelope conductance) needs passive-drift observations across a range of outdoor temperatures. It is a diagnostic, and scheduling does not depend on it.
- The twin needs about a month of your days before it reports savings.

### Does control start right away?

Yes. Once you turn on the **Control** switch, control starts as soon as the profiler has enough coverage for the current heating or cooling mode. Until then **Status** reads **Learning**.

Measuring savings takes longer. The twin needs about a month of days, and it compares control with your household's usual schedule, which is built from days without control. If you turn control on from the first day, the days replayed from the recorder usually cover that. The `baseline_complete` event fires once there is a schedule.

### How much do the system specs (tonnage, square footage, backup heat) help?

The specs do not change what the profiler learns, which is measured directly. They set the energy figures:

| What you provide | What it sets |
|---|---|
| Tonnage (and SEER) | Rated watts without a power sensor: `tons × 12,000 / SEER`, or 850 W per ton without SEER. The twin uses it until it has measured watts |
| Home size | The thermal mass behind the envelope conductance reported with **Thermal time constant** |
| Backup heat type and capacity | Whether the backup heat entities exist, and the watts backup heat runtime counts at without a power sensor |

Backup heat type and capacity matter most. A 10 kW strip kit running for an hour is 10 kWh, several times what the compressor would use in the same hour.

### Can control push the temperature outside my comfort range?

No. The setpoint is always inside the comfort range you configure. The safety limits (for example 45°F minimum and 90°F maximum) take priority over the schedule under all conditions, including safe mode.

### Why do the savings numbers change over time, or sometimes go down?

The twin's figures cover its last 30 usable days, so they move as days enter and leave the window.

- Weather: the largest savings come on cold days where backup heat can be avoided. Mild, stable weather produces small figures.
- Grading: the figures are divided by the twin's gain (how heavy or light its replay runs against your real runtime), and the gain is re-measured as the window moves. If the grade drops to poor, the figures are hidden until it recovers.
- Your usual schedule: it is rebuilt from recent days without control, and kept per season. A change in your habits changes what control is compared against.
- The comparison: with control on, the figure compares your usual schedule with what happened. With control off for the whole window, it is what following the plan would have saved.

A negative figure says that control used more energy over the window than your usual schedule would have. One cause is holding comfort on days the system could not keep up.

### Why is Optimizer savings (30 days) empty, or based on the plan?

- Empty: the twin's grade is not good or fair yet (`twin_grade` on **Learning progress** reads warming up, idle or poor), or none of its last 30 usable days has a comparison run.
- Based on the plan (`arm: plan`): none of those days had control on. The figure is what following the plan would have saved on those days, which is the twin's estimate of what turning control on is worth.
- Based on your usual schedule (`arm: schedule`): days with control on for 90% of the day or more are compared with your household's usual schedule. The usual schedule is built from days without control and needs at least five weekdays and two weekend days. Days with control on for between 10% and 90% of the day get neither comparison.

### How are the CO₂ figures worked out?

The carbon intensity is read every five minutes and kept for each hour of each day. Each of the twin's runs is weighed by the intensity of the hours its energy fell in, so a run that moves heating into a dirtier hour shows a higher CO₂ figure even if the kWh are the same.

With no sensor and a **Fixed carbon intensity (g/kWh)**, the CO₂ figure is the kWh figure times that number. A sensor's unit is converted (g/kWh, kg/kWh, lb/MWh, t/MWh). An indoor air CO₂ sensor in ppm or a fossil-fuel share in % is refused.

Carbon intensity and price are used for reporting only. The planner does not move runtime to cleaner or cheaper hours.

### The meter check disagrees with the twin. Which is right?

The two measure differently, and each has its own error.

- The twin compares a day with itself: your usual schedule and what happened, in one simulated house with the same weather. A model error appears on both sides and mostly cancels.
- The meter check compares different days: metered energy on days with control on against a degree-day line fitted to days without. Anything else that changed between those days (occupancy, your setpoints, a new appliance, sun) is included in its figure, and its uncertainty grows with how scattered your days are.

The two are reported as agreeing when they are closer than their uncertainties added together. Early on, the meter check often has few days and a wide uncertainty. If they disagree for weeks, run an [A/B trial](services.md#heatpump_optimizerstart_ab_trial--stop_ab_trial--ab_trial_result), which alternates control on and off in blocks and measures both.

### What happens when weather data goes stale or Home Assistant loses internet?

The integration enters safe mode when the weather forecast is more than 6 hours old. In safe mode:

- The planner stops making setpoint changes, and with control on the setpoint goes back to the plain comfort-band edge.
- A `heatpump_optimizer_safe_mode_entered` event fires, and a repair issue appears.
- The `forecast_age_minutes` attribute of **Forecast error (average)** keeps climbing.

When fresh weather data returns, safe mode ends and a re-plan runs. The profiler and energy accounting keep running throughout, because they only need the thermostat and temperature sensors.

### My utility bill shows more HVAC energy than the integration reports. Why?

- No power sensor: energy is estimated from rated watts times runtime. If your heat pump draws more, the estimate is low. A clamp meter or smart breaker sensor fixes this.
- Backup heat: without a power sensor, backup heat counts at the size you entered under **Configure → House and equipment**, or a generic fallback if you entered none. Enter the strip kit's kW rating.
- Other HVAC loads: only the configured heat pump circuit is counted. Electric air handlers, supplemental duct heaters or zone equipment on other circuits are not.
- Standby draw: without a power sensor, idle time counts as 0 W, but the air handler may draw a little all the time.

### Why does model confidence sometimes drop after being high?

Profiler confidence falls when outdoor conditions move into temperatures the profiler has little data for. The first warm week of spring, for example, can push outdoor temperatures above the profiler's cooling data. Confidence recovers as observations fill in. The same can happen after an equipment change such as a new filter or a refrigerant recharge.

The number in **Learning progress** is smoothed. It rises with the measurement immediately, but a dip has to exceed about 10 points before the display follows it down. Control uses the raw value, so it can become more conservative before the displayed number changes.

### I had new windows, insulation or a new heat pump installed. What should I do?

Add a [checkpoint](checkpoints.md) with the `add_checkpoint` action. The model relearns the house from that day, and the panel compares the house before and after. Without one, the old and new houses are averaged together and the forecast stays off for weeks.

Use `reset_model` only when the learned model is wrong for some other reason. It discards the model without keeping anything to compare against.

### The checkpoint card says "Too small to tell yet". Did the work do nothing?

Not necessarily. It means the change so far is smaller than the margin of the comparison, or there are fewer than 14 days. Small jobs, mild weather and short spans all leave less to measure. The **how it is measured** drawer under the house chart shows the margin and the meter's own before-and-after.

### Can I import my Beestat data?

Yes. The [`import_thermostat_history`](services.md#heatpump_optimizerimport_thermostat_history) service reads Beestat's 5-minute export and adds earlier seasons to the twin's fit, to the panel's history and house chart and, with a whole-home meter, to the learned power draw. The house temperature is rebuilt from the export's room sensor columns, and days without sensor data feed the runtime views only.

A Beestat temperature profile (the summary of how fast the house changes temperature at each outdoor temperature) cannot be imported. A profile combines every heat source and loss into one number per outdoor temperature, so its rates include the sun. The profiler keeps sunny, cloudy and night observations apart.

### Does it work with multi-zone systems or mini-splits?

One entry manages one climate entity, and each thermostat can have only one entry. The options are:

- Single main zone: configure only the primary zone's climate entity.
- One entry per zone: add an entry for each zone's thermostat. The entries run independently. In overlapping spaces, one entry's pre-conditioning affects the other's learning.
- Mini-splits: these work if the unit is exposed as a standard `climate` entity. Zones with separate outdoor units are the best-supported multi-zone setup, because each zone's efficiency is independent. Units that expose only fan or swing controls, with no temperature feedback, do not produce useful learning data.

### My thermostat is an Ecobee or Nest with remote sensors. Is learning corrupted by temperature blending?

Not if room sensors are configured.

These thermostats blend their reported temperature toward occupied rooms. The reading can move 2–5°F over hours with no change in the house, and a model that learned from it would record that as the house warming or cooling.

With room sensors, the models learn from H, the equal-weight average of the rooms, which does not include the thermostat's blended reading. What the thermostat reports above H is kept as b, the thermostat offset, by hour of day, so a nightly blend appears as a change in b. The **Thermostat offset** diagnostic shows b now and its hourly profile. A value that shifts at night and returns in the morning is the blending pattern.

A temperature sensor on the thermostat's own device can be one of the room sensors. It counts as one more room, and is set aside while only the fan runs. Check that it reports the built-in sensor's own reading, because integrations differ (HomeKit, for example, can expose the blended value). A blended reading would bring the blending back into H as one room's worth.

Without room sensors, H is the thermostat's reading and b is 0, so blending is learned along with everything else. Two or three room sensors fix that.
