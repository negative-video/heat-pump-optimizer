# Entity reference

[Back to the README](../README.md)

All entities belong to one device, named after the entry, on **Settings → Devices & Services → Heat Pump Optimizer**.

Everyday entities are what a dashboard or an automation usually needs. Diagnostics give more detail. Six entities that describe the model and not the house are switched off until you enable them on the entity's settings page.

A figure is published once. Where there used to be a second entity for "today" or "all time", it is now an attribute of the first. [Where the merged entities went](#where-the-merged-entities-went) lists them.

Entities for features that are not set up are not created. An install with only a thermostat and a weather source has 28 entities, 22 of them switched on. It has 29 if the thermostat reports humidity, and 25 if the backup heat type is `none`, `gas` or `oil`. See [Entities that need a feature](#entities-that-need-a-feature).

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
| **HVAC energy** | Sensor | All-time HVAC energy in kWh, counted whether control is on or off. Use it in the Energy dashboard. Today's share is the `today_kwh` attribute. |
| **Heat pump energy** | Sensor | The same total without backup heat. |
| **Backup heat energy** | Sensor | All-time backup heat energy in kWh. Created when the backup heat type is electric strip or left at unknown. |
| **HVAC power** | Sensor | What the system draws now, in watts: a power sensor's reading, else the draw learned from the whole-home meter at the current outdoor temperature, else the rated figure. |
| **Optimizer savings (30 days)** | Sensor | The twin's figure for the kWh saved by the integration's control over its last 30 usable days. The all-time total and the saving against a fixed reference temperature are attributes. [Details](#the-twins-figures). |
| **Cost of one degree today** | Sensor | What one more degree of comfort costs today (warmer in winter, cooler in summer), in money. Created with a rate entity or a flat rate. |
| **Energy for one degree today** | Sensor | The same in kWh. Created only when no rate is set: one figure, one unit. |
| **Learning progress** | Sensor | The profiler's confidence as a percentage, lightly smoothed. |
| **Controlling thermostat** | Binary sensor | On while the integration is writing setpoints. |
| **Manual override** | Binary sensor | On during the override grace period after a manual change to the thermostat. |
| **Backup heat running** | Binary sensor | On while electric strip (backup or emergency) heat runs. Created when the backup heat type is electric strip or left at unknown. |
| **Backup heat expected** | Binary sensor | On while the forecast for the next 24 hours has at least 15 minutes of backup heat in it. The outdoor temperature below which backup heat is expected is the `below_f` attribute. Created with **Backup heat running**. |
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
| **Next change** | `plan` (the plan's label), `projected_savings_pct` (the plan's runtime against holding the comfort-band edge), `forecast_basis`. When heating or cooling starts next: `next_start_mode`, `next_start_earliest`, `next_start_likely`, `next_start_latest` (8 starts in 10 fall between earliest and latest), `next_start_usual_from`, `next_start_usual_to` (half of them fall between these), all empty while it runs |
| **Indoor temperature** | `house_temperature` (H), `thermostat_temperature`, `thermostat_offset` (this cycle's thermostat minus H), `room_average` (the plain average of the room sensors), `entities`, `thermostat_entities` (room sensors on the thermostat's own device) |
| **Feels-like temperature** | `indoor_humidity` |
| **Optimizer savings (30 days)** | `cost`, `co2_g`, `days`, `arm` (`schedule` or `plan`), `band_pct` (the twin's uncertainty), `grade`. All time: `total_kwh`, `total_cost`, `total_days`, `since`. Against holding the reference temperature: `reference_kwh`, `reference_cost`, `reference_pct`, `reference_heat_f`, `reference_cool_f` |
| **Energy for one degree today** | `cost`, `co2_g`, `month_kwh`, `month_cost`, `month_share` (the same degree over a month of the recent weather, and its share of heating or cooling), `setback_kwh`, `setback_cost`, `setback_co2_g` (what a degree back saves), `source` (`twin` or `regression`), `season` |
| **Cost of one degree today** | `kwh`, `co2_g`, `month_cost`, `month_kwh`, `month_share`, `setback_saves`, `setback_kwh`, `setback_co2_g`, `source`, `season` |
| **HVAC power** | `source` (`measured`, `fitted` or `rated`), `meter`, `meter_lag_hours`, `meter_error`, `hours_recorded`, `fit` (the learned draw by outdoor band, strip size and appliance terms) |
| **HVAC energy** | `today_kwh` |
| **Backup heat energy** | `today_kwh`, `signal` (what detects backup heat: `thermostat`, `sensor`, `duct` or `none`), `duct_compressor_level_f` (supply air the duct probe has learned for the compressor alone; strips read 12°F above it), `estimated_from_meter_hours` (strip hours the whole-home meter suggests for hours nothing was watching; not in the total) |
| **Backup heat running** | `source`, the same as `signal` above |
| **Backup heat expected** | `start`, `end`, `minutes`, `lowest_outdoor` (°F, while strips run), `kwh` and `cost` (when the strip size and a rate are known), `basis` (`plan` or `thermostat`: whose schedule the forecast follows), `below_f` (the outdoor temperature below which backup heat is expected, wind-chill adjusted), `below_source` (`thermostat` where you entered the thermostat's own setting, else `learned`), `below_learned_f` |
| **Cooler outside** | `gap_f` (indoor minus outdoor, °F), `hours` and `until` (how long the forecast keeps it cooler), `dew_point_f`, `reason` (`cooler_outside`, or why it is off: `not_cooling`, `not_cooler`, `humid`, `rain`, `brief`, `no_reading`) |
| **Learning progress** | `status`, `observations`, `history_replayed`, `usual_schedule_known`, `twin_grade`, `twin_days`, `meter_check_days_needed`, `activation_tier`, `profiler_status` (what happened to the last learning observation), `by_mode`, `overrides_30d` |

## The twin's figures

The twin is a model fitted to your house that replays each day under other schedules. See [How it works](how-it-works.md#how-the-twin-reports-savings).

| Entity | What it reports |
|--------|-----------------|
| **Optimizer savings (30 days)** | On days the integration controlled the thermostat, what your usual schedule would have used minus what was used (`arm: schedule`). If control was off on all of the twin's last 30 usable days, what following the plan would have saved on those days (`arm: plan`). Positive means saved. |
| its `reference_kwh` attribute | What your real setpoints saved against holding the reference temperature (72°F by default, set under **Configure → House and equipment**). |
| **Cost of one degree today**, or **Energy for one degree today** without a rate | The extra energy a degree more comfort takes today, with what a degree back saves as attributes. Looked up by today's full-day mean outdoor temperature. Until the twin's grade is good or fair, a degree-day fit of your actual energy supplies the kWh (`source: regression`). |
| its `total_kwh` attribute | The effect of control summed over every stored day control was on. |

Each figure has energy, money and grams of CO₂ between its state and attributes. Every hour's energy is priced at that hour's rate and carbon intensity. The savings figures stay empty until the twin's accuracy grade is good or fair. None of them has the energy device class, so they do not appear as consumption in the Energy dashboard.

## Diagnostics

Switched on:

| Entity | What it shows | Unit |
|--------|---------------|------|
| **Forecast error** | Rolling mean absolute forecast error. Attributes: `error_now` (the house now minus the plan's prediction), `model_bias`, `forecast_age_minutes` | your unit |
| **Thermal time constant** | How long the house holds a temperature difference, from the measured drift slope. Unknown until there is enough passive data (`source: unmeasured`). Attributes: `drift_slope_per_hour`, `envelope_loss_btu_per_hour_f`, `thermal_mass_btu_per_f` (seeded from home size), `passive_observations` | h |
| **Outdoor temperature used** | The outdoor temperature in use and where it came from. Attributes include `source`, `stale`, the current `electricity_rate` and `co2_intensity`, and `source_health_status` (healthy or degraded) | temperature |
| **Meter check (30 days)** | Metered kWh saved on days with control on against the weather trend of your days with control off. Attributes: `saved_pct`, `uncertainty_kwh`, `days`, `twin_kwh` (the twin's figure, for comparison), `baseline_source`, `baseline_days`, `controlled_days`, `kwh_per_heating_degree_day`, `kwh_per_cooling_degree_day`, `all_time_kwh`, `all_time_days` | kWh |
| **Sensor stale** | Binary sensor. On when the thermostat has reported the same temperature for 24 hours | |

Switched off until you enable them. They describe the model, and the panel shows the same in the drawers under its house chart and under Accuracy:

| Entity | What it shows | Unit |
|--------|---------------|------|
| **Predicted indoor temperature** | Where the plan expected the house to be now, on the thermostat's scale | temperature |
| **Cooling rate** | The equipment's own cooling at the current outdoor temperature, envelope load removed | your unit per hour |
| **Heating rate** | The same for heating | your unit per hour |
| **Plan** | Number of plan entries. The plan, the indoor forecast and `forecast_basis` are attributes (the lists are kept out of the recorder). The panel reads the plan directly. | count |
| **A/B trial** | One of four states: "Idle", "Running, optimizer on", "Running, optimizer off" or "Completed". Attributes: `verdict`, `conclusive`, kWh per degree-day for each arm, `difference_pct`, days in each arm | |
| **Twin bias** | How far the twin's replay of your real setpoints sits from your real runtime energy. Positive means the twin runs more. Attributes: `grade`, `daily_error_pct`, `indoor_mae`, `days`, `compressor_gain`, `aux_gain` | % |

**HVAC energy**, **Heat pump energy** and **Backup heat energy** are the only entities with the energy device class.

## Where the merged entities went

Removed in 0.18. Each figure is still published, as an attribute of the entity that already carried the same thing.

| Removed | Now |
|---------|-----|
| HVAC energy today | **HVAC energy**, `today_kwh` |
| Strip heat energy today | **Backup heat energy**, `today_kwh` |
| Optimizer savings total | **Optimizer savings (30 days)**, `total_kwh`, `total_cost`, `total_days`, `since` |
| Savings vs reference (30 days) | **Optimizer savings (30 days)**, `reference_kwh`, `reference_cost`, `reference_pct` |
| Forecast error now | **Forecast error**, `error_now` |
| Profiler status | **Learning progress**, `profiler_status`, `by_mode`, `overrides_30d` |
| Meter check baseline | **Meter check (30 days)**, `baseline_source`, `baseline_days`, the two per degree-day figures |
| Aux heat threshold | **Backup heat expected**, `below_f`, `below_source`, `below_learned_f` |
| Active appliances | **Appliance heat**, `active`, `appliances` |
| One degree, energy today (with a rate set) | **Cost of one degree today**, `kwh` |

Renamed, same entity ID: Strip heat energy is **Backup heat energy**, Aux heat running is **Backup heat running**, Forecast error (average) is **Forecast error**, One degree, energy today is **Energy for one degree today**.

## Entities that need a feature

| Feature | Entities |
|---------|----------|
| Indoor humidity sensor, or a thermostat that reports humidity | **Feels-like temperature** |
| Electricity rate entity or flat rate | **Cost of one degree today**, in place of **Energy for one degree today** |
| Backup heat electric strip or unknown (the default) | **Backup heat running**, **Backup heat expected**, **Backup heat energy** |
| Room temperature sensors | **Thermostat offset** (diagnostic): b, what the thermostat is expected to read above the house at this time of day. Attributes: `reading_now`, `by_hour` (the hourly profile) |
| HVAC power sensor | **Net HVAC power** (diagnostic): power draw, net of solar when a solar production sensor is set. Attributes: gross power, solar production |
| Calendars | **Occupancy forecast** (the occupancy mode, the next transition and the timeline) and **Pre-conditioning** (the plan for the next arrival) |
| Room-aware sensing | **Occupied rooms** (diagnostic) |
| Appliances | **Appliance heat** (diagnostic, BTU/hr). Attributes: `active`, `configured_count`, `appliances` |

## Energy dashboard

Add **HVAC energy** to Home Assistant's Energy dashboard as an individual device, with **HVAC power** as its power sensor. To see the compressor and the strips apart, add **Heat pump energy** and **Backup heat energy** instead; together they equal **HVAC energy**, so do not add all three.

Each counts every interval: from a power sensor's reading when there is one, else from the draw learned from your [whole-home meter](configuration.md#learning-the-power-draw-from-a-whole-home-meter), else from rated watts for the current mode. To track weekly, monthly or yearly consumption, wrap it with Home Assistant's [utility_meter](https://www.home-assistant.io/integrations/utility_meter/) integration.
