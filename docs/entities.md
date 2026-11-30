# Entity reference

[Back to the README](../README.md)

## Sensors

### Control

| Entity | Description | Unit |
|--------|-------------|------|
| Current Phase | Optimizer phase (learning, pre-cooling, pre-heating, coasting, maintaining, idle, paused, safe_mode, preconditioning) | — |
| Target Setpoint | Current desired thermostat setpoint | °F |
| Next Action | Human-readable next scheduled action | — |
| Schedule | Schedule entry count. Attributes hold the full schedule, the indoor forecast, and `forecast_basis`: whether that forecast follows the `plan` or the `thermostat`'s own schedule | — |
| Learning Progress | Human-readable learning status | — |

### Thermal Model

| Entity | Description | Unit |
|--------|-------------|------|
| Model Confidence | Profiler confidence level. Lightly smoothed for display; control reads the raw value | % |
| Envelope R-Value | Learned envelope thermal resistance | °F·hr/BTU |
| Thermal Mass | Learned building thermal mass | BTU/°F |
| Cooling Capacity | Learned base cooling output at 75°F reference | BTU/hr |
| Heating Capacity | Learned base heating output at 75°F reference | BTU/hr |
| Effective Cooling Rate | Equipment's own cooling forcing at the current outdoor temperature, envelope load removed | °F/h |
| Effective Heating Rate | Equipment's own heating forcing at the current outdoor temperature, envelope load removed | °F/h |
| Thermal Mass Temperature | Hidden thermal mass node temperature | °F |

### Predictions and Diagnostics

