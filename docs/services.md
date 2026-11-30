# Services, events and automations

[Back to the README](../README.md)

## Services

### `heatpump_optimizer.force_reoptimize`

Re-run the schedule optimizer with the latest forecast.

```yaml
service: heatpump_optimizer.force_reoptimize
```

### `heatpump_optimizer.pause` / `resume`

Pause control (the thermostat holds its current setpoint) or resume it and re-plan. While paused, the **Status** entity reads **Paused**.

```yaml
service: heatpump_optimizer.pause
```

```yaml
service: heatpump_optimizer.resume
```

These are for automations: "pause while the windows are open", for example. To turn control on or off for good, use the **Control** switch instead. With control off, `pause` and `resume` do nothing, and turning control on clears a pause.

### `heatpump_optimizer.set_occupancy`

Override occupancy detection.

```yaml
service: heatpump_optimizer.set_occupancy
data:
  mode: away  # home, away, vacation, or auto
```

### `heatpump_optimizer.demand_response`

Temporarily widen the comfort range by 3°F on each side to reduce HVAC load. Restores itself after the duration (15 to 480 minutes, 60 by default). Ignored while control is off.

```yaml
service: heatpump_optimizer.demand_response
data:
  mode: reduce  # reduce or restore
  duration_minutes: 60
```

### `heatpump_optimizer.export_model` / `import_model`

Export the learned thermal model as JSON for backup or transfer, or import a previously exported one. `export_model` returns the model as its response.

```yaml
service: heatpump_optimizer.export_model
```

```yaml
service: heatpump_optimizer.import_model
data:
  model_data: { ... }  # JSON from export_model
```

### `heatpump_optimizer.reset_model`

Reset the learned model and profiler to a fresh start, then replay recorder history straight away. Use this after changes that make old learning wrong, such as major insulation work or new equipment.

The meter check's record of metered energy is kept: it is measured history, not a learned model. The twin is not cleared either.

```yaml
service: heatpump_optimizer.reset_model
```

### `heatpump_optimizer.rebootstrap`

Re-run the history replay: up to 10 days of recorder history through the model. Does not clear existing learning; it just feeds more data. Useful if the first replay failed, for example because the recorder was not ready at startup.

```yaml
service: heatpump_optimizer.rebootstrap
```

### `heatpump_optimizer.start_ab_trial` / `stop_ab_trial` / `ab_trial_result`

A controlled experiment: the optimizer is held on for a block of days, then off for a block, alternating, while metered energy per degree-day accumulates separately for each. `ab_trial_result` reports the standing; the **A/B trial** diagnostic shows it too.

```yaml
service: heatpump_optimizer.start_ab_trial
data:
  period_days: 3   # days per block, 1 to 14
  total_days: 28   # trial length, 2 to 180
```

