# Configuration

[Back to the README](../README.md)

Everything here is optional. After setup, open **Settings → Devices & Services → Heat Pump Optimizer → Configure**. Changes apply when you save them: the integration reloads itself and keeps what it has learned.

## Initialization Modes

| Mode | Description |
|------|-------------|
| **Learn automatically** | Starts with conservative defaults and learns from thermostat readings. Providing tonnage and sqft reduces convergence from weeks to days. History bootstrap replays recorder data on first startup for immediate progress. |
| **Restore exported model** | Loads a previously exported model via the `export_model` service (immediate) |

## Optional Sensors

None of these are required. Each one improves accuracy or unlocks additional features:

| Sensor | What it improves |
|--------|-----------------|
| Outdoor temperature | Direct measurement instead of forecast-derived values |
| Outdoor humidity | Wind chill and wet-bulb adjustments for COP modeling |
| Wind speed | Infiltration-adjusted heat loss estimates |
| Solar irradiance | Direct irradiance measurement for solar gain (highest priority in irradiance hierarchy) |
| UV index | Smooth, hourly irradiance proxy — blended with cloud cover for more accurate solar modeling than cloud cover alone |
| Barometric pressure | Atmospheric pressure corrections to COP |
| Indoor temperature (multi) | A whole-house average that the model learns from, forecasts and plans against (see the note below) |
| Indoor humidity | Humidity-adjusted apparent temperature for comfort |
| HVAC power | Actual power draw for energy accounting (otherwise uses a default wattage) |
| Solar production | Net energy calculations — subtracts self-consumed solar |
| Grid import | Track grid-purchased energy separately |
| CO₂ intensity | Carbon-aware optimization — shift runtime to cleaner grid hours |
| Electricity rate | Cost-aware optimization — shift runtime to cheaper hours |
| Attic temperature | Boundary heat transfer through ceiling; duct efficiency correction (see below) |
| Crawlspace temperature | Boundary heat transfer through floor; improves winter heat loss modeling |
| Supply duct temperature | Native aux heat detection for thermostats that don't report it (e.g., Ecobee via HomeKit). See below |
| Door/window contact sensors | Infiltration scaling -- the profiler skips observations while open, to avoid recording an open window as building behaviour |

Indoor sensors are averaged together with the thermostat's own temperature, and the model learns from, forecasts and plans against that average instead of the thermostat alone. The thermostat still acts on its own reading, and comfort ranges and setpoints are thermostat numbers, so the average is shifted by the long-run difference between the two (a running mean over about a day). The result moves like the whole house and reads like the thermostat. The **Indoor Temp Source** sensor shows the model's temperature, the thermostat's, and the offset between them.

If one of the indoor sensors is the thermostat's own (an entity on the same device as the thermostat), it is used in place of the thermostat's reading and counted once. A sensor that stops changing is kept for 3 hours; one that reports unavailable is left out, and learning skips the step that its leaving or returning puts in the average. With three or more readings, one that is more than 6°F from the median is left out until it has been back in line for an hour, and a cycle in which one sensor jumps more than 1°F while the others hold still is not learned from. With no room sensors configured the model uses the thermostat's reading.

With only the fan running (no heating or cooling), the air at the thermostat is swapped for air from the rest of the house and its reading moves toward the rooms, then comes back after the fan stops. That is not the house changing temperature. While the fan runs alone, and for 30 minutes after, the thermostat is taken to sit where it last sat relative to the rooms in still air, and the offset is not updated. The **Indoor Temp Source** sensor's `thermostat_held` attribute is true while this is in effect. With no room sensors those cycles are not learned from.

The history replay builds the same average from whatever history each sensor has. After changing the sensor list, the `reset_model` service gives the model a clean start on the new signal.

## Comfort and Safety Ranges

