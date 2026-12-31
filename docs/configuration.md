# Configuration

[Back to the README](../README.md)

All options are optional. Setup asks for the thermostat, the weather source and what the house is measured with; everything here can be changed later. Open **Settings → Devices & Services → Heat Pump Optimizer → Configure**. Saving reloads the integration and keeps what it has learned.

Three things are set elsewhere:

- Control is the **Control** switch on the device page. It applies at once. See [Turning on control](../README.md#turning-on-control).
- The thermostat and weather source are changed with **Reconfigure** in the three-dot menu on the integration's page. What has been learned is kept.
- Each thermostat gets one entry. Adding the same thermostat twice is refused. A second heat pump on its own thermostat gets its own entry.

## The options menu

Configure opens on four areas. Every option keeps the name it had before 0.18; only where it sits changed.

| Area | Pages |
|------|-------|
| **Data sources** | [Room sensors](#room-sensors), [Outdoor and building sensors](#outdoor-and-building-sensors), [Meter, price and carbon](#meter-price-and-carbon), [Time-of-use rates](#electricity-rate-and-time-of-use) |
| **House and equipment** | [House and equipment](#house-and-equipment) |
| **The plan** | [Comfort range](#comfort-range), [Sleep schedule](#sleep-schedule), [Presence and away](#presence-and-away), [Control behavior](#control-behavior) |
| **Extras** | [Calendars and pre-conditioning](#calendars-and-pre-conditioning), [Thermostat profile control](#thermostat-profile-control), [Appliances](#appliances), [Wet room sensors](#wet-room-sensors) |

What each data source adds is on [What to connect](what-to-connect.md). Options removed in earlier versions are listed in the [changelog](../CHANGELOG.md).

## Weather services

List more than one weather source and they are compared for you. Once an hour each service's outdoor forecast is saved, and it is scored against your outdoor temperature sensor when the time comes, at 3, 6, 12 and 24 hours ahead.

- The first service in the list is used to begin with.
- Another takes over when, on the same hours over at least 5 of the last 14 days, it missed by at least 10% less and at least 0.3°F less.
- If the service in use gives no forecast, the others are tried in the order you listed them.
- Without an outdoor sensor nothing is compared, and the list is used in order.

The scores are in the panel, under **Accuracy**, **Weather services**.

## Room sensors

**Configure → Data sources → Room sensors**

There are two ways to list indoor sensors:

- **Simple**: a flat list of indoor temperature and humidity sensors.
- **Room-aware**: rooms are discovered from your Home Assistant areas, and you assign temperature, humidity and motion sensors to each.

Both give the same house temperature, in which every room sensor counts equally. Room-aware sensing adds an occupancy-weighted average that is used only for the feels-like temperature:

| Weighting | Feels-like temperature uses |
|----------------|-----------------------------|
| **Equal** (default) | All rooms averaged equally |
| **Occupied only** | Only rooms with recent motion |
| **Weighted** | Occupied rooms count more (3× by default). Empty rooms still count |

**Room stays occupied for (minutes)** (10 minutes by default) is how long a room stays occupied after the last motion. Room-aware sensing also creates the **Occupied rooms** diagnostic.

### Indoor temperature: H + b

With room sensors configured, the integration keeps two numbers:

- H, the house temperature, is the equal-weight average of the room sensors, with stray sensors left out. The performance profiler, the history replay and the twin all learn from H.
- b, the thermostat offset, is what the thermostat reads minus H. It is kept as a profile by hour of day, because it follows the thermostat's comfort settings through the day (an Ecobee blending its bedroom sensor at night, a thermostat on a wall that gets the afternoon sun). Each hour's value is a running mean over about two weeks of that hour, and the offset at any moment is interpolated between hour centres.

A real thermostat compares its own reading with its setpoint, so every simulated thermostat compares H + b with its setpoint. This covers the plan, the forecast of your thermostat's own schedule, and the twin's runs. Comfort ranges, setpoints and the panel's two-day chart are on that scale too. The **Indoor temperature** entity reports H + b, with the house, the thermostat and this cycle's offset as attributes. The **Thermostat offset** diagnostic shows b at this time of day and the hourly profile.

With no room sensors, H is the thermostat's own reading and b is 0.

H is protected against sensor faults in these ways:

| Case | Handling |
|------|----------|
| Dropouts | Each sensor's usual difference from the house is kept as a running mean over about a day. H is the mean of each answering sensor's reading minus its usual difference, so a sensor dropping out or coming back does not move H, and a new sensor joins without a step. A sensor that stops reporting is kept for 3 hours. One that reports unavailable is left out until it returns. |
| Strays | With three or more readings (the thermostat's reading counts as one), a reading more than 6°F from the median of all of them is left out until it has been back in line for an hour. The thermostat's reading is used in this check but is never averaged into H, so two room sensors can still be judged against a third reading. |
| Lone jumps | A cycle in which one sensor moves more than 1°F more than the others is not learned from. Neither is a cycle in which a sensor joins or leaves. |
| Fan-only running | With only the blower on, the air at the thermostat is replaced by air from the rest of the house, so anything mounted there reads toward the rooms. Room sensors on the thermostat's own device count as rooms, but while only the fan runs, and for 30 minutes after, they are set aside, the thermostat's reading is left out of the stray check, and the offset is not updated. With no room sensors there is no other reading to use, so those cycles are not learned from. |

The live cycle, the history replay, the recorder backfills and the Beestat import all build H with the same code.

## Outdoor and building sensors

**Configure → Data sources → Outdoor and building sensors**

All of these are optional.

| Sensor | What it is used for |
|--------|---------------------|
| **Outdoor temperature** | A measured value in place of the forecast, for learning, the twin, and the current hour of the forecast. The forecast is used while the sensor is stale. |
| **Outdoor humidity** | The current hour of the forecast |
| **Wind speed** | Wind chill on the outdoor temperature that the backup heat threshold (the `below_f` attribute of **Backup heat expected**) learns from |
| **Solar irradiance** | Recorded with each learning observation and shown on the **Outdoor temperature used** diagnostic |
| **Sun entity** | Sun elevation (`sun.sun` by default), which separates night from day for the solar-aware learning |
| **Attic temperature** | Separates sunny from cloudy daytime observations. An observation is sunny when the attic is more than 10°F above outdoors |

Indoor temperature and humidity sensors are under [Room sensors](#room-sensors). Indoor humidity feeds the feels-like temperature. Without a humidity sensor, the thermostat's own humidity reading is used if it has one.

## Meter, price and carbon

**Configure → Data sources → Meter, price and carbon**

These settings convert runtime to kWh and price the kWh in money and CO₂. Prices and carbon intensity are used for the twin's figures and the energy views. They do not change the plan, which does not move runtime to cheaper or cleaner hours.

| Field | What it does |
|-------|--------------|
| **Solar production sensor** | With solar, HVAC power is reported net of what the panels supply (the **Net HVAC power** diagnostic). |
| **HVAC power sensor** | A meter on the HVAC system itself, in watts. When it reads, it is used in place of every estimate below. Leave it empty if you have none: a template that estimates the draw is not a meter. |
| **Whole-home energy statistic** | The statistic your Energy dashboard uses for grid consumption, hourly or finer. The heat pump's draw is learned from it. See [Learning the power draw](#learning-the-power-draw-from-a-whole-home-meter). |
| **SEER rating** | With tonnage, derives rated power: `W = tons × 12,000 / SEER`. Without SEER, tonnage alone gives 850 W per ton. |
| **Fallback HVAC power** | Overrides that derivation. With none of the above, 3,500 W. |
| **Cooling power (W)** | Measured watts while cooling. Overrides the fallback for cooling. |
| **Heating power (W)** | Measured watts while heating with the compressor. Without it, 115% of the cooling figure. |
| **Carbon intensity sensor** | Your grid's carbon intensity, for example from Electricity Maps or WattTime. See [Carbon intensity](#carbon-intensity). |
| **Fixed carbon intensity (g/kWh)** | Grams of CO₂ per kWh, used when there is no intensity sensor or it is unavailable. Leave it empty to show no carbon figures without a sensor. |
| **Electricity rate entity** | A sensor or `input_number` with your current rate per kWh. |
| **Flat electricity rate** | Used when there is no rate entity. 0 turns money figures off. |

### How runtime becomes energy without a power sensor

| What the system is doing | Watts used |
|---|---|
| Cooling | Cooling power draw (configured, or the fallback) |
| Heating with the compressor | Heating power draw (configured, or 115% of cooling) |
| Strip (aux or emergency) heat | The heating draw above, plus the backup heat size (kW) from [House and equipment](#house-and-equipment). Strips run on top of the compressor |
| Idle or off | 0 W |

Each figure is taken from the first source that has one:

| | First | Then | Last |
|---|---|---|---|
| Compressor, heating or cooling | A power sensor on the unit | The draw learned from your whole-home meter | The rated figure above |
| Backup heat | The size learned from your whole-home meter | Backup heat size (kW) | 10 kW |

The twin needs 10 hours of compressor running with a power reading in a mode (over the last 30 days) before it uses the sensor's average for that mode. Stored days are re-priced when any of these change, and each time the integration starts.

### Learning the power draw from a whole-home meter

A whole-home meter sees everything in the house, so one hour says little. Over many hours, the hours the compressor ran use more than the hours it did not, and that difference is its draw.

Set **Whole-home energy statistic** to the statistic ID your Energy dashboard uses for grid consumption. It can be an energy sensor (`sensor.grid_energy`) or a utility integration's own statistic (`provider:meter_consumption`). It must have hourly values.

- **What is learned:** the compressor's draw in each outdoor temperature band, for heating and cooling; the backup heat size; and a term for each [appliance](#appliances) you have configured, so its use is not counted as the heat pump's.
- **How long it takes:** it needs a week of days and 30 hours of the system running. At install the days already replayed from your recorder count, and the meter's own history is read back to cover them, so the first result can come within hours if the system has been running. A [thermostat history import](services.md#heatpump_optimizerimport_thermostat_history) adds every day of the export, up to 800 days back as far as the meter's statistic reaches. A band with little running is combined with its neighbour.
- **Between bands:** the draw at a given outdoor temperature is read off a line through the bands, not a step at each edge.
- **Late and revised meters:** the meter is checked hourly and its last seven days are re-read each time. A day is used once its readings stop changing, so a utility that publishes a day late or corrects an hour afterwards is handled. Days with missing or zero-padded hours are left out.
- **Meter clocks:** if a month's readings line up with the runtime better an hour earlier or later, that month is shifted.
- **What it cannot separate:** a large load with no entity, such as a clothes dryer, cannot be given its own figure. Its hours are found and set aside instead (see the review below), so they do not change what is learned.

The result is the **Power draw** view of the panel's house chart and in the attributes of the **HVAC power** sensor.

#### The meter's review of backup heat

A strip kit draws about three times what the compressor does, so an hour of it shows on a whole-home meter. Once a day's readings arrive, usually the next morning, each heating hour is compared with what the house used in hours that could not have had strips (little heating, or mild outside), allowing for the household's usual pattern by hour of day.

| What reported the hour | What the review does |
|------|--------------|
| The thermostat's own equipment report, or an imported thermostat history | Nothing. It is taken at its word. |
| A sensor or the duct probe said strips ran | Kept if the meter shows the energy. Dropped if the meter shows under half of it. A flag of a few minutes is too small to judge and is kept. |
| A sensor or the duct probe said no strips | Changed only when the meter shows at least half a strip kit's worth of extra energy. Smaller excess is listed as possible and changes nothing. |
| Nothing was watching | Estimated from the meter. |

The fit is then made on the reviewed hours, so a false strip run no longer drags the strip size down or the cold-weather compressor draw up. The signal's own record is kept beside the review. The **Meter review by day** drawer under the panel's house chart lists each day's split into heat pump, backup heat and everything else, with what was dropped or found.

The review and the fit check each other. After the fit, every hour is compared with what the fit and the household's usual pattern expect, and an hour that is far off (by about 2.5 kWh, or 30% of the strip size for an hour with strips) is set aside. The fit is then made again without those hours, and the two repeat until they agree. So a dryer that runs while the strips are on is seen as an hour that used more than strips draw: its strip time still counts, the Meter review card notes the extra energy, and the hour teaches the strip size nothing. The same goes for a dryer, oven or car charger in any other hour, heating, cooling or idle. About 1 hour in 100 is set aside in an ordinary year.

Strip time is only added where strips are known to run. Once 20 hours of backup heat are on record from the thermostat or confirmed by the meter, the review notes the outdoor temperature nearly all of it ran below. Extra energy in a warmer hour than that is listed as possible and is not counted as strips.

Limits: a clothes dryer or oven running in a cold hour while the heat is on, with no strips reported, can still look like strips, which is why adding strip time takes more evidence than removing it. Where nothing watches for strips at all, the strip size stays at the configured figure, since hours estimated with that size cannot also teach it. Estimated hours are the `estimated_from_meter_hours` attribute of **Backup heat energy** and are not added to that sensor's total.

### Electricity rate and time-of-use

The rate is read every five minutes and kept hour by hour, so the twin prices each hour's energy at that hour's rate. A rate entity that changes through the day (a utility integration, Octopus Agile, Nord Pool) works as it is.

A fixed time-of-use tariff is entered under **Configure → Data sources → Time-of-use rates**. The flat rate under Meter, price and carbon is the price outside the windows. Then:

| Field | Meaning |
|-------|---------|
| **Peak rate**, **Peak starts**, **Peak ends**, **Peak days** | The expensive window. An end before the start runs past midnight. Days are every day, weekdays or weekends. |
| **Off-peak rate**, **Off-peak starts**, **Off-peak ends** | An optional cheap window, every day. Where the two overlap, peak wins. |
| **Plan around expensive hours** | On by default. See below. |

A window with a rate but no hours (or hours but no rate) is refused. Clear all three fields to remove a window. A rate entity, when one is set, wins over these windows for the hour in progress; the windows price the hours ahead unless the entity carries its own price forecast.

#### Prices for the hours ahead

The plan and the Today chart need a price for each of the next 24 hours. They come, in order, from:

1. **The rate entity's forecast attributes**, where it has them: Nord Pool's `raw_today` and `raw_tomorrow`, Octopus Agile-style `rates`, or a list under `forecast`, `forecasts` or `prices`, each row with a start time and a value. Half-hourly rows are averaged to the hour. A series whose unit disagrees with the entity's state (cents against dollars) is rescaled to it, and one that cannot be reconciled is ignored.
2. **The time-of-use windows** above.
3. **The current rate**, for every hour, when neither is there. Prices then do not vary and the plan ignores them.

#### Planning around expensive hours

When the next day's prices differ by 10% or more, the planner finds the expensive blocks (hours priced in the top 40% of the day's range, the two largest blocks) and tries pre-heating or pre-cooling 1 to 4 hours ahead of each, 1 to 3°F into your comfort range, so the system coasts through the block. Candidates are ranked by comfort first and then by the day's cost, and a shift is used only when it makes the day at least 3% cheaper than the flat schedule without leaving comfort. It often uses slightly more kWh and costs less. The **Planner options** drawer under the panel's timeline shows each candidate's cost, and the chart shades the costly hours.

With one price all day nothing changes: the plan is ranked by energy as before. Turn **Plan around expensive hours** off to keep that behavior on a time-of-use tariff. Like every plan, this one only reaches the thermostat while control is on.

The older way still works: a time-of-use tariff written as a template sensor and used as the rate entity. This one charges 0.35 per kWh from 4 PM to 9 PM on weekdays and 0.12 per kWh at all other times. Add it to `configuration.yaml`, restart, and pick it as the **Electricity rate entity**. A template sensor has no price forecast, so enter the same windows under Time-of-use rates if you want the plan to see them:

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

`now().weekday()` is 0 for Monday through 6 for Sunday, and `now().hour` is 0 to 23 in your local time. Use your own currency in the unit. The integration reads the number as money per kWh in Home Assistant's currency. A template that uses `now()` is re-rendered every minute.

### Carbon intensity

The CO₂ sensor is converted by its unit:

| Unit | Read as |
|------|---------|
| g/kWh, kg/MWh, or no unit | g/kWh as it is |
| kg/kWh, t/MWh | × 1,000 |
| lb/MWh | × 0.4536 |
| ppm, %, anything else | Refused |

An indoor air CO₂ sensor (ppm) or a fossil-fuel share (%) is not an intensity and is ignored. A reading above 2,000 g/kWh is also refused. When the sensor has no usable reading, the **Fixed carbon intensity (g/kWh)** is used if you set one.

The intensity is kept hour by hour like the rate, and the twin's CO₂ figures weigh each hour's energy by that hour's intensity.

## House and equipment

**Configure → House and equipment**

| Field | Where to find it | Effect |
|---|---|---|
| **Home size (sq ft)** | Listing, property tax record or floor plan | Seeds the thermal mass, and the envelope loss figure derived from it, reported with the **Thermal time constant** diagnostic |
| **Heat pump size (tons)** | Outdoor unit nameplate, permit, or installer paperwork | Derives rated power draw (see [Meter, price and carbon](#meter-price-and-carbon)) |
| **Backup heat** | Thermostat wiring label (`W2`/`E`), air handler label | `electric_strip` (or the default `unknown`) creates the backup heat entities. `none`, `gas` or `oil` leaves them out |
| **Backup heat size (kW)** | Air handler nameplate (for example a "10 kW" strip kit) | The strips alone, not the compressor with them. Used until a size is learned from a whole-home meter |
| **Backup heat sensor** | A binary sensor or `input_boolean` you provide | Says when backup heat runs, for thermostats that do not report it |
| **Supply duct temperature sensor** | A temperature sensor in the supply duct | Detects backup heat from the supply air. See below |
| **Reference heat setpoint (°F)** | Your choice (default 72°F) | The fixed heat setpoint the twin compares your house against |
| **Reference cool setpoint (°F)** | Your choice (default 72°F) | The fixed cool setpoint the twin compares your house against |
| **Thermostat: no backup heat above** | The thermostat's installer settings (Ecobee: Aux Heat Max Outdoor Temperature) | The twin and the forecast use no backup heat when it is warmer than this outside. Blank: learned from when strips have run |
| **Thermostat: no compressor below** | The thermostat's installer settings (Ecobee: Compressor Min Outdoor Temperature) | Below this the strips heat alone |
| **Thermostat's outdoor reading at night** | Compare the outdoor temperature your thermostat shows before dawn with your own sensor | How many degrees colder the thermostat's reading is after dark. Both thresholds are judged on its reading |

Every field can be left blank. The profiler learns from observed temperatures whatever is entered here. The specs mainly set the energy figures.

Backup heat is detected from the first source that answers:

1. **The thermostat**, if it reports its running equipment. The Ecobee cloud integration does (`equipment_running`); HomeKit and most Z-Wave thermostats do not. Home Assistant's climate model has no backup heat state of its own.
2. **The backup heat sensor** you chose.
3. **The supply duct sensor.**

The **Backup heat running** sensor's `source` attribute says which one is in use.

The duct sensor works by learning the supply temperature with the compressor alone, separately for each 10°F of outdoor temperature. Strips are reported while the duct sits 12°F or more above that, until it falls back. Where the probe sits decides the absolute numbers, so there are no fixed thresholds: on the development house the compressor alone gives about 79°F and strips hold about 102°F. The level comes from your recorder history when the integration starts, or from at least three heating runs. Defrost cycles, when the supply air drops for a few minutes and climbs back, are left out of it. Readings outside 20 to 160°F are treated as a failed probe.

Intervals with backup heat are learned as their own mode, in live measurements and in the history replay. See [Backup heat learner](math.md#backup-heat-learner).

Changing the reference setpoints re-runs the twin's reference comparison on the days it still has inputs for.

### The thermostat's own thresholds

The three thermostat fields are optional, and shown in the temperature unit Home Assistant uses. Enter them when you know them: after a thermostat is reset or its thresholds are changed, a setting takes effect at once, where learning the new behavior from backup heat runs takes most of a winter. Days imported from an export keep the rule their own strip runs taught, since the thermostat may have been set differently then. Days the integration recorded are run again when a threshold changes.

The night offset is for thermostats with no outdoor sensor of their own. They read the outdoor temperature from a weather service, which after dark is often a few degrees colder than a sensor near the house. Leave it blank if your thermostat has an outdoor sensor.

### What is learned about your thermostat

The twin simulates your thermostat as well as your house, and a wrong thermostat puts backup heat in the wrong hours. These are learned from your own heating runs, from the live cycle and from an [imported export](services.md#heatpump_optimizerimport_thermostat_history):

| Learned | From | Until then |
|---|---|---|
| How far below the setpoint it starts the compressor, and where it stops | 20 compressor starts and stops | Half the differential either side of the setpoint |
| How much lower it reads than the house while the compressor runs alone | 10 runs of 15 minutes or more | No difference |
| How early it starts for a scheduled step: the degrees per hour it allows itself, from its last 5 early starts, so a reset or a change of season is followed within days | 3 early starts in the last 60 days | The time the heat pump should need in that weather, up to 6 hours |
| Whether strips go off ahead of the compressor, and how close to the setpoint | 8 strip runs | Strips stay until the call for heat ends |
| How long the compressor runs before strips come in, how warm it can be outside, and the gap to the setpoint | About 10 strip starts | 30 minutes and 1.5°F once a strip threshold is entered; near the balance point otherwise |
| How much more slowly the compressor heats in cold, humid hours (28 to 38°F, 75% humidity or more), when the outdoor coil frosts | 12 humid and 12 dry hours with an outdoor humidity reading | No difference |

The panel's **Model vs. meter by day** drawer, under Accuracy, shows whether the twin's strip hours agree with the real ones.

## Comfort range

**Configure → The plan → Comfort range**

| Setting | Default | What it does |
|---------|---------|--------------|
| **Comfort range** | 72–78°F cooling, 62–70°F heating | The band the plan stays in. The plan holds the edge of the band on most days and pre-conditions toward the other end only when the simulation shows that it pays. A wider range leaves more room. |
| **Safety limits** | 45°F minimum, 90°F maximum | Absolute limits. They are never crossed, including when away or during demand response. |

Comfort ranges and setpoints are thermostat numbers. The integration compares them with what the thermostat would read, which can differ from the room average. See [Indoor temperature: H + b](#indoor-temperature-h--b).

## Sleep schedule

**Configure → The plan → Sleep schedule**

With **Use a sleep schedule** on, these bounds replace the daytime range during the sleep window.

| Setting | Default |
|---------|---------|
| **Sleep starts** | 10:00 PM |
| **Sleep ends** | 7:00 AM |
| **Cooling range** | 70–76°F |
| **Heating range** | 60–66°F |

Sleep bounds apply only when someone is home. If the house is empty during the sleep window, the away range is used. With [thermostat profile control](#thermostat-profile-control) on, the thermostat is also set to its away profile in that case.

### Morning warm-up

When the sleep heating minimum is below the daytime heating minimum, **Morning warm-up** sets how the heat setpoint returns to the daytime minimum. A heat pump delivers the least heat in the coldest hours, so the choice is a trade between comfort and energy.

| Morning warm-up | What it does | Trade-off |
|-----------------|--------------|-----------|
| **Warm by a set time** (default) | Holds the sleep minimum as long as possible, then starts the warm-up in time for the house to reach the daytime minimum by the time you set. The start is sized by simulating the forecast, so cold mornings start earlier. | Comfort first. Costs more on cold mornings, because the heat pump works through the coldest hours. |
| **Hold and wait** | From the end of sleep, holds an interim temperature. Raises it to the daytime minimum once the forecast outdoor temperature reaches a threshold, or at the time you set at the latest. | Energy first. The house reaches full temperature later in the morning. |
| **Step up when sleep ends** | The setpoint jumps to the daytime minimum at sleep end, like a plain thermostat schedule. | No optimization. |

| Setting | Default |
|---------|---------|
| **Weekday time** | 9:00 AM |
| **Weekend time** | 9:00 AM |
| **Interim temperature** | Halfway between the sleep and daytime minimums |
| **Outdoor temperature to finish at** | 35°F |
| **Avoid backup heat at warm-up** | On |

The times mean "be warm by" in the first mode and "start the final warm-up no later than" in the second. A warm-up that has started is not undone by a later re-plan, and it survives a Home Assistant restart. The current plan is in the `morning_recovery` attribute of the **Plan** diagnostic sensor. Morning warm-up applies to heating only, and only when someone is home.

#### Backup heat at warm-up

A deep night setback can cost more than it saves. The warm-up is a long compressor run in the coldest hour, which is what makes a thermostat bring in backup heat.

With **Warm by a set time** and **Avoid backup heat at warm-up** on, the planner first simulates the night with your sleep heating minimum. If that plan is expected to use backup heat, it also simulates:

- holding the house warmer overnight, halfway to the daytime minimum and at the daytime minimum, never above the sleep heating maximum
- a warm-up that climbs a little each hour, when your thermostat has been seen to bring strips in at once on a large gap to the setpoint. The step stays half a degree under that gap.

The cheapest plan in kWh is used, and only if it saves at least 0.5 kWh against your configured setback. Turning the option off keeps your setback as configured. The expected strip minutes are still shown.

The planner knows when strips come in from the rule the twin learns from your own strip starts: how long the compressor had run, how warm it can be outside, and the gap to the setpoint. It needs about ten strip starts first. Until then it only expects strips near the balance point.

## Presence and away

**Configure → The plan → Presence and away**

| Setting | Default | What it does |
|---------|---------|--------------|
| **Presence entities** | none | People, binary sensors or device trackers that say whether someone is home |
| **Delay before away (minutes)** | 5 min | How long after the last one reports away before the house counts as empty |
| **Away: widen the range by** | 4°F | How much wider the comfort range gets when everyone is away |
| **Other zones that count as home** | none | Zones that count as home (see below) |

### Zone-aware presence

A person counts as home only in Home Assistant's `home` zone. To count other zones as home, add their names under **Other zones that count as home**. A larger neighborhood zone is useful because GPS updates often report it before the home zone.

Separate several names with commas (`Lake Monticello, Neighborhood`). Matching ignores case.

## Control behavior

**Configure → The plan → Control behavior**

| Setting | Default | What it does |
|---------|---------|--------------|
| **Aggressiveness** | Balanced | Conservative works in the inner 60% of your comfort range. Aggressive re-plans twice as often. |
| **Pause after a manual change (hours)** | 2 hours | How long control stays off after you change the thermostat by hand |
| **Replan every (hours)** | 4 hours | How often the plan is rebuilt from the latest forecast (1 to 8 hours) |
| **Largest setpoint change per hour** | 4°F per hour | Limits how fast the setpoint may move |

## Calendars and pre-conditioning

**Configure → Extras → Calendars and pre-conditioning**

Calendar entities can be used to predict when people are home or away. Add one calendar per household member.

- Events matching **Away keywords** (for example "Office", "In-Person") mean away.
- Events matching **Home keywords** (for example "WFH", "Remote") mean home. They are under **Show more calendar settings** and are only useful if the default mode with no event is away.
- The comfort range widens when everyone is away, and the house is brought back before the first person is expected home. **Ready this long before arrival (minutes)** (15 minutes by default) is how early the house should be ready.

With calendars configured, the **Occupancy forecast** and **Pre-conditioning** entities are created.

### Departure-aware pre-conditioning

Turn on **Set up departure profiles** to pair each person with:

- **Departure zone**: the zone to watch, usually their work zone
- **Travel time sensor**: commute time in minutes, for example from Waze or Google Maps

Within the **Watch for departure this long before an event ends (minutes)** (60 minutes by default) before the arrival the calendar predicts, each person's departure zone is checked. When they leave it, their travel time gives a new arrival time. If that is sooner, the house is re-planned to be ready by then.

## Thermostat profile control

**Configure → Extras → Thermostat profile control**

Many thermostats (Ecobee, Nest, Honeywell) have comfort profiles such as home, away and sleep. With **Set the thermostat's profile** on, the integration sets the profile from presence and time of day. This replaces a separate automation that sets the profile.

| Condition | Profile set |
|-----------|-------------|
| Everyone leaves | Away |
| Someone arrives (before the cutoff time) | Home |
| Someone arrives (after the cutoff time) | Sleep |
| Sleep schedule active and someone home | Sleep |
| Sleep schedule active and nobody home | Away |

| Setting | Default | Description |
|---------|---------|-------------|
| **Set it with** | Select entity | A `select.*` entity (Ecobee) or `climate.set_preset_mode` (other thermostats) |
| **Profile select entity** | none | The entity that sets the profile, for example `select.my_ecobee_current_mode` |
| **Home, away and sleep profile names** | home, away, sleep | Your thermostat's own names for them |
| **Arrivals after this time get the sleep profile** | 9:30 PM | Arrivals after this time get the sleep profile |
| **Use away at night when nobody is home** | On | Uses away in place of sleep when the house is empty at night |
| **Delay before away while the system runs (minutes)** | 10 min | If the system is running when it is time to switch to away, wait this long for the cycle to finish |

Profiles change as soon as a person entity changes state, without waiting for the five-minute cycle. Profile control only acts while the Control switch is on.
## Appliances

**Configure → Extras → Appliances**

Equipment that heats or cools the living space, such as a heat pump water heater or a dryer, can be listed so its effect is reported. Each appliance has these fields:

| Field | What it is |
|-------|------------|
| **Name** | A short name for the appliance |
| **State entity** | Anything that says whether it is running: a binary sensor, switch, water heater, sensor, or a `select` such as a mini-split's mode |
| **Active states** | The state values that mean running (for example `on`, `compressor_running`) |
| **Power draw (W)** | The main input. Thermal impact is worked out from it |
| **Thermal factor (BTU/W)** | 3.412 for an appliance fully inside the house (all of its electricity becomes heat), negative for one that cools the room (about −9.14 for a heat pump water heater). Presets fill this in. |
| **Power sensor** (optional) | A live reading, for example from a smart plug |

Configured appliances get one diagnostic, **Appliance heat** (BTU/hr), with the active ones as an attribute. Their heat is not subtracted from what the model learns. An appliance's state over the next day cannot be forecast, so its average effect stays in the measured drift.

With a [whole-home energy statistic](#learning-the-power-draw-from-a-whole-home-meter) set, each appliance also gets its own term when the heat pump's draw is learned. That makes it worth listing a large load outside the house too, such as a workshop mini-split, with a thermal factor of 0.

Backup heat is not an appliance and needs no entry here. See [House and equipment](#house-and-equipment).

## Wet room sensors

**Configure → Extras → Wet room sensors**

Bathrooms and laundry rooms jump in temperature during showers or dryer runs (typically +5–6°F for 3–4 hours). Pair the temperature sensor in such a room with a humidity sensor in the same room. When humidity rises past 65% RH, both are left out of the indoor averages until it drops below 55% RH.

The other room sensors keep counting, and H does not step when the pair leaves or returns, because each sensor's usual difference from the house is kept. If the squelched sensor is the only room sensor, the thermostat's reading is used until it returns.

