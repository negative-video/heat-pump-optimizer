# Services, events and automations

[Back to the README](../README.md)

## Services

### `heatpump_optimizer.force_reoptimize`

Rebuilds the plan from the latest forecast.

```yaml
service: heatpump_optimizer.force_reoptimize
```

### `heatpump_optimizer.pause` / `resume`

`pause` stops setpoint writes, and the thermostat holds its current setpoint. `resume` restarts control and rebuilds the plan. While paused, the **Status** entity reads **Paused**.

```yaml
service: heatpump_optimizer.pause
```

```yaml
service: heatpump_optimizer.resume
```

These services are meant for automations, such as pausing while the windows are open. To turn control on or off permanently, use the **Control** switch. With control off, `pause` and `resume` do nothing, and turning control on clears a pause.

### `heatpump_optimizer.set_occupancy`

Overrides occupancy detection. `auto` returns to detection.

```yaml
service: heatpump_optimizer.set_occupancy
data:
  mode: away  # home, away, vacation, or auto
```

### `heatpump_optimizer.demand_response`

`reduce` widens the comfort range by 3°F on each side to reduce HVAC load. The range is restored after the duration (15 to 480 minutes, 60 by default) or by `restore`. Ignored while control is off.

```yaml
service: heatpump_optimizer.demand_response
data:
  mode: reduce  # reduce or restore
  duration_minutes: 60
```

### `heatpump_optimizer.export_model` / `import_model`

`export_model` returns the learned thermal model as JSON in its response, for backup or transfer. `import_model` loads an exported model and overwrites the current one.

```yaml
service: heatpump_optimizer.export_model
```

```yaml
service: heatpump_optimizer.import_model
data:
  model_data: { ... }  # JSON from export_model
```

### `heatpump_optimizer.reset_model`

Resets the learned model and the profiler, then replays recorder history. Use it after a change that makes old learning wrong, such as major insulation work or new equipment.

The meter check's record of metered energy, the twin and the thermostat offset are kept.

```yaml
service: heatpump_optimizer.reset_model
```

### `heatpump_optimizer.rebootstrap`

Re-runs the history replay, which feeds up to 10 days of recorder history through the model. Existing learning is kept. Use it if the first replay failed, for example because the recorder was not ready at startup.

```yaml
service: heatpump_optimizer.rebootstrap
```

### `heatpump_optimizer.start_ab_trial` / `stop_ab_trial` / `ab_trial_result`

An A/B trial holds control on for a block of days, then off for a block, and repeats. Metered energy per degree-day is collected separately for each arm. `stop_ab_trial` ends the trial early and keeps the days collected. `ab_trial_result` returns the standing, which the **A/B trial** diagnostic also shows.

```yaml
service: heatpump_optimizer.start_ab_trial
data:
  period_days: 3   # days per block, 1 to 14
  total_days: 28   # trial length, 2 to 180
```

Both arms are metered and neither depends on a model. The result can be a saving, a loss or "no measurable difference". A verdict needs at least four days in each arm and a t-statistic of 2 or better.

