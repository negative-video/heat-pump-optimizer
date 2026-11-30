# Entity reference

[Back to the README](../README.md)

All entities belong to one device, named after the entry, on **Settings → Devices & Services → Heat Pump Optimizer**. Their names come from the integration's translations.

**Upgrading keeps your entity IDs.** Home Assistant's entity registry keeps the ID each entity already had, so automations and dashboards keep working even where the display name changed. New installs get IDs from the new names. Entities that no longer exist are removed from the registry on upgrade.

There are two groups:

- **Everyday entities**: what a dashboard or an automation usually wants.
- **Diagnostics**: for looking under the hood. Three noisy ones are disabled by default; enable them on the entity's settings page if you want them.

Entities for features you have not set up are not created. A bare install (thermostat and weather only) has 31: 12 everyday and 19 diagnostic. It has 32 if the thermostat reports humidity, and 28 if you set the auxiliary heat type to `none`, `gas` or `oil`. See [Entities that need a feature](#entities-that-need-a-feature).

Temperatures follow your unit system. Temperature differences and rates (forecast error, the thermostat offset, heating and cooling rates) are published in your unit too (1°F = 5/9°C), not converted like temperatures. Money is in Home Assistant's currency.

## Everyday entities

| Entity | Type | What it shows |
|--------|------|---------------|
| **Control** | Switch | On: the integration runs the thermostat. Off: monitor only (it watches, learns and forecasts and writes nothing). Always present; applies at once. |
| **Status** | Sensor | What the integration is doing: one of [five states](#status). |
| **Target setpoint** | Sensor | The setpoint the plan holds now. |
| **Next change** | Sensor | The next setpoint change in words, for example "Target 68°F at 6:30 AM". |
| **Indoor temperature** | Sensor | The house on the thermostat's scale (H + b): the temperature the forecast and the plan use. With no room sensors, the thermostat's own reading. |
| **Feels-like temperature** | Sensor | Indoor temperature adjusted for indoor humidity (the NWS heat index). With room-aware sensing set to weight occupied rooms, they count more here, and only here. Created with an indoor humidity sensor or a thermostat that reports humidity. |
| **HVAC energy** | Sensor | All-time HVAC energy in kWh. Counts all the time, whatever the integration is doing. Use it in the Energy dashboard. |
| **Optimizer savings (30 days)** | Sensor | The twin's figure for what the optimizer saved, in kWh, over its last 30 usable days. [Details](#the-twins-figures). |
| **One degree, energy today** | Sensor | The kWh one more degree of comfort costs today (warmer in winter, cooler in summer). |
| **Cost of one degree today** | Sensor | The same in money. Created with a rate entity or a flat rate. |
| **Learning progress** | Sensor | How far the model has come, as a percentage: the profiler's confidence, lightly smoothed. |
| **Controlling thermostat** | Binary sensor | On while the integration is writing setpoints. |
| **Manual override** | Binary sensor | On while a manual change to the thermostat is being respected (the override grace period). |
| **Aux heat running** | Binary sensor | On while electric strip (auxiliary or emergency) heat runs. Created when the auxiliary heat type is electric strip or left at unknown. |

### Status

| State | Meaning |
|-------|---------|
| **Watching** | Control is off. It learns, forecasts and tracks energy, and writes nothing. |
| **Learning** | Control is on, but the model needs more data for the current weather before it writes setpoints. |
| **Controlling** | It is writing setpoints. |
| **Paused** | The `pause` service, or the optimizer-off block of an A/B trial, is holding it. |
| **Overridden** | Someone changed the thermostat by hand; it is waiting out the grace period. |

Attributes: `phase` (what the plan is doing: pre-heating, coasting, maintaining and so on), `forecast_basis` (`plan` or `thermostat`: whose schedule the forecast follows; `passive` while the model is still learning), `override`.

### Key attributes

| Entity | Attributes |
|--------|------------|
| **Next change** | `plan` (the plan's label), `projected_savings_pct` (the plan's runtime against holding the comfort-band edge), `forecast_basis` |
| **Indoor temperature** | `house_temperature` (H), `thermostat_temperature`, `thermostat_offset` (this cycle's thermostat minus H), `room_average` (the plain average of the room sensors), `entities`, `thermostat_entities` (room sensors on the thermostat's own device) |
| **Feels-like temperature** | `indoor_humidity` |
| **Optimizer savings (30 days)** | `cost`, `co2_g`, `days`, `arm` (`schedule` or `plan`), `band_pct` (the twin's uncertainty), `grade` |
| **One degree, energy today** | `cost`, `co2_g`, `setback_kwh`, `setback_cost`, `setback_co2_g` (what a degree back saves), `source` (`twin` or `regression`), `season` |
| **Cost of one degree today** | `kwh`, `co2_g`, `setback_saves`, `setback_kwh`, `setback_co2_g`, `source`, `season` |
| **Learning progress** | `status`, `observations`, `history_replayed`, `usual_schedule_known`, `twin_grade`, `twin_days`, `meter_check_days_needed`, `activation_tier` |

## The twin's figures

The twin is a model fitted to your house that replays each day under other schedules. The details are in [How it works](how-it-works.md#how-the-twin-reports-savings).

- **Optimizer savings (30 days)**: on days the optimizer ran, what your usual schedule would have used minus what was used (`arm: schedule`). If none of the twin's last 30 usable days had the optimizer running, what following its plan would have saved on the days it watched (`arm: plan`). Positive means saved.
- **Savings vs reference (30 days)** (diagnostic): what your real setpoints saved against holding the reference temperature (72°F by default, set under **HVAC system**).
- **One degree, energy today** and **Cost of one degree today**: the extra a degree more comfort takes today, with what a degree back saves as attributes. Looked up by today's full-day mean outdoor temperature. Until the twin is trusted, a degree-day fit of your actual energy stands in for the kWh (`source: regression`).
- **Optimizer savings total** (diagnostic): the optimizer's effect summed over every stored day it ran.

Each is in kWh with money and grams of CO₂ alongside, every hour's energy priced at that hour's rate and carbon intensity. The savings figures stay empty until the twin's accuracy grade is good or fair. None of them carries the energy device class, so they do not show up as consumption in the Energy dashboard.

## Diagnostics

| Entity | What it shows | Unit |
|--------|---------------|------|
| **Predicted indoor temperature** | Where the plan expected the house to be now, on the thermostat's scale | temperature |
| **Forecast error now** | The house now minus the plan's prediction. Disabled by default. | your unit |
| **Forecast error (average)** | Rolling mean absolute forecast error. Attributes: `model_bias`, `forecast_age_minutes` | your unit |
| **Thermal time constant** | How long the house holds a temperature difference, from the measured drift slope. Unknown until there is enough passive data (`source: unmeasured`). Attributes: `drift_slope_per_hour`, `envelope_loss_btu_per_hour_f`, `thermal_mass_btu_per_f` (seeded from home size), `passive_observations` | h |
| **Cooling rate** | The equipment's own cooling at the current outdoor temperature, envelope load removed | your unit per hour |
| **Heating rate** | The same for heating | your unit per hour |
| **Plan** | Number of plan entries; the plan, the indoor forecast and `forecast_basis` as attributes (lists kept out of the recorder). Disabled by default; the panel reads the plan directly. | count |
| **Outdoor temperature used** | The outdoor temperature in use and where it came from. Attributes include `source`, `stale`, the current `electricity_rate` and `co2_intensity`, and `source_health_status` (healthy or degraded) | temperature |
| **Meter check (30 days)** | Metered kWh saved on optimizer-on days against the weather regression of your optimizer-off days. Attributes: `saved_pct`, `uncertainty_kwh`, `days`, `twin_kwh` (the twin's figure, for comparison), `baseline_source` | kWh |
| **Meter check baseline** | Whether the regression has enough optimizer-off days: Not enough data or Measured. Attributes: kWh per heating and cooling degree-day, `baseline_days`, `optimized_days`, `days_until_measured_fit` | |
| **A/B trial** | Idle, Running, optimizer on; Running, optimizer off; or Completed. Attributes: `verdict`, `conclusive`, kWh per degree-day for each arm, `difference_pct`, days in each arm | |
| **Twin bias** | How far the twin's replay of your real setpoints sits from your real runtime energy; positive means the twin runs more. Attributes: `grade`, `daily_error_pct`, `indoor_mae`, `days`, `compressor_gain`, `aux_gain` | % |
| **Savings vs reference (30 days)** | See [The twin's figures](#the-twins-figures). Attributes: `cost`, `co2_g`, `pct`, `band_pct`, `reference_heat_f`, `reference_cool_f`, `days`, `grade` | kWh |
| **Optimizer savings total** | See [The twin's figures](#the-twins-figures). Attributes: `cost`, `co2_kg`, `days`, `since`, and the meter check's own total over the days it could judge (`measured_kwh`, `measured_days`) | kWh |
| **HVAC energy today** | HVAC energy since local midnight. Live, not lagging. | kWh |
| **Profiler status** | What happened to the last learning observation (`recorded`, `skipped_off` and so on). Attributes: `confidence`, `observations`, per-mode detail, overrides in the last 30 days. Disabled by default. | |
| **Sensor stale** | Binary sensor: on when the thermostat has reported the same temperature for 24 hours | |
| **Aux heat threshold** | Learned outdoor temperature (wind-chill adjusted) below which strip heat tends to come on. Attributes: `is_learned`, `event_count`, `learned_hp_watts` | temperature |
| **Strip heat energy today** | Strip heat energy since midnight: power above the learned heat pump draw while the strips run | kWh |

**Aux heat threshold** and **Strip heat energy today** are created with the auxiliary heat type set to electric strip or left at unknown.

**HVAC energy**, **HVAC energy today** and **Strip heat energy today** are the only entities with the energy device class.

## Entities that need a feature

| Feature | Entities |
|---------|----------|
| Indoor humidity sensor, or a thermostat that reports humidity | **Feels-like temperature** |
| Electricity rate entity or flat rate | **Cost of one degree today** |
| Auxiliary heat type electric strip or unknown (the default) | **Aux heat running**, **Aux heat threshold**, **Strip heat energy today** |
| Room temperature sensors | **Thermostat offset** (diagnostic): b, what the thermostat is expected to read above the house at this time of day. Attributes: `reading_now`, `by_hour` (the hourly profile) |
| HVAC power sensor | **HVAC power** (diagnostic): power draw, net of solar when a solar production sensor is set. Attributes: gross power, solar production |
| Calendars | **Occupancy forecast** (the occupancy mode, the next transition and the timeline) and **Pre-conditioning** (the plan for the next arrival) |
| Room-aware sensing | **Occupied rooms** (diagnostic) |
| Auxiliary appliances | **Appliance heat** (BTU/hr) and **Active appliances** (diagnostics) |

## Energy dashboard

Add **HVAC energy** to Home Assistant's Energy dashboard as an individual device. It counts every interval: the power sensor's reading when you have one, rated watts for the current mode when you do not. To track weekly, monthly or yearly consumption, wrap it with Home Assistant's [utility_meter](https://www.home-assistant.io/integrations/utility_meter/) integration.

## Removed entities

The [changelog](../CHANGELOG.md) lists every entity removed in this release. Where the main ones went:

| Removed | Now |
|---------|-----|
| Optimizer Enabled switch | **Control** (same entity ID) |
| Optimizer Active | **Controlling thermostat** (same entity ID) |
| Current Phase, Learning Active | **Status** and its `phase` attribute |
| Model Confidence | **Learning progress** |
| Weighted Indoor Temperature | Feeds **Feels-like temperature** only |
| Measured Savings Today, Measured Savings 30 Days | **Meter check (30 days)** |
| Energy Saved Total, Cost Saved Total, CO2 Avoided Total | **Optimizer savings total** |
| The modeled savings sensors (Modeled Savings Today, Cost Saved Today, CO2 Avoided Today, Baseline Energy Today and the rest), Savings Accuracy, Baseline Confidence | The twin's figures |
| Thermostat Blend Suspected, Cross-Sensor Temp Spread | **Thermostat offset** |
| Thermal Mass | An attribute of **Thermal time constant** |
| Projected Schedule Savings | The `projected_savings_pct` attribute of **Next change** |