| Entity | Description | Unit |
|--------|-------------|------|
| Predicted Temperature | Where the active plan expects indoor temperature to be now (diagnostic) | °F |
| Thermal Time Constant | How long the house holds a temperature offset, from the measured drift slope. Reads `unmeasured` until there is enough passive data | h |
| Prediction Error | Difference between actual and predicted temperature, both in the model's temperature | °F |
| Model Accuracy | Rolling mean absolute error of predictions | °F |
| Tactical Correction | Real-time setpoint correction from Layer 2 | °F |
| Forecast Deviation | Max divergence between current forecast and last optimization | °F |
| Outdoor Temp Source | Which entity or forecast is providing outdoor temperature | — |
| Indoor Temp Source | Which entity or average is providing indoor temperature. Attributes give the model's temperature, the thermostat's, the offset between them, and `thermostat_held` (true while only the fan is running and the thermostat's reading is stood in for) | — |
| Net HVAC Power | HVAC power draw after solar offset | W |
| Source Health | Overall sensor health status | — |

### Auxiliary Appliances

| Entity | Description | Unit |
|--------|-------------|------|
| Appliance Thermal Load | Net thermal impact of all active appliances | BTU/hr |
| Active Appliances | Count and names of currently active appliances | — |

### House Thermal Load

| Entity | Description | Unit |
|--------|-------------|------|
| House Thermal Load | Net passive thermal load on the house (positive = gaining heat, negative = losing heat) | BTU/hr |

Each sensor includes a `model_confidence` attribute and a `reliable` flag (false when the thermal model is still learning). The House Thermal Load sensor includes a full component breakdown and a `direction` attribute ("gaining heat", "losing heat", or "balanced").

### Aux/Emergency Heat

| Entity | Description | Unit |
|--------|-------------|------|
| Aux Heat Learned HP Watts | EMA-learned heat pump baseline power draw during non-aux heating intervals | W |
| Aux Heat Resistive BTU | Estimated resistive strip output (derived from circuit watts − learned HP watts) | BTU/hr |

### Energy Consumption

| Entity | Description | Unit |
|--------|-------------|------|
| HVAC Energy Today | Actual HVAC energy consumed today (resets at midnight). Compatible with HA Energy Dashboard | kWh |
| HVAC Energy Total | All-time cumulative HVAC energy consumed. Monotonically increasing after learning completes | kWh |

These sensors are HA Energy Dashboard compatible (`device_class: energy`, proper `state_class`). To track weekly, monthly, or yearly consumption, wrap either sensor with HA's built-in [utility_meter](https://www.home-assistant.io/integrations/utility_meter/) integration -- no manual template sensors needed.

### Savings (Measured)

These are the headline numbers, and the only ones with a measurement on both sides: metered HVAC energy against a degree-day regression fitted to your own optimizer-off days. No thermal model is involved in either term, so the arithmetic is checkable by hand from the `Energy Baseline Status` attributes. They stay unavailable until the regression has enough baseline days rather than reporting a modeled guess.

| Entity | Description | Unit |
|--------|-------------|------|
| Measured Savings Today | Metered energy today vs the weather-normalized baseline. Partial-day figure | kWh |
| Measured Savings 30 Days | Same comparison over recent whole days. This is the number to trust | kWh |
| Energy Baseline Status | Fitted kWh per cooling and heating degree-day, baseline day count, and days remaining until the fit is usable | — |

### Savings (Modeled)

Everything below is a *modeled attribution*: it explains where the optimizer believes a difference came from, using a shadow-house simulation. It is not evidence that the difference happened, because the shadow house runs on the same thermal model as the optimizer being graded. Treat it as commentary on the measured figures above.

| Entity | Description | Unit |
|--------|-------------|------|
| Modeled Savings Today | Modeled energy saved vs the digital twin baseline | kWh |
| Cost Saved Today | Total cost saved vs baseline | $ |
| CO₂ Avoided Today | Total carbon avoided vs baseline | g |
| Baseline Energy Today | Counterfactual baseline energy usage | kWh |
| Worst Case Energy Today | Theoretical maximum (HVAC always on) | kWh |

### Savings (Cumulative)

The lifetime totals are measured, not modeled. Each completed day the optimizer was in control is compared with what the same weather cost on days it was not (the weather-normalized energy baseline), and the difference is banked once at the end of the day. Days in monitor-only mode, paused, or under a manual override are never counted, so an install that is not controlling the thermostat reads zero rather than accumulating model error.

| Entity | Description | Unit |
|--------|-------------|------|
| Energy Saved Total | Measured energy saved on days the optimizer was in control | kWh |
| Cost Saved Total | That saving priced at each day's average electricity rate | $ |
| CO₂ Avoided Total | That saving times each day's average grid carbon intensity | kg |

Totals recorded by versions before this accounting was introduced are retired the first time the new version loads (the history stays in the recorder).

### Savings Decomposition

| Entity | Description | Unit |
|--------|-------------|------|
| Runtime Savings Today | Energy saved from fewer runtime minutes | kWh |
| Modeled COP Effect | Modeled energy attributed to better compressor efficiency. No COP has ever been measured on this system | kWh |
| Rate Savings Today | Cost saved from cheaper electricity hours | $ |
| Carbon Shift Savings Today | CO₂ avoided from cleaner grid hours | g |
| Baseline Avg COP | Average COP of the counterfactual routine | — |
| Optimized Avg COP | Average COP with optimizer | — |
| COP Improvement | Percentage COP improvement over baseline | % |
| Comfort Hours Gained | Hours where optimizer maintained comfort vs baseline violation | hr |
| Baseline Comfort Violations | Hours the baseline would have exceeded comfort bounds | — |
| Baseline Avg Indoor Temp | Average temperature of the virtual house | °F |

### Savings Confidence

| Entity | Description | Unit |
|--------|-------------|------|
| Baseline Confidence | How well the integration knows your old routine | % |
| Savings Accuracy Tier | Current accuracy tier (learning, estimated, simulated, calibrated) | — |
| Savings Percent | Estimated runtime savings percentage | % |

### Performance Profiler

The profiler builds lookup tables of observed HVAC performance (°F/hr change vs outdoor temperature) across four modes: cooling, heating, auxiliary heat, and passive drift (no HVAC). It needs observations spread across each mode's expected outdoor temperature range to become confident:

| Mode | Expected outdoor range | What it measures |
|------|----------------------|------------------|
| Cooling | 65–100°F | How fast the system cools at each outdoor temp |
| Heating | 0–55°F | How fast the system heats at each outdoor temp |
| Aux Heat | 0–35°F | Auxiliary/emergency heat performance |
| Passive Drift | 20–90°F | Natural temperature decay rate without HVAC |

Confidence per mode is the geometric mean of three factors: **coverage** (fraction of the expected temp range with sufficient data), **depth** (total observation hours vs a 48-hour minimum), and **quality** (fraction of temperature bins with 6+ samples each). Overall confidence is the minimum across modes with at least 30 observations — modes with fewer observations are excluded from the calculation and hidden from the card until they accumulate enough data. This prevents seasonal modes (e.g., aux heat in spring) from permanently dragging confidence to 0%.

The `Profiler Confidence` sensor reports the lightly smoothed value (see [Performance Profiler](#performance-profiler) for how the smoothing is bounded); per-mode confidences in its attributes are always raw.

The profiler builds coverage from live observations across all HVAC modes, outdoor temperature bins, and solar conditions (sunny, cloudy, night). As more varied weather is experienced, the profiler's confidence grows. The profiler is the only model driving schedule optimization.

| Entity | Description | Unit |
|--------|-------------|------|
| Profiler Confidence | Performance profiler confidence level (min across modes) | % |
| Profiler Active | Whether profiler has replaced default model | — |
| Profiler Observations | Total profiler observations accumulated | — |

### Comfort and Occupancy

| Entity | Description | Unit |
|--------|-------------|------|
| Apparent Temperature | Humidity-adjusted indoor temperature | °F |
| Occupied Rooms | Count of currently occupied rooms | — |
| Weighted Indoor Temp | Indoor temperature weighted by room occupancy | °F |
| Occupancy Forecast | Next scheduled departure/arrival from calendar | — |
| Pre-conditioning Status | Pre-conditioning plan details and estimates | — |

## Binary Sensors

| Entity | Description |
|--------|-------------|
| Optimizer Active | Whether the optimizer is currently controlling the thermostat |
| Override Detected | Whether a manual thermostat override has been detected |
| Sensor Stale | Whether the thermostat sensor appears stuck (identical readings for 24h+) |
| Aux Heat Active | Whether auxiliary/emergency heat is running |
| Learning Active | Whether the thermal model is still in learning mode |

## Switch

| Entity | Description |
|--------|-------------|
| Optimizer Enabled | Master enable/disable — turning off pauses optimization and stops writing setpoints |