The trial needs the **Control** switch on. During off blocks the integration is paused (Status reads **Paused**) and the thermostat follows its own schedule. A pause you set yourself takes precedence over a running trial. A finished trial is part of the [meter check](how-it-works.md#the-meter-check).

### `heatpump_optimizer.set_constraint`

Applies a temporary constraint from an external energy manager or automation. The constraint expires after the duration.

```yaml
service: heatpump_optimizer.set_constraint
data:
  type: max_temp  # max_temp, min_temp, max_power, or pause_until
  value: 76       # °F for max_temp and min_temp, watts for max_power
  duration_minutes: 120
  source: my_automation
```

| Field | Default | Meaning |
|-------|---------|---------|
| `type` | required | `max_temp`, `min_temp`, `max_power` or `pause_until` |
| `value` | 0 | °F for `max_temp` and `min_temp`, watts for `max_power`. Ignored for `pause_until` |
| `duration_minutes` | 60 | How long the constraint lasts |
| `source` | `service_call` | A name for whatever set the constraint |

### `heatpump_optimizer.import_thermostat_history`

Imports a [Beestat](https://beestat.io/) 5-minute CSV export, which gives the twin, the panel's house chart and the [power draw fit](configuration.md#learning-the-power-draw-from-a-whole-home-meter) earlier seasons. An import does not replace a day that is already recorded. The file's folder must be listed under `allowlist_external_dirs` in `configuration.yaml`.

```yaml
service: heatpump_optimizer.import_thermostat_history
data:
  path: /config/beestat_export.csv
```

How the export is read:

- Each `<name> - Temperature` column is a room. The house temperature (H) is built from the room columns with the same code the live cycle uses. Ecobee's own `Indoor Temperature` column, which it compared with its setpoints, becomes the thermostat offset (b).
- Beestat keeps about three months of sensor data and about a year of thermostat data. A day counts as a house day when at least 80% of its rows carry room readings. The other days go to the panel's history and house chart and stay out of the twin. The response counts them as `runtime_only`.
- Stage 1 and stage 2 runtime are added together, for the compressor and for the strips (Beestat stores stage 1 as the time only stage 1 ran). Emergency heat (`auxiliary_heat`) counts as heating on strips.
- Celsius exports are converted.
- With a whole-home energy statistic set, every day's runtime and strip minutes also go to the power draw fit, and the meter is read back to the first imported day. The response counts the hours added as `power_hours`. The thermostat's strip minutes are trusted as they are. Importing two overlapping exports, one after the other, covers more than a year.
- Only days with at least 20 hours of rows are kept.
- The thermostat's own heating runs and the outdoor humidity are read from every day in the file, including days the twin already has. They teach the twin [how your thermostat behaves](configuration.md#what-is-learned-about-your-thermostat). Exports imported before 0.13.0 kept neither, so import them once more.
- After an update that has you import again, import every file you used before, in any order. What was learned stays in use until the files cover at least half of it in heating, cooling and backup heat. Days in a later file are added then.

The response has these keys:

| Key | Meaning |
|-----|---------|
| `read` | Days read from the file |
| `merged` | House days added to the twin |
| `skipped` | House days the twin already had |
| `simulated` | Merged days the twin could simulate |
| `runtime_only` | Days without room sensor data: runtime views only |
| `archive_days` | Days merged into the panel's history |

Imported days are used to fit the twin to your house. The twin's 30-day figures and its grade use only the days the integration recorded itself.

### `heatpump_optimizer.add_checkpoint` / `remove_checkpoint`

Records that the house or its equipment changed, so the model relearns from that day and the panel compares before with after. See [When the house changes](checkpoints.md) for what is relearned and how the change is measured.

```yaml
service: heatpump_optimizer.add_checkpoint
data:
  kind: equipment
  label: New heat pump
  date: "2026-12-03"
  work_days: 1
  note: 3 ton variable speed, 10 kW strips.
```

| Field | Required | Meaning |
|-------|----------|---------|
| `kind` | yes | `envelope`, `equipment` or `both` |
| `label` | no | Short name shown on the panel. Defaults to a name for the kind. |
| `date` | no | Day the work began, `YYYY-MM-DD`. Defaults to today. |
| `work_days` | no | Days the job took, 0 to 30. They count for neither house. |
| `note` | no | Free text, kept with the checkpoint. |

The call fails, and changes nothing, when the date is in the future, is on or before the day an earlier checkpoint took effect, or `work_days` is out of range.

The response:

| Key | Meaning |
|-----|---------|
| `checkpoint` | `id`, `date`, `era_start` (the first day of the changed house), `kind`, `label`, `work_days`, `note` |
| `combined_with_previous` | True when the checkpoint is less than 30 days after the last one. The two are then measured together. |

`remove_checkpoint` takes no fields. It removes the latest checkpoint and restores the thermal model, the backup heat threshold and, for an equipment checkpoint, the power fit and duct detector, as they were just before it. The twin gets its old model back with the days since added. Forecast scores are not restored. The response has `removed` (the checkpoint, or null when there was none) and `restored` (false when the stored model had already been let go, which happens to every checkpoint but the latest).

After a checkpoint, `reset_model` and `rebootstrap` also replay history only from the checkpoint on.

### `heatpump_optimizer.compare_rate_plan` / `clear_rate_plan`

Prices the energy the house really used, hour by hour, under your current rates and under another plan. The panel has the same thing as a form, under Savings, **Compare rate plans**. It returns both totals, and the plan stays in the panel until `clear_rate_plan` removes it. Nothing about the thermostat changes.

```yaml
service: heatpump_optimizer.compare_rate_plan
data:
  name: Time-of-use
  base_rate: 0.115
  peak_rate: 0.34
  peak_start: "15:00"
  peak_end: "18:00"
  peak_days: weekdays
  offpeak_rate: 0.08
  offpeak_start: "23:00"
  offpeak_end: "05:00"
  fixed_monthly: 12
  current_fixed_monthly: 7.58
response_variable: plans
```

| Field | Description |
|-------|-------------|
| `base_rate` | Required. The plan's price per kWh outside its windows. |
| `peak_rate`, `peak_start`, `peak_end`, `peak_days` | The peak window. `peak_days` is `all`, `weekdays` or `weekends`. |
| `offpeak_rate`, `offpeak_start`, `offpeak_end` | An off-peak window, every day. |
| `fixed_monthly`, `current_fixed_monthly` | Each plan's fixed charge per month. Leave both out when they are the same. |
| `days` | How far back to price. Default 365, or as much as is on record. |

Your current rates are the flat rate and any windows under **Configure → Data sources → Time-of-use rates**. The response has `current` and `other` (each with `total`, `per_month`, `energy_cost`, `fixed_cost`, `avg_rate` and the energy in each window), `difference` (negative when the other plan costs less), `difference_per_month`, `difference_pct`, `days`, and `scope` (`home` for the whole-home meter, `hvac` for the heat pump alone). It fails with a reason when no flat rate is set or fewer than 14 days of hourly energy are on record. See [Rate plans](how-it-works.md#rate-plans).

## Events

The integration fires these events:

| Event | When | Data |
|-------|------|------|
| `heatpump_optimizer_optimization_complete` | The plan was rebuilt | `mode`, `savings_pct`, `schedule_entries`, `plan` |
| `heatpump_optimizer_override_detected` | Someone changed the thermostat by hand | `expected_setpoint`, `actual_setpoint` |
| `heatpump_optimizer_mode_changed` | The thermostat's HVAC mode changed | `old_mode`, `new_mode` |
| `heatpump_optimizer_model_alert` | The model's forecasts started missing in one or more modes | `modes`, `corrections` |
| `heatpump_optimizer_safe_mode_entered` | The forecast is stale (over 6 hours old) | `reason` |
| `heatpump_optimizer_disturbed` | The house strayed far from the plan (a window open, a party) | `error`, `actual_temp`, `predicted_temp` |
| `heatpump_optimizer_confidence_reached` | Model confidence first reached 50% | `confidence`, `observations` |
| `heatpump_optimizer_baseline_complete` | The twin first has the household's usual schedule, which the effect of control is measured against | `seasons` |
| `heatpump_optimizer_preconditioning_start` | Pre-arrival conditioning started | `arrival_time`, `estimated_runtime_minutes`, `temperature_gap`, `arrival_source` |
| `heatpump_optimizer_calendar_override` | Presence overrode the calendar (someone came home early) | `reason`, `calendar_mode`, `effective_mode` |
| `heatpump_optimizer_profile_changed` | Thermostat profile control set a new profile | `old_profile`, `new_profile`, `effective_mode` |
| `heatpump_optimizer_demand_response` | Demand response started, was restored, or expired | `mode` (`reduce`, `restore` or `auto_restored`) |
| `heatpump_optimizer_strip_heat_expected` | Backup heat first appears in the forecast for the next 24 hours, at least 30 minutes ahead. Once per run of it | `start`, `end`, `minutes`, `lowest_outdoor`, `kwh`, `cost`, `basis` |
| `heatpump_optimizer_cooler_outside` | The **Cooler outside** sensor turned on or off | `on`, `gap_f`, `hours`, `until`, `dew_point_f` |

The usual schedule needs at least five weekdays and two weekend days from the last 60 on which the integration did not control the thermostat. Days replayed from the recorder count.

## Blueprints

Two automations come as blueprints in the repository's `blueprints/automation/heatpump_optimizer/` folder. Import one under **Settings → Automations & scenes → Blueprints → Import blueprint** with its address:

| Blueprint | What it does |
|-----------|--------------|
| `backup_heat_warning.yaml` | One notification each evening (8 PM by default) when the **Backup heat expected** sensor is on: when backup heat starts, for how long, and what it costs. |
| `cooler_outside.yaml` | A notification when the **Cooler outside** sensor turns on, and optionally when it turns off, within the hours you allow. |

```text
https://github.com/negative-video/heat-pump-optimizer/blob/main/blueprints/automation/heatpump_optimizer/backup_heat_warning.yaml
https://github.com/negative-video/heat-pump-optimizer/blob/main/blueprints/automation/heatpump_optimizer/cooler_outside.yaml
```

Each asks for the sensor and a notify service such as `notify.mobile_app_my_phone`. Temperatures in the messages are in °F.

## Automation examples

### Notify when the usual schedule is known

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
