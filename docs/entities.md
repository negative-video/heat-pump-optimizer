# Entity reference

[Back to the README](../README.md)

All entities belong to one device, named after the entry, on **Settings → Devices & Services → Heat Pump Optimizer**.

Entities are listed in two groups. Everyday entities are what a dashboard or an automation usually needs. Diagnostics give more detail, and three of them are disabled by default. Enable those on the entity's settings page.

Entities for features that are not set up are not created. An install with only a thermostat and a weather source has 36 entities: 17 everyday and 19 diagnostic. It has 37 if the thermostat reports humidity, and 31 if the auxiliary heat type is `none`, `gas` or `oil`. See [Entities that need a feature](#entities-that-need-a-feature).

Temperatures follow your unit system. Temperature differences and rates (forecast error, the thermostat offset, heating and cooling rates) are published in your unit as differences (1°F = 5/9°C). Money is in Home Assistant's currency.

On upgrade, each entity keeps its entity ID, including where the display name changed. Entities that no longer exist are removed from the registry. The [changelog](../CHANGELOG.md) lists them.

## Everyday entities

| Entity | Type | What it shows |
|--------|------|---------------|
| **Control** | Switch | On: the integration sets the thermostat. Off: monitor only (the integration learns, forecasts and tracks energy, and does not change the thermostat). Always present. Applies at once. |
| **Status** | Sensor | What the integration is doing: one of [five states](#status). |
| **Target setpoint** | Sensor | The setpoint the house is held to now. With control off it is the thermostat's own; with control on, the plan's. |
| **Next change** | Sensor | The next setpoint change in words, for example "Target 68°F at 6:30 AM". With control off it is the thermostat's own next change; with control on, the plan's. |
| **Indoor temperature** | Sensor | The house on the thermostat's scale (H + b), which is the temperature the forecast and the plan use. With no room sensors, the thermostat's own reading. |
| **Feels-like temperature** | Sensor | Indoor temperature adjusted for indoor humidity (the NWS heat index). With room-aware sensing set to weight occupied rooms, the weighting applies to this entity only. Created with an indoor humidity sensor or a thermostat that reports humidity. |
| **HVAC energy** | Sensor | All-time HVAC energy in kWh, counted whether control is on or off. Use it in the Energy dashboard. |
| **Heat pump energy** | Sensor | The same total without strip heat. |
| **Strip heat energy** | Sensor | All-time strip heat energy in kWh. Created when the auxiliary heat type is electric strip or left at unknown. |
| **HVAC power** | Sensor | What the system draws now, in watts: a power sensor's reading, else the draw learned from the whole-home meter at the current outdoor temperature, else the rated figure. |
| **Optimizer savings (30 days)** | Sensor | The twin's figure for the kWh saved by the integration's control over its last 30 usable days. [Details](#the-twins-figures). |
| **One degree, energy today** | Sensor | The kWh one more degree of comfort costs today (warmer in winter, cooler in summer). |
| **Cost of one degree today** | Sensor | The same in money. Created with a rate entity or a flat rate. |
| **Learning progress** | Sensor | The profiler's confidence as a percentage, lightly smoothed. |
| **Controlling thermostat** | Binary sensor | On while the integration is writing setpoints. |
| **Manual override** | Binary sensor | On during the override grace period after a manual change to the thermostat. |
| **Aux heat running** | Binary sensor | On while electric strip (auxiliary or emergency) heat runs. Created when the auxiliary heat type is electric strip or left at unknown. |
| **Backup heat expected** | Binary sensor | On while the forecast for the next 24 hours has at least 15 minutes of strip heat in it. Created with **Aux heat running**. |
| **Cooler outside** | Binary sensor | On in cooling season while the outdoor air is at least 3°F cooler than the house, its dew point is at or under 62°F, it is not raining, and the forecast keeps it cooler for two hours or more. It stays on until the gap closes to 1.5°F. |

### Status

| State | Meaning |
|-------|---------|
| **Watching** | Control is off. The integration learns, forecasts and tracks energy, and does not change the thermostat. |
| **Learning** | Control is on, but the model needs more data for the current weather before setpoints are written. |
| **Controlling** | The integration is writing setpoints. |
| **Paused** | Control is held by the `pause` service or by the optimizer-off block of an A/B trial. |
| **Overridden** | Someone changed the thermostat by hand. Control is off until the override grace period ends. |

Attributes:

| Attribute | Meaning |
|-----------|---------|
| `phase` | What the plan is doing: pre-heating, coasting, maintaining and so on |
| `forecast_basis` | Whose schedule the forecast follows: `plan` or `thermostat`, or `passive` while the model is still learning |
| `override` | Whether a manual override is active |

### Key attributes

| Entity | Attributes |
|--------|------------|
| **Next change** | `plan` (the plan's label), `projected_savings_pct` (the plan's runtime against holding the comfort-band edge), `forecast_basis`. When heating or cooling starts next: `next_start_mode`, `next_start_earliest`, `next_start_likely`, `next_start_latest`, all empty while it runs |
| **Indoor temperature** | `house_temperature` (H), `thermostat_temperature`, `thermostat_offset` (this cycle's thermostat minus H), `room_average` (the plain average of the room sensors), `entities`, `thermostat_entities` (room sensors on the thermostat's own device) |
| **Feels-like temperature** | `indoor_humidity` |
| **Optimizer savings (30 days)** | `cost`, `co2_g`, `days`, `arm` (`schedule` or `plan`), `band_pct` (the twin's uncertainty), `grade` |
| **One degree, energy today** | `cost`, `co2_g`, `month_kwh`, `month_cost`, `month_share` (the same degree over a month of the recent weather, and its share of heating or cooling), `setback_kwh`, `setback_cost`, `setback_co2_g` (what a degree back saves), `source` (`twin` or `regression`), `season` |
| **Cost of one degree today** | `kwh`, `co2_g`, `setback_saves`, `setback_kwh`, `setback_co2_g`, `source`, `season` |
| **HVAC power** | `source` (`measured`, `fitted` or `rated`), `meter`, `meter_lag_hours`, `meter_error`, `hours_recorded`, `fit` (the learned draw by outdoor band, strip size and appliance terms) |
| **Strip heat energy** | `signal` (what detects strip heat: `thermostat`, `sensor`, `duct` or `none`), `duct_compressor_level_f` (supply air the duct probe has learned for the compressor alone; strips read 12°F above it), `estimated_from_meter_hours` (strip hours the whole-home meter suggests for hours nothing was watching; not in the total) |
| **Aux heat running** | `source`, the same as `signal` above |
| **Backup heat expected** | `start`, `end`, `minutes`, `lowest_outdoor` (°F, while strips run), `kwh` and `cost` (when the strip size and a rate are known), `basis` (`plan` or `thermostat`: whose schedule the forecast follows) |
| **Cooler outside** | `gap_f` (indoor minus outdoor, °F), `hours` and `until` (how long the forecast keeps it cooler), `dew_point_f`, `reason` (`cooler_outside`, or why it is off: `not_cooling`, `not_cooler`, `humid`, `rain`, `brief`, `no_reading`) |
| **Learning progress** | `status`, `observations`, `history_replayed`, `usual_schedule_known`, `twin_grade`, `twin_days`, `meter_check_days_needed`, `activation_tier` |

## The twin's figures

The twin is a model fitted to your house that replays each day under other schedules. See [How it works](how-it-works.md#how-the-twin-reports-savings).

| Entity | What it reports |
|--------|-----------------|
| **Optimizer savings (30 days)** | On days the integration controlled the thermostat, what your usual schedule would have used minus what was used (`arm: schedule`). If control was off on all of the twin's last 30 usable days, what following the plan would have saved on those days (`arm: plan`). Positive means saved. |
| **Savings vs reference (30 days)** (diagnostic) | What your real setpoints saved against holding the reference temperature (72°F by default, set under **HVAC system**). |
| **One degree, energy today** and **Cost of one degree today** | The extra energy a degree more comfort takes today, with what a degree back saves as attributes. Looked up by today's full-day mean outdoor temperature. Until the twin's grade is good or fair, a degree-day fit of your actual energy supplies the kWh (`source: regression`). |
| **Optimizer savings total** (diagnostic) | The effect of control summed over every stored day control was on. |

Each figure is in kWh, with money and grams of CO₂ as attributes. Every hour's energy is priced at that hour's rate and carbon intensity. The savings figures stay empty until the twin's accuracy grade is good or fair. None of them has the energy device class, so they do not appear as consumption in the Energy dashboard.

## Diagnostics

| Entity | What it shows | Unit |
|--------|---------------|------|
| **Predicted indoor temperature** | Where the plan expected the house to be now, on the thermostat's scale | temperature |
| **Forecast error now** | The house now minus the plan's prediction. Disabled by default. | your unit |
| **Forecast error (average)** | Rolling mean absolute forecast error. Attributes: `model_bias`, `forecast_age_minutes` | your unit |
| **Thermal time constant** | How long the house holds a temperature difference, from the measured drift slope. Unknown until there is enough passive data (`source: unmeasured`). Attributes: `drift_slope_per_hour`, `envelope_loss_btu_per_hour_f`, `thermal_mass_btu_per_f` (seeded from home size), `passive_observations` | h |
| **Cooling rate** | The equipment's own cooling at the current outdoor temperature, envelope load removed | your unit per hour |
| **Heating rate** | The same for heating | your unit per hour |
| **Plan** | Number of plan entries. The plan, the indoor forecast and `forecast_basis` are attributes (the lists are kept out of the recorder). Disabled by default. The panel reads the plan directly. | count |
| **Outdoor temperature used** | The outdoor temperature in use and where it came from. Attributes include `source`, `stale`, the current `electricity_rate` and `co2_intensity`, and `source_health_status` (healthy or degraded) | temperature |
| **Meter check (30 days)** | Metered kWh saved on optimizer-on days against the weather regression of your optimizer-off days. Attributes: `saved_pct`, `uncertainty_kwh`, `days`, `twin_kwh` (the twin's figure, for comparison), `baseline_source` | kWh |
| **Meter check baseline** | How the regression was derived: Not enough data, Seeded from an import, or Measured. Attributes: kWh per heating and cooling degree-day, `baseline_days`, `optimized_days`, `days_until_measured_fit` | |
| **A/B trial** | One of four states: "Idle", "Running, optimizer on", "Running, optimizer off" or "Completed". Attributes: `verdict`, `conclusive`, kWh per degree-day for each arm, `difference_pct`, days in each arm | |
| **Twin bias** | How far the twin's replay of your real setpoints sits from your real runtime energy. Positive means the twin runs more. Attributes: `grade`, `daily_error_pct`, `indoor_mae`, `days`, `compressor_gain`, `aux_gain` | % |
| **Savings vs reference (30 days)** | See [The twin's figures](#the-twins-figures). Attributes: `cost`, `co2_g`, `pct`, `band_pct`, `reference_heat_f`, `reference_cool_f`, `days`, `grade` | kWh |
| **Optimizer savings total** | See [The twin's figures](#the-twins-figures). Attributes: `cost`, `co2_kg`, `days`, `since`, and the meter check's own total over the days it could judge (`measured_kwh`, `measured_days`) | kWh |
| **HVAC energy today** | HVAC energy since local midnight, as a live figure | kWh |
| **Profiler status** | What happened to the last learning observation (`recorded`, `skipped_off` and so on). Attributes: `confidence`, `observations`, per-mode detail, overrides in the last 30 days. Disabled by default. | |
| **Sensor stale** | Binary sensor. On when the thermostat has reported the same temperature for 24 hours | |
| **Aux heat threshold** | Outdoor temperature below which strip heat is expected: the thermostat's own setting where you entered it, otherwise the learned one (wind-chill adjusted). Attributes: `source` (`thermostat` or `learned`), `learned_f`, `is_learned`, `event_count`, `learned_hp_watts` | temperature |
| **Strip heat energy today** | Strip heat energy since midnight: power above the learned heat pump draw while the strips run | kWh |

**Aux heat threshold** and **Strip heat energy today** are created with the auxiliary heat type set to electric strip or left at unknown.

**HVAC energy**, **Heat pump energy**, **Strip heat energy**, **HVAC energy today** and **Strip heat energy today** are the only entities with the energy device class.

## Entities that need a feature

| Feature | Entities |
|---------|----------|
| Indoor humidity sensor, or a thermostat that reports humidity | **Feels-like temperature** |
| Electricity rate entity or flat rate | **Cost of one degree today** |
| Backup heat electric strip or unknown (the default) | **Aux heat running**, **Backup heat expected**, **Strip heat energy**, **Aux heat threshold**, **Strip heat energy today** |
| Room temperature sensors | **Thermostat offset** (diagnostic): b, what the thermostat is expected to read above the house at this time of day. Attributes: `reading_now`, `by_hour` (the hourly profile) |
| HVAC power sensor | **Net HVAC power** (diagnostic): power draw, net of solar when a solar production sensor is set. Attributes: gross power, solar production |
| Calendars | **Occupancy forecast** (the occupancy mode, the next transition and the timeline) and **Pre-conditioning** (the plan for the next arrival) |
| Room-aware sensing | **Occupied rooms** (diagnostic) |
| Appliances | **Appliance heat** (BTU/hr) and **Active appliances** (diagnostics) |

## Energy dashboard

Add **HVAC energy** to Home Assistant's Energy dashboard as an individual device, with **HVAC power** as its power sensor. To see the compressor and the strips apart, add **Heat pump energy** and **Strip heat energy** instead; together they equal **HVAC energy**, so do not add all three.

Each counts every interval: from a power sensor's reading when there is one, else from the draw learned from your [whole-home meter](configuration.md#learning-the-power-draw-from-a-whole-home-meter), else from rated watts for the current mode. To track weekly, monthly or yearly consumption, wrap it with Home Assistant's [utility_meter](https://www.home-assistant.io/integrations/utility_meter/) integration.