- **Comfort range** (e.g., 70–78°F for cooling) — The optimizer works within this band, pre-cooling toward one end during efficient hours and coasting toward the other. Wider range = more flexibility.
- **Safety limits** (e.g., 50°F min, 85°F max) — Absolute guardrails, never exceeded.

## HVAC System Specifications

The integration asks for a few optional system specs during initial setup. Every field can be left blank -- the profiler converges quickly regardless. Providing them seeds the energy accounting with accurate values from day one, and floor area seeds the thermal-mass figure used to convert appliance heat into degrees per hour.

| Field | Where to find it | Effect |
|---|---|---|
| **Home conditioned area (sq ft)** | Listing, property tax record, or floor plan | Seeds air thermal capacitance (`C_air`); a 1,000 ft² condo and a 4,000 ft² house have 4× different thermal mass |
| **System tonnage** | Outdoor unit nameplate, HVAC permit, or installer paperwork | Derives rated power draw for energy accounting |
| **Aux / emergency heat type** | Thermostat wiring label (`W2`/`E`), HVAC documentation, or air handler label | `electric_strip` enables strip-heat BTU accounting when no power sensor is present (see below); `gas`/`oil` flags heat as non-electric for cost modeling |
| **Aux heat capacity (kW)** | Air handler nameplate (e.g., "10 kW" strip kit) | Provides an accurate BTU estimate for each aux heating interval when no circuit power meter is configured |

**Advanced -- available in the Energy options step after initial setup:**

| Field | Where to find it | Effect |
|---|---|---|
| **SEER / SEER2 rating** | Unit nameplate, EnergyGuide label, or manufacturer spec sheet | Combined with tonnage, derives rated power draw: `W_rated = (tons × 12,000) / SEER`. Overrides the 3,500 W flat default for all cost and savings calculations |
| **Rated watts (override)** | Clamp meter reading, or nameplate if labeled | Direct override of the derived estimate; highest priority in the power chain |
| **Cooling power draw** | Clamp meter reading during cooling | Measured power during cooling mode. Overrides the spec-derived default. Useful if you've measured actual draw and want to account for resistive losses or duct leakage |
| **Heating power draw** | Clamp meter reading during heating | Measured power during heat pump heating mode. If not set, defaults to 115% of cooling watts |

**Mode-aware power estimation** -- When no live HVAC power sensor is configured, the integration estimates power draw based on the current HVAC mode:

| HVAC Mode | Power Source |
|---|---|
| Cooling | Cooling watts (configured, or derived from tonnage/SEER) |
| Heating (heat pump) | Heating watts (configured, or cooling watts x 1.15) |
| Aux/emergency heat | Aux heat capacity (kW) from system specs |
| Fan only | 300 W (blower fan only) |
| Idle/off | 0 W |

This replaces the need for a manual template sensor that maps `hvac_action` to wattage. If you have a clamp meter or smart plug providing a live power sensor, it always supersedes all estimates regardless of mode.

## Solar Panels

The **Solar Panels** configuration tab (Options → Solar Panels) lets you configure solar production entities and, optionally, panel specifications for deriving solar irradiance from production data.

| Field | Description |
|---|---|
| **Solar production sensor** | Entity reporting current panel output in watts |
| **Grid import sensor** | Entity reporting current grid import in watts (for net energy tracking) |
| **Solar export rate** | Entity reporting feed-in tariff rate in $/kWh |
| **Total panel area** | Combined surface area of all panels (auto-calculated if per-panel specs are provided). Displayed in your HA unit system (ft² or m²) |
| **Number of panels** | Count of installed panels |
| **Area per panel** | Surface area of a single panel |
| **Efficiency coefficient** | Panel conversion efficiency (0.05–0.35). Modern residential panels are typically 0.18–0.22 |

