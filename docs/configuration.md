# Configuration

[Back to the README](../README.md)

Everything here is optional. After setup, open **Settings → Devices & Services → Heat Pump Optimizer → Configure**. Changes apply when you save them: the integration reloads itself and keeps what it has learned.

A few things live elsewhere:

- **Control** (whether the integration runs the thermostat) is a switch on the device page, not a setting. It applies at once. See [Turning on control](../README.md#turning-on-control).
- **Thermostat and weather source** are changed with **Reconfigure** on the integration's page (three-dot menu). What has been learned is kept.
- **One entry per thermostat.** Adding the same thermostat twice is refused. A second heat pump on its own thermostat gets its own entry.

## The options menu

| Menu | What is in it |
|------|---------------|
| **Temperature boundaries** | [Comfort range and safety limits](#temperature-boundaries) |
| **Sleep schedule** | [Night comfort range and the morning warm-up](#sleep-schedule) |
| **Presence & away** | [Presence entities, away widening, extra home zones](#presence-and-away) |
| **Energy, price & carbon** | [Power sensor, wattage, electricity rate, grid carbon intensity, solar](#energy-price-and-carbon) |
| **HVAC system** | [Home size, equipment, strip heat, the twin's reference temperatures](#hvac-system) |
| **Advanced settings** | A second menu: [Optimizer behavior](#optimizer-behavior), [Calendar scheduling](#calendar-scheduling-and-pre-conditioning), [Indoor sensing](#indoor-sensing), [Outdoor & building sensors](#outdoor-and-building-sensors), [Wet room squelch](#wet-room-squelch), [Auxiliary appliances](#auxiliary-appliances), [Thermostat profile control](#thermostat-profile-control) |

Options that were removed are listed at the [end of this page](#removed-options).

## Initialization modes

Asked once, during setup.

| Mode | Description |
|------|-------------|
| **Learn automatically** | Starts with conservative defaults and learns from thermostat readings. History bootstrap replays up to 10 days of recorder data on first startup for immediate progress. |
| **Restore exported model** | Loads a model saved earlier with the `export_model` service. |

## Temperature boundaries

- **Comfort range** (for example 72–78°F for cooling, 62–70°F for heating): the optimizer works within this band. It sits at the comfort-band edge on most days and pre-conditions toward the other end only when its simulation says that pays. A wider range gives it more room.
- **Safety limits** (for example 45°F minimum, 90°F maximum): absolute guardrails, never crossed, even when away or during demand response.

Comfort ranges and setpoints are thermostat numbers: the integration compares them with what the thermostat would read, not with the room average. See [Indoor temperature: H + b](#indoor-temperature-h--b).

## Sleep schedule

If you prefer different temperatures at night, turn on the sleep schedule. During the sleep window the optimizer uses these bounds instead of the daytime range.

| Setting | Default |
|---------|---------|
| **Bedtime** | 10:00 PM |
| **Sleep ends** | 7:00 AM |
| **Cooling range** | 70–76°F |
| **Heating range** | 60–66°F |

Sleep bounds only apply when someone is home. If the house is empty during sleeping hours, the away range is used instead. With [thermostat profile control](#thermostat-profile-control) on, the thermostat is also set to its away profile, not sleep, when nobody is home during the sleep window.

### Morning warm-up

When the sleep heating minimum is below the daytime heating minimum, something has to decide when the heat setpoint climbs back. A heat pump delivers the least heat in the coldest hours, so a fixed "wake" time asks it to do its biggest job of the day at its worst moment. Instead of a clock time, the optimizer asks what you actually want from the morning:

| Morning warm-up | What it does | Trade-off |
|-----------------|--------------|-----------|
| **Warm by a set time** (default) | Holds the sleep minimum as long as it can, then starts the warm-up just in time for the house to reach the daytime minimum by the time you set. The start is sized by simulating the forecast, so cold mornings start earlier. | Comfort first. Costs more on cold mornings, because the heat pump works through the coldest hours. |
| **Hold a modest temperature, finish when it warms up outside** | From the end of sleep, holds an interim temperature (halfway by default). Raises it to the daytime minimum once the forecast outdoor temperature reaches a threshold (35°F by default), or at the time you set at the latest. | Energy first. The house reaches full temperature later in the morning. |
| **Step up when the sleep window ends** | The setpoint jumps to the daytime minimum at sleep end, like a plain thermostat schedule. | No optimization. |

| Setting | Default |
|---------|---------|
| **Weekday time** | 9:00 AM |
| **Weekend time** | 9:00 AM |
| **Interim temperature** | Halfway between the sleep and daytime minimums |
| **Outdoor temperature to finish at** | 35°F |

The times mean "be warm by" in the first mode and "start the final warm-up no later than" in the second. Once a warm-up has started it is not undone by a later re-plan, and it survives a Home Assistant restart. The current plan is in the `morning_recovery` attribute of the **Plan** diagnostic sensor. Morning warm-up applies to heating only and only when someone is home.

## Presence and away

| Setting | Default | What it does |
|---------|---------|--------------|
| **Presence entities** | none | People, binary sensors or device trackers that say whether someone is home |
| **Presence debounce** | 5 min | How long after the last one reports away before the house counts as empty |
| **Away mode temperature delta** | 4°F | How much wider the comfort range gets when everyone is away |
| **Additional home zone names** | none | Zones that count as home (see below) |

### Zone-aware presence

By default, a person counts as home only in Home Assistant's `home` zone. If you have other zones (for example a neighborhood zone, for faster GPS-based detection), add their names under **Additional home zone names**.

For example, adding `Lake Monticello` means `person.gerald` is treated as home in either the `home` zone or the `Lake Monticello` zone. GPS updates often notice you entering a larger neighborhood zone before the home zone.

Separate several names with commas (`Lake Monticello, Neighborhood`). Matching ignores case.

## Energy, price and carbon

These settings decide how runtime becomes kWh, and how kWh is priced in money and CO₂. Prices and carbon intensity price the twin's figures and the energy views. They do not change the plan: the optimizer does not move runtime to cheaper or cleaner hours.

| Field | What it does |
|-------|--------------|
| **Solar production sensor** | With solar, HVAC power is reported net of what the panels supply (the **HVAC power** diagnostic). |
| **HVAC power sensor** | Live power draw in watts. When it reads, it is used in place of every estimate below. |
| **HVAC SEER1 rating** | With tonnage, derives rated power: `W = tons × 12,000 / SEER`. Without SEER, tonnage alone gives 850 W per ton. |
| **Fallback HVAC power** | Overrides that derivation. With none of the above, 3,500 W. |
| **Cooling power draw** | Measured watts while cooling. Overrides the fallback for cooling. |
| **Heating power draw** | Measured watts while heating with the compressor. Without it, 115% of the cooling figure. |
| **CO₂ intensity sensor** | Your grid's carbon intensity, for example from Electricity Maps or WattTime. See [Carbon intensity](#carbon-intensity). |
| **Fixed grid carbon intensity** | Grams of CO₂ per kWh, used when there is no intensity sensor or it is unavailable. Leave it empty to show no carbon figures without a sensor. |
| **Electricity rate entity** | A sensor or `input_number` with your current rate per kWh. |
| **Flat electricity rate** | Used when there is no rate entity. 0 turns money figures off. |

### How runtime becomes energy without a power sensor

| What the system is doing | Watts used |
|---|---|
| Cooling | Cooling power draw (configured, or the fallback) |
| Heating with the compressor | Heating power draw (configured, or 115% of cooling) |
| Strip (aux or emergency) heat | Strip heat size (kW) from [HVAC system](#hvac-system), or the fallback without one |
| Idle or off | 0 W |

A live power sensor always takes precedence. The twin uses its own watt figures: once it has 10 hours of compressor running with a power reading in a mode (over the last 30 days), it uses the measured average for that mode instead of the rated figure.

### Electricity rate and time-of-use

The rate is read every five minutes and kept hour by hour, so the twin prices each hour's energy at that hour's rate. A rate entity that changes through the day (a utility integration, Octopus Agile, Nord Pool) works as it is.

A fixed time-of-use tariff can be written as a template sensor and used as the rate entity. This one charges 0.35 per kWh from 4 PM to 9 PM on weekdays and 0.12 per kWh at all other times. Add it to `configuration.yaml`, restart, and pick it as the **Electricity rate entity**:

```yaml
template:
  - sensor:
      - name: "Electricity rate"
        unique_id: electricity_rate_time_of_use
        unit_of_measurement: "USD/kWh"
        state: >
          {% set weekday = now().weekday() < 5 %}
          {% set peak = now().hour >= 16 and now().hour < 21 %}
          {{ 0.35 if weekday and peak else 0.12 }}
```

`now().weekday()` is 0 for Monday through 6 for Sunday, and `now().hour` is 0 to 23 in your local time. Use your own currency in the unit; the integration reads the number as money per kWh in Home Assistant's currency. A template that uses `now()` is re-rendered every minute.

### Carbon intensity

The CO₂ sensor is converted by its unit:

| Unit | Read as |
|------|---------|
| g/kWh, kg/MWh, or no unit | g/kWh as it is |
| kg/kWh, t/MWh | × 1,000 |
| lb/MWh | × 0.4536 |
| ppm, %, anything else | Refused |

An indoor air CO₂ sensor (ppm) or a fossil-fuel share (%) is not an intensity, so it is ignored rather than read as one, and setup no longer suggests one. A reading above 2,000 g/kWh is also refused. When the sensor has no usable reading, the **Fixed grid carbon intensity** is used if you set one.

Like the rate, the intensity is kept hour by hour, and the twin's CO₂ figures weigh each hour's energy by that hour's intensity.

## HVAC system

| Field | Where to find it | Effect |
|---|---|---|
| **Home size (sq ft)** | Listing, property tax record or floor plan | Seeds the thermal mass, and the envelope loss figure derived from it, reported with the **Thermal time constant** diagnostic |
| **HVAC tonnage** | Outdoor unit nameplate, permit, or installer paperwork | Derives rated power draw (see [Energy, price and carbon](#energy-price-and-carbon)) |
| **Auxiliary heat type** | Thermostat wiring label (`W2`/`E`), air handler label | `electric_strip` (or the default `unknown`) creates the strip heat entities; `none`, `gas` or `oil` leaves them out |
| **Strip heat size (kW)** | Air handler nameplate (for example a "10 kW" strip kit) | The watts used for strip heat without a power sensor, and by the twin |
| **Aux heat override sensor** | A binary sensor or `input_boolean` you provide | Says when strip heat runs, for thermostats that do not report it |
| **Supply duct temperature sensor** | A temperature sensor in the supply duct | Detects strip heat from hot supply air: above 110°F, or above 100°F and rising faster than 3°F a minute. Heat pump supply air is typically 90–105°F |
| **Twin reference heat setpoint** | Your choice (default 72°F) | The fixed heat setpoint the twin compares your house against |
| **Twin reference cool setpoint** | Your choice (default 72°F) | The fixed cool setpoint the twin compares your house against |

Every field can be left blank. The profiler learns from observed temperatures whatever you enter here; the specs mostly make the energy figures right from day one.

Strip heat is detected from the first source available: the override sensor, then the duct sensor, then the thermostat's `hvac_action` (`aux_heating` or `emergency_heating`), then an `aux_heat` attribute on the thermostat. Intervals with strip heat are learned as their own mode, so a cold snap that ran the strips does not read as a heat pump that got stronger. See [Aux heat learner](math.md#aux-heat-learner).

Changing the reference setpoints re-runs the twin's reference comparison on the days it still has inputs for.

## Advanced settings

### Optimizer behavior

| Setting | Default | What it does |
|---------|---------|--------------|
| **Optimization aggressiveness** | Balanced | Conservative works in the inner 60% of your comfort range. Aggressive re-plans twice as often. |
| **Override grace period** | 2 hours | How long control stays off after you change the thermostat by hand |
| **Re-optimization interval** | 4 hours | How often the plan is rebuilt from the latest forecast (1 to 8 hours) |
| **Maximum temperature change rate** | 4°F per hour | Limits how fast the setpoint may move |

### Calendar scheduling and pre-conditioning

The optimizer can read calendar entities to predict when you are home or away:

- Events matching **away keywords** (for example "Office", "In-Person") mean away.
- Events matching **home keywords** (for example "WFH", "Remote") mean home. These are under the advanced calendar settings and are only useful if the default mode with no event is away.
- The comfort range widens when everyone is away, and the house is brought back before the first person is expected home. **Pre-conditioning buffer** (15 minutes by default) is how early it should be ready.

Add one calendar per household member. With calendars configured, the **Occupancy forecast** and **Pre-conditioning** entities are created.

#### Departure-aware pre-conditioning

For more precise timing, turn on **Configure departure profiles** and pair each person with:

- **Departure zone**: the zone to watch, usually their work zone
- **Travel time sensor**: commute time in minutes, for example from Waze or Google Maps

Within the **Departure trigger window** (60 minutes by default) before the arrival the calendar predicts, each person's departure zone is watched. When they leave it, their travel time gives a new arrival time; if that is sooner, the house is re-planned to be ready by then.

### Indoor sensing

Two ways to list your indoor sensors:

- **Simple**: a flat list of indoor temperature and humidity sensors.
- **Room-aware**: rooms are discovered from your Home Assistant areas, and you assign temperature, humidity and motion sensors to each.

Both give the same house temperature: every room sensor counts equally. Room-aware sensing adds an occupancy-weighted average that is used **only for the feels-like temperature**:

| Weighting mode | Feels-like temperature uses |
|----------------|-----------------------------|
| **Equal** (default) | All rooms averaged equally |
| **Occupied only** | Only rooms with recent motion |
| **Weighted** | Occupied rooms count more (3× by default); empty rooms still count |

**Room occupancy debounce** (10 minutes by default) is how long a room stays occupied after the last motion. Room-aware sensing also creates the **Occupied rooms** diagnostic.

The occupancy-weighted average used to feed the model too. That rebuilt an Ecobee's "Follow Me" effect inside the integration: the average moved whenever people did, and the model learned it as weather. It no longer does.

#### Indoor temperature: H + b

With room sensors configured, the integration keeps two numbers:

- **H, the house temperature.** The equal-weight average of the room sensors, screened for a stray sensor. Every model learns from H: the performance profiler, the history replay and the twin.
- **b, the thermostat offset.** What the thermostat reads minus H. It is kept as a profile by hour of day, because it follows the thermostat's comfort settings through the day (an Ecobee blending its bedroom sensor at night, a thermostat on a wall that gets the afternoon sun). Each hour's value is a running mean over about two weeks of that hour, and the offset at any moment is interpolated between hour centres, so it changes smoothly.

A real thermostat compares its own reading with its setpoint, so every simulated thermostat does the same with H + b: the plan, the forecast of your thermostat's own schedule, and the twin's runs. Comfort ranges, setpoints and the Today tab are on that scale too. The **Indoor temperature** entity reports H + b, with the house, the thermostat and this cycle's offset as attributes. The **Thermostat offset** diagnostic shows b at this time of day and the hourly profile.

With no room sensors, H is the thermostat's own reading and b is 0.

How H is protected:

- **Dropouts.** Each sensor's usual difference from the house is remembered (a running mean over about a day). H is the mean of each answering sensor's reading minus its usual difference, so a sensor dropping out or coming back does not move H, and a new sensor joins without a step. A sensor that stops reporting is kept for 3 hours; one that reports unavailable is left out until it returns.
- **Strays.** With three or more readings (the thermostat's reading counts as one), a reading more than 6°F from the median of all of them is left out until it has been back in line for an hour. The thermostat votes but is never averaged into H, so two room sensors can still be judged against a third reading.
- **Lone jumps.** A cycle in which one sensor moves more than 1°F more than the others is not learned from. Neither is a cycle in which a sensor joins or leaves.
- **Fan-only running.** With only the blower on, the air at the thermostat is swapped for air from the rest of the house, so anything mounted there reads toward the rooms. Room sensors on the thermostat's own device count as rooms, but while only the fan runs, and for 30 minutes after, they are set aside, the thermostat does not vote, and the offset is not updated. With no room sensors there is nothing to stand in, so those cycles are not learned from.

The live cycle, the history replay, the recorder backfills and the Beestat import all build H with the same code.

### Outdoor and building sensors

None of these are required.

| Sensor | What it is used for |
|--------|---------------------|
| **Outdoor temperature** | Measured instead of forecast: for learning, the twin, and the current hour of the forecast. The forecast stands in while the sensor is stale. |
| **Outdoor humidity** | The current hour of the forecast |
| **Wind speed** | Wind chill on the outdoor temperature that the **Aux heat threshold** diagnostic learns from |
| **Solar irradiance** | Recorded with each learning observation and shown on the **Outdoor temperature used** diagnostic |
| **Sun entity** | Sun elevation (`sun.sun` by default): separates night from day for the solar-aware learning |
| **Attic temperature** | Separates sunny from cloudy daytime observations: sunny when the attic is more than 10°F above outdoors |

Indoor temperature and humidity sensors are under [Indoor sensing](#indoor-sensing). Indoor humidity feeds the feels-like temperature; without a humidity sensor, the thermostat's own humidity reading is used if it has one.

### Wet room squelch

Bathrooms and laundry rooms jump in temperature during showers or dryer runs (typically +5–6°F for 3–4 hours). Pair the temperature sensor in such a room with a humidity sensor in the same room: when humidity rises past 65% RH, both are left out of the indoor averages until it drops below 55% RH.

The other room sensors keep counting, and because each sensor's usual difference from the house is remembered, H does not step when the pair leaves or returns. If the squelched sensor is the only room sensor, the thermostat's reading stands in until it returns.

### Auxiliary appliances

Equipment that heats or cools the living space, such as a heat pump water heater pulling heat from the room or a dryer adding it, can be listed so you can see what it is doing. Each appliance needs:

- **State entity**: anything that says whether it is running (binary sensor, switch, water heater, sensor)
- **Active states**: the state values that mean running (for example `on`, `compressor_running`)
- **Power draw (W)**: the main input; thermal impact is worked out from it
- **Thermal factor (BTU/W)**: 3.412 for an appliance fully inside the house (all of its electricity becomes heat), negative for one that cools the room (about −9.14 for a heat pump water heater). Presets fill this in.
- **Power sensor** (optional): a live reading, for example from a smart plug

Configured appliances get two diagnostics, **Appliance heat** (BTU/hr) and **Active appliances**. Their heat is not subtracted from what the model learns: an appliance's state over the next day cannot be forecast, so its average effect stays in the measured drift, where the forecast can account for it.

> **Strip heat** is not an appliance and needs no entry here. See [HVAC system](#hvac-system).

### Thermostat profile control

Many thermostats (Ecobee, Nest, Honeywell) have comfort profiles such as home, away and sleep. Turn on **Thermostat profile control** to let the integration set the profile from presence and time of day, instead of a separate automation that can fight its setpoints.

| Condition | Profile set |
|-----------|-------------|
| Everyone leaves | Away |
| Someone arrives (before the cutoff time) | Home |
| Someone arrives (after the cutoff time) | Sleep |
| Sleep schedule active and someone home | Sleep |
| Sleep schedule active and nobody home | Away |

| Setting | Default | Description |
|---------|---------|-------------|
| **Profile control method** | Select entity | A `select.*` entity (Ecobee) or `climate.set_preset_mode` (other thermostats) |
| **Profile select entity** | none | The entity that sets the profile, for example `select.my_ecobee_current_mode` |
| **Home, away and sleep profile names** | home, away, sleep | Your thermostat's own names for them |
| **Arrival sleep cutoff** | 9:30 PM | Arrivals after this time get the sleep profile |
| **Override sleep to away when nobody home** | On | Uses away instead of sleep when the house is empty at night |
| **Away transition delay** | 10 min | If the system is running when it is time to switch to away, wait this long for the cycle to finish |

Profiles change as soon as a person entity changes state, not on the five-minute cycle. Profile control only acts while the Control switch is on.

## Removed options

These are gone. They are dropped from existing entries on upgrade.

| Removed | Instead |
|---------|---------|
| **Operating mode** (monitor-only setting) | The **Control** switch on the device page |
| **Time-of-use schedule** (JSON field) | A rate entity or the flat rate. A fixed tariff can be a [template sensor](#electricity-rate-and-time-of-use). |
| **Carbon weight, cost weight** | Nothing. They only reordered a diagnostic ranking of hours and never reached the setpoints. |
| **Thermostat sensor blending** (occupancy, schedule and median modes, and their fields) | Nothing needed: H no longer contains the thermostat's blended reading. The **Thermostat offset** diagnostic shows the difference. |
| **Solar Panels** menu | **Solar production sensor** under Energy, price & carbon. Panel area, count and efficiency, the solar export rate and the grid import sensor were stored and never used. |
| **UV index, barometric pressure, crawlspace temperature** sensors | Nothing. They were read nowhere. |
| **Door and window sensors** | Nothing. They only raised a repair issue about themselves. |
| **Demand response trigger entity** | The [`demand_response`](services.md#heatpump_optimizerdemand_response) service, which needs none |
| **Thermostat deadband** | Nothing. Only the removed comparison house used it. |
| **Thermostat and weather** under Configure | **Reconfigure** on the integration's page |