Both arms are metered and neither depends on a model, so this is the strongest check there is on whether the integration helps in your house. It can return a loss or "no measurable difference": a verdict needs at least four days in each arm and a t-statistic of 2 or better. The trial needs the **Control** switch on. During off blocks the integration is paused (Status reads **Paused**) and your thermostat follows its own schedule. Pausing it yourself always takes precedence over a running trial. A finished trial is part of the [meter check](how-it-works.md#the-meter-check).

### `heatpump_optimizer.set_constraint`

Apply a temporary constraint from an external energy manager or automation. It expires after the duration.

```yaml
service: heatpump_optimizer.set_constraint
data:
  type: max_temp  # max_temp, min_temp, max_power, or pause_until
  value: 76       # °F for max_temp and min_temp, watts for max_power
  duration_minutes: 120
  source: my_automation
```

### `heatpump_optimizer.import_thermostat_history`

Imports a [Beestat](https://beestat.io/) 5-minute CSV export, so the twin and the Energy tab have earlier seasons to work from. Days already recorded are kept; an import never replaces a day the integration recorded itself. The file's folder must be listed under `allowlist_external_dirs` in `configuration.yaml`.

```yaml
service: heatpump_optimizer.import_thermostat_history
data:
  path: /config/beestat_export.csv
```

How the export is read:

- **The house is rebuilt from the room sensor columns.** Each `<name> - Temperature` column is a room, and the house temperature (H) is built from them with the same code the live cycle uses. Ecobee's own `Indoor Temperature` column, what it compared with its setpoints, becomes the thermostat offset (b).
- **Days without sensor data feed the runtime views only.** Beestat keeps about three months of sensor data against about a year of thermostat data. A day counts as a house day when at least 80% of its rows carry room readings; the others go to the Energy tab's runtime views and stay out of the twin. The response counts them as `runtime_only`.
- **Runtime is complete.** Stage 1 and stage 2 are added together, for the compressor and for the strips (Beestat stores stage 1 as the time only stage 1 ran). Emergency heat (`auxiliary_heat`) counts as heating on strips.
- **Celsius exports are converted.**
- Only days with at least 20 hours of rows are kept.

The response lists what happened:

| Key | Meaning |
|-----|---------|
| `read` | Days read from the file |
| `merged` | House days added to the twin |
| `skipped` | House days the twin already had |
| `simulated` | Merged days the twin could simulate |
| `runtime_only` | Days without room sensor data: runtime views only |
| `archive_days` | Days merged into the Energy tab's history |

Imported days help the twin fit your house. Its 30-day figures and its grade use only the days it recorded itself.

## Events

The integration fires these events for use in automations:

| Event | When | Data |
|-------|------|------|
| `heatpump_optimizer_optimization_complete` | The plan was rebuilt | `mode`, `savings_pct`, `schedule_entries`, `plan` |
| `heatpump_optimizer_override_detected` | Someone changed the thermostat by hand | `expected_setpoint`, `actual_setpoint` |
| `heatpump_optimizer_mode_changed` | The thermostat's HVAC mode changed | `old_mode`, `new_mode` |
| `heatpump_optimizer_model_alert` | The model's forecasts started missing in one or more modes | `modes`, `corrections` |
| `heatpump_optimizer_safe_mode_entered` | The forecast is stale (over 6 hours old) | `reason` |
| `heatpump_optimizer_disturbed` | The house strayed far from the plan (a window open, a party) | `error`, `actual_temp`, `predicted_temp` |
| `heatpump_optimizer_confidence_reached` | Model confidence first reached 50% | `confidence`, `observations` |
| `heatpump_optimizer_baseline_complete` | The twin first knows the household's usual schedule, which the optimizer's effect is measured against | `seasons` |
| `heatpump_optimizer_preconditioning_start` | Pre-arrival conditioning started | `arrival_time`, `estimated_runtime_minutes`, `temperature_gap`, `arrival_source` |
| `heatpump_optimizer_calendar_override` | Presence overrode the calendar (someone came home early) | `reason`, `calendar_mode`, `effective_mode` |
| `heatpump_optimizer_profile_changed` | Thermostat profile control set a new profile | `old_profile`, `new_profile`, `effective_mode` |
| `heatpump_optimizer_demand_response` | Demand response started, was restored, or expired | `mode` (`reduce`, `restore` or `auto_restored`) |

The usual schedule needs at least five weekdays and two weekend days from the last 60 on which the optimizer did not control the thermostat; days replayed from the recorder count. The savings accuracy tier and its `accuracy_tier_changed` event were removed with the old comparison house.

## Automation examples

### Notify when the twin can measure the optimizer

```yaml
automation:
  - alias: "Heat Pump: Usual schedule known"
    trigger:
      - platform: event
        event_type: heatpump_optimizer_baseline_complete
    action:
      - service: notify.mobile_app
        data:
          title: "Heat Pump Optimizer"
          message: "The twin knows your usual schedule ({{ trigger.event.data.seasons | join(', ') }})."
```

### Demand response from a grid signal

```yaml
automation:
  - alias: "Heat Pump: Grid demand response"
    trigger:
      - platform: state
        entity_id: binary_sensor.grid_peak_event
        to: "on"
    action:
      - service: heatpump_optimizer.demand_response
        data:
          mode: reduce
          duration_minutes: 120
  - alias: "Heat Pump: Grid demand response restore"
    trigger:
      - platform: state
        entity_id: binary_sensor.grid_peak_event
        to: "off"
    action:
      - service: heatpump_optimizer.demand_response
        data:
          mode: restore
```

### Pause while a window is open

```yaml
automation:
  - alias: "Heat Pump: Pause for open window"
    trigger:
      - platform: state
        entity_id: binary_sensor.living_room_window
        to: "on"
        for: "00:05:00"
    action:
      - service: heatpump_optimizer.pause
  - alias: "Heat Pump: Resume after window closes"
    trigger:
      - platform: state
        entity_id: binary_sensor.living_room_window
        to: "off"
        for: "00:05:00"
    action:
      - service: heatpump_optimizer.resume
```

### Weekly model backup

```yaml
automation:
  - alias: "Heat Pump: Weekly model export"
    trigger:
      - platform: time
        at: "03:00:00"
    condition:
      - condition: time
        weekday: [sun]
    action:
      - service: heatpump_optimizer.export_model
        response_variable: model
      - service: notify.persistent_notification
        data:
          title: "Heat Pump model backup"
          message: "{{ model | to_json }}"
```

### Notify on manual override

```yaml
automation:
  - alias: "Heat Pump: Override detected"
    trigger:
      - platform: event
        event_type: heatpump_optimizer_override_detected
    action:
      - service: notify.mobile_app
        data:
          title: "Thermostat Override"
          message: "Someone set the thermostat to {{ trigger.event.data.actual_setpoint }}. Control resumes after the override grace period."
```