When both a production sensor and panel specs (area + efficiency) are configured, the optimizer derives solar irradiance: `W/m² = production / (area × efficiency)`. This derived irradiance is used in the [irradiance hierarchy](faq.md#the-irradiance-fraction-hierarchy) as priority 2 — better than UV/cloud estimates but superseded by a dedicated irradiance sensor if you have one.

If per-panel area and count are both provided, they take precedence over the total area field (total is auto-calculated on save).

## Auxiliary Appliances

Equipment that impacts indoor temperature -- such as a heat pump water heater extracting heat from conditioned air, or a dryer adding heat -- can be modeled so the profiler skips contaminated observations rather than recording an appliance cycle as building behaviour.

> **Aux/emergency heat (resistive strips)** is handled separately and requires no manual configuration. The integration automatically learns your heat pump's baseline power draw from observed non-aux heating intervals, then uses the difference between measured circuit watts and that learned baseline to compute how much heat the resistive strips are actually producing each interval. That derived BTU value (`Q_aux_resistive`) is accounted as a known exogenous load. See [Aux Heat Learner](math.md#aux-heat-learner) in the Math section for the full derivation.

Configure appliances in **Configure → Auxiliary Appliances**. Each appliance needs:

- **State entity** — Any HA entity that indicates whether it's running (binary_sensor, switch, water_heater, sensor)
- **Active states** — What state values mean "running" (e.g., `on`, `Compressor Running`)
- **Thermal impact** — BTU/hr when active (negative for cooling, e.g., -4000 for a HPWH; positive for heating, e.g., +3000 for a dryer)
- **Estimated watts** (optional) — Fallback power draw for energy accounting when no real-time power entity is available
- **Power entity** (optional) — A sensor reporting real-time W or kW (e.g., a smart plug)

The profiler automatically skips observations while appliances are active to prevent corrupting its performance bins.

## Time-of-Use Rate Schedule

If your utility charges different rates by time of day:

```yaml
tou_schedule:
  - days: [0, 1, 2, 3, 4]  # Mon–Fri (0=Monday, 6=Sunday)
    start_hour: 16
    end_hour: 21
    rate: 0.35             # $/kWh — peak rate
  - days: [0, 1, 2, 3, 4, 5, 6]
    start_hour: 0
    end_hour: 16
    rate: 0.12             # $/kWh — off-peak
```

Hours use 0–23. First matching period wins. Unmatched hours fall back to `electricity_flat_rate` or the rate entity.

## Calendar and Occupancy

The optimizer can read calendar entities to predict when you're home or away:

- Events matching **home keywords** (e.g., "WFH", "Remote") → home
- Events matching **away keywords** (e.g., "Office", "In-Person") → away
- Comfort range widens when away; pre-conditions before expected return

### Zone-Aware Presence Detection

By default, the integration treats person entities as "home" only when they're in the HA `home` zone. If you have additional zones configured (e.g., a neighborhood zone for faster GPS-based detection), you can add their names in **Configure → Presence & Away → Additional home zone names**.

For example, adding `Lake Monticello` means `person.gerald` will be treated as home when they're in either the `home` zone or the `Lake Monticello` zone. This gives you faster, more reliable presence detection -- GPS updates can detect you entering a larger neighborhood zone before narrowing to the home zone.

Multiple zone names can be comma-separated (e.g., `Lake Monticello, Neighborhood`). Matching is case-insensitive.

### Thermostat Profile Control

Many smart thermostats (Ecobee, Nest, Honeywell) have built-in comfort profiles -- home, away, sleep -- that apply their own setpoints and behaviors. Without this feature, you'd need a separate automation to switch profiles based on presence, which can conflict with the optimizer's setpoint control.

Enable **Thermostat Profile Control** in the options menu to let the integration manage your thermostat's comfort profile directly. The integration sets the profile based on occupancy state and time of day, then optimizes setpoints within that profile's context.

**How it works:**

| Condition | Profile set |
|-----------|-------------|
| Everyone leaves | Away |
| Someone arrives (before cutoff time) | Home |
| Someone arrives (after cutoff time) | Sleep |
| Sleep schedule active + someone home | Sleep |
| Sleep schedule active + nobody home | Away |

**Configuration** (in **Configure → Thermostat Profile Control**):

| Setting | Default | Description |
|---------|---------|-------------|
| **Profile control method** | Select entity | Controls profiles via a `select.*` entity (Ecobee) or via `climate.set_preset_mode` (other thermostats) |
| **Profile select entity** | -- | The entity that controls your thermostat's mode (e.g., `select.my_ecobee_current_mode`) |
| **Home/Away/Sleep profile names** | home/away/sleep | Map to your thermostat's actual profile names |
| **Arrival sleep cutoff** | 9:30 PM | Arrivals after this time get the sleep profile instead of home |
| **Override sleep to away** | Yes | When nobody is home during the sleep window, use away instead of sleep |
| **Away transition delay** | 10 min | If the HVAC is actively running when transitioning to away, wait this long to let the cycle complete |

Profile updates happen immediately when a person entity changes state (not just on the 5-minute update cycle), so transitions are responsive to GPS and zone events.

This replaces standalone automations that control your thermostat's comfort mode based on presence. The integration coordinates profile selection with its own setpoint optimization, eliminating conflicts between the two.

### Departure-Aware Pre-conditioning

For more precise timing, add departure profiles in the Schedule options step pairing each person with:

- **Departure zone** -- The HA zone to monitor (typically `zone.home`)
- **Travel time sensor** -- Commute time in minutes (e.g., Waze or Google Maps)

When configured, if a calendar event shows "Office" at 9:00 AM and the travel sensor reads 25 minutes, the optimizer ensures comfort through ~8:35 AM, then relaxes when you leave.

## Room-Aware Sensing

When multiple indoor temperature sensors are configured with area assignments:

| Mode | Behavior |
|------|----------|
| **Equal** | All sensors averaged equally (default) |
| **Occupied only** | Only rooms with detected motion contribute |
| **Weighted** | Occupied rooms get higher weight (default 3×), unoccupied rooms still contribute |

## Sleep Schedule

If you prefer different temperatures at night, enable the sleep schedule in **Configure → Sleep Schedule**. During the configured sleep window, the optimizer uses tighter comfort bounds instead of the standard daytime range.

| Setting | Default |
|---------|---------|
| **Sleep start** | 10:00 PM |
| **Sleep end** | 7:00 AM |
| **Cooling range** | 70–76°F |
| **Heating range** | 60–66°F |

Sleep bounds only apply when someone is home. If the house is unoccupied during sleeping hours, the normal away-mode comfort range is used instead. When thermostat profile control is enabled, the integration also sets the thermostat's profile to "away" (not "sleep") when nobody is home during the sleep window.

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

The times mean "be warm by" in the first mode and "start the final warm-up no later than" in the second. Once a warm-up has started it is not undone by a later re-plan, and it survives a Home Assistant restart. The current plan is shown in the `morning_recovery` attribute of the Optimization Schedule sensor. Morning warm-up applies to heating only and only when someone is home.

## Wet Room Squelch

Bathrooms and laundry rooms cause large temperature spikes during showers or dryer use (typically +5–6°F lasting 3–4 hours). These spikes corrupt the thermal model if included in the indoor average.

**Wet Room Squelch** pairs a temperature sensor with a co-located humidity sensor. When humidity exceeds the activation threshold, the temperature and humidity sensors are excluded from indoor averages until humidity recovers.

| Parameter | Value |
|-----------|-------|
| **Activation threshold** | 65% RH |
| **Deactivation threshold** | 55% RH (hysteresis) |

Configure in **Configure → Advanced → Wet Room Squelch**. Select the temperature sensor to squelch and the humidity sensor that triggers squelching. When squelched, other indoor sensors and the thermostat continue contributing normally. If the squelched sensor is the only indoor sensor, the integration falls back to the thermostat reading.
