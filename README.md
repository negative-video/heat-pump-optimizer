# Heat Pump Optimizer

[![HACS][hacs-badge]][hacs-url]
[![GitHub Release][release-badge]][release-url]
[![License][license-badge]][license-url]

A Home Assistant integration that learns how your house and heat pump respond to the weather, reports what heating and cooling cost, and can run the thermostat schedule.

Control is off after setup (monitor only). The integration learns and forecasts, and does not change the thermostat until you turn on the **Control** switch.

![The Home tab: what it is doing, today's energy and cost, two savings figures and learning progress (sample data)](docs/images/home.png)

The screenshots on this page use sample data.

## What it does

- Forecasts indoor temperature for the next 24 hours and plots it against what happened.
- Measures how fast the house drifts, and how fast the heat pump heats and cools, at each outdoor temperature.
- Learns from the average of your room temperature sensors if you add them.
- Fits a twin of the house to its own history and replays each day under other schedules. The twin reports what control saved, what your setpoints save against holding a fixed temperature, and what one degree costs in each direction, in kWh, money and CO₂.
- Shows runtime by outdoor temperature, hour and month, and how much strip heat ran.
- Learns how your thermostat itself behaves, so the twin puts strip heat in the hours your thermostat would: where it starts and stops the compressor, how early it starts for a scheduled step, and when strips come in.
- Learns what the heat pump and its strip heat draw from your whole-home meter, so energy, cost and CO₂ are in real kWh without a power sensor on the unit.
- With control on, holds your comfort range, shapes the morning warm-up around the forecast, widens the range when nobody is home, and pauses when someone changes the thermostat by hand.
- Weighs strip heat when it plans the night: if the morning warm-up is expected to need it, a shallower setback or a stepped warm-up is used when that takes less energy in total.
- Ranks the changes that would save most (a degree, another setback depth, a later warm-up, the thermostat's early start, the strip heat lockout), each with what it costs in comfort.
- With time-of-use or hourly prices, plans around the expensive hours: it pre-heats or pre-cools ahead of them when that makes the day cheaper.
- Prices the hours your house really used under another rate plan, so you can see whether switching plans would pay.
- Says the evening before when backup heat is expected, and in summer when it is cooler outside than in.

## Who it fits

The integration fits one heat pump on one thermostat that Home Assistant can already control. Any `climate` entity that accepts `climate.set_temperature` works, including thermostats with separate heat and cool setpoints. Multi-zone systems are a weaker fit. See the [FAQ](docs/faq.md#does-it-work-with-multi-zone-systems-or-mini-splits).

On a flat electricity rate, changing when a heat pump runs saves little. Expect single-digit percent. Shifting runtime pays when it avoids strip heat, or keeps the house comfortable on a day the system would otherwise fall behind. The setpoint you choose usually matters more than the timing. The reasoning is in [How it works](docs/how-it-works.md#background).

## Install

Requirements:

- Home Assistant 2025.1 or newer
- [HACS](https://hacs.xyz/)
- A thermostat (`climate` entity)
- A `weather` entity with hourly forecasts

[![Open HACS repository][hacs-install-badge]][hacs-install-url]

Or by hand:

1. Open **HACS** → three-dot menu → **Custom repositories**
2. Add `https://github.com/negative-video/heat-pump-optimizer` as an **Integration**
3. Find **Heat Pump Optimizer**, install it, and restart Home Assistant
4. Go to **Settings → Devices & Services → Add Integration** and search for **Heat Pump Optimizer**

## Setup

Setup has six screens. Only the first needs an answer. The rest are pre-filled or optional. Each thermostat can have one entry.

| Screen | What it asks |
|--------|--------------|
| **Equipment** | Your thermostat and weather source, and whether to start in monitor only (ticked by default). |
| **HVAC system** | Home size, tonnage, auxiliary heat. Optional. |
| **Air sensors** | Extra indoor and outdoor sensors. Detected ones are pre-filled. Optional, but see [Room sensors](#room-sensors). |
| **Presence** | People or presence sensors for home and away. Optional. |
| **Thermal model** | Learn automatically (the default) or restore an exported model. |
| **Temperature boundaries** | Your comfort range and the safety limits that are never crossed. |

A **Heat Pump** entry then appears in the sidebar.

To change the thermostat or weather source later, use **Reconfigure** in the three-dot menu on the integration's page. What has been learned is kept. Every other option is under **Configure**. See the [configuration guide](docs/configuration.md).

## What to expect

| When | What happens |
|------|--------------|
| First hours | Up to 10 days of existing thermostat and weather history are replayed. The Today tab starts forecasting, and follows your thermostat's usual schedule once it has two days of it. |
| First two weeks | Model coverage fills in for the weather you get. The Energy tab's trend lines need 10 days. |
| About a month | The twin starts reporting on the Home and Savings tabs. It is fitted on about four weeks of your days and graded against your real runtime before it shows a figure. |
| Once control is on | The effect of control is measured against your usual schedule, and the meter check compares metered energy on those days with the days control was off. |
| After you add a whole-home meter | The learned power draw appears on the Energy tab once there is a week of days and 30 hours of running. Days already replayed and the meter's own history count, so that can be the same day. Each day's strip heat is then checked against the meter when its readings arrive. See [Learning the power draw](docs/configuration.md#learning-the-power-draw-from-a-whole-home-meter). |
| A new season | Heating and cooling are learned separately. The first cold snap or heat wave fills in temperatures the model has not seen yet. |
| After work on the house | Add a [checkpoint](#when-the-house-changes-checkpoints). The model relearns from that day and the panel compares the house before and after. |

On the first day the Home tab shows what it is waiting for, step by step, and no savings figure:

![The Home tab on the first day: monitoring only, no savings figures yet, and the learning steps with what each still needs (sample data)](docs/images/home-first-day.png)

## The dashboard

| Tab | What it shows |
|-----|---------------|
| **Home** | What the integration is doing, today's energy and cost, two savings figures with how well they are checked, the changes that would save most, and learning progress. On the first days it shows what your thermostat's history already says about the house. |
| **Today** | The last 24 hours and the forecast for the next 24, with setpoints and when the system ran or is expected to run. |
| **House** | The measured rate of temperature change at each outdoor temperature, and how much data backs each degree. |
| **Energy** | Heating hours against outdoor temperature, runtime by month and by hour of day, morning warm-up times, and days when strip heat ran. A **Meter check** card says whether your metered energy agrees with the twin, and a **Power draw** card shows what the heat pump draws at each outdoor temperature. |
| **Savings** | The twin in detail: each day replayed under your real setpoints, your usual schedule, the plan, a fixed reference temperature, and a degree either side. What a degree costs today and over a month, what a setback of each depth saves, and your rates against another rate plan. |

![The Today tab: the last 24 hours and the forecast for the next 24](docs/images/today.png)

With control on, the forecast follows the plan. With control off, or while the integration is paused or overridden, the forecast follows your thermostat's own program. On the development house this cut the 24-hour forecast error from 2.5°F to 0.9°F.

![The House tab](docs/images/house.png)

![The Energy tab](docs/images/energy.png)

With a whole-home meter, the Energy tab also shows what the heat pump draws at each outdoor temperature, fitted to the meter:

![Power draw by outdoor temperature: about 3.4 to 3.6 kW while heating, and what backup heat adds (sample data)](docs/images/power-draw.png)

If you have a [Beestat](https://beestat.io/) export, the [`import_thermostat_history`](docs/services.md#heatpump_optimizerimport_thermostat_history) service loads earlier seasons into the Energy tab, the twin and the learned power draw.

![The Savings tab](docs/images/savings.png)

No savings figures are shown while the twin's accuracy grade is poor. The check is on the Savings tab under **How we know**: each day's metered energy beside what the twin simulated for the same day and settings.

![How we know: the twin's daily energy drawn over the metered energy, with its grade (sample data)](docs/images/savings-proof.png)

See [How it works](docs/how-it-works.md#how-the-twin-reports-savings).

The integration also creates entities for your own dashboards and automations. A bare install (thermostat and weather only) has 36, or 37 if the thermostat reports humidity. See the [entity reference](docs/entities.md).

## Room sensors

A thermostat measures one spot. If that spot gets afternoon sun, or the thermostat blends in a remote sensor when a room is occupied, a model that learns from the thermostat alone treats the change as the whole house changing temperature.

Add indoor temperature sensors during setup, or later under **Configure → Advanced settings → Indoor sensing**. The models then learn from the house temperature (H), the equal-weight average of the room sensors. What the thermostat reads above H is kept for each hour of the day as the thermostat offset (b). Comfort ranges, setpoints and the Today tab stay on the thermostat's scale, H + b.

On the development house, two weeks of history gave these forecast errors:

| Forecast ahead | Thermostat only | Thermostat + 4 room sensors |
|----------------|-----------------|-----------------------------|
| 1 hour | 0.46°F | 0.24°F |
| 6 hours | 1.11°F | 0.62°F |
| 24 hours | 1.22°F | 0.61°F |

Put sensors in rooms that differ: sunny and shaded sides, upstairs and down. Leave out a sensor that sits in moving air or next to equipment. The [configuration guide](docs/configuration.md#indoor-temperature-h--b) explains how H is built and which readings are left out.

## When the house changes: checkpoints

New windows, attic insulation, air sealing or a new heat pump change how the house behaves. Everything the integration learned before then describes a house that no longer exists: it would forecast with the old drift, price runtime at the old equipment's draw, and blur the old and new houses together for months while the averages caught up.

A checkpoint tells the integration the date and what changed. It does two things:

1. **Relearns the house from that day**, cleanly, without the old house mixed in.
2. **Measures the change**: energy, cost, CO₂, and the house's own figures, before against after.

![The Home tab card after a checkpoint: "Since new windows", heating 25% less, the amount saved and the days it rests on (sample data)](docs/images/checkpoint-home.png)

### Adding one

Open the panel's **House** tab and use **Changed the house?**, on the day of the work or afterwards. The same thing as an action, from **Developer tools → Actions**:

```yaml
action: heatpump_optimizer.add_checkpoint
data:
  kind: envelope        # envelope, equipment or both
  label: New windows    # shown on the panel as "Since new windows"
  date: "2026-12-03"    # the day the work began; defaults to today
  work_days: 3          # optional: days the job took
  note: Triple pane, whole house.
```

| Field | What it means |
|-------|---------------|
| `kind` | `envelope` for windows, insulation or air sealing. `equipment` for a new heat pump or air handler. `both` when they happened together. |
| `label` | A short name. The panel titles its cards "Since" plus this label. |
| `date` | The day the work began. It can be in the past. It cannot be in the future or before an earlier checkpoint. |
| `work_days` | How long the job took, 0 to 30. Those days belong to neither the old house nor the new one, so a week with a wall open does not count against either. |
| `note` | Anything worth remembering. Shown in the drawer. |

### What is relearned and what is kept

| What the integration knows | Envelope change | Equipment change |
|----------------------------|-----------------|------------------|
| Drift, and heating and cooling response at each outdoor temperature | Starts again | Starts again |
| The twin's model of the house | Old model kept for comparison; a new one starts | Same |
| Power draw at each outdoor temperature | Kept | Refitted from the checkpoint on |
| When backup heat comes on | Starts again | Starts again |
| Duct strip detection | Kept | Starts again |
| Energy per degree-day and the heating-hours trend | Fitted from the checkpoint on | Same |
| Forecast accuracy scores | Start again | Start again |
| Thermostat offset, your usual schedule, lifetime totals | Kept | Kept |

Nothing dated is deleted. Daily records, hourly power readings and energy days stay on record and still draw on the charts. The integration only stops reading the old ones when it describes the house as it is now.

Three details matter here:

- **History replays stop at the checkpoint.** A fresh model normally replays up to 10 days of recorder history. After a checkpoint it reaches back only to the first day of the changed house, so the old house cannot teach the new model.
- **Old days keep their price.** After an equipment change, days before the checkpoint stay priced at what the old equipment drew, whatever you later set for the new unit.
- **A running A/B trial is stopped.** A trial that straddles the change would compare two different houses.

While the model relearns, control behaves as it does on a new install: cautious until the model has data for the current weather. Expect the response model to fill in over about two weeks and the savings twin to report again after about four.

### How the change is measured

Comparing last month's bill with this month's says little, because the weather, your setpoints and your tariff all moved too. The integration holds those still.

**The main figure.** The model of the house as it was is kept. On every day after the checkpoint it is run with that day's real weather and your real setpoints, and the result is set against what the house actually used. The difference is the change from the work alone. Cost and CO₂ use one rate and one carbon figure on both sides, so a tariff change is not read as an improvement.

**The cross-check.** The meter alone, in energy per degree-day, before against after, using only weather both sides saw. It cannot tell a change in settings from a change in the house, which is why it is the check and not the headline. It is shown in the drawer.

**The house's own figures**, before and now, each marked better, worse or about the same:

- time constant (how long the house holds its temperature)
- heat lost per hour in the cold, and gained per hour in the heat
- heating and cooling rate
- energy per degree-day
- after an equipment change: heating and cooling draw, backup heat draw, and the temperature below which backup heat comes on

![The House tab card: the change, then each figure before and now, marked better or about the same, and what is still being learned (sample data)](docs/images/checkpoint.png)

The proof is one click down, in the House tab's **How we know** drawer: both sides in kWh, the difference in cost and CO₂, the margin, days left out, and the meter cross-check.

![The drawer: house before 331 kWh, used 247 kWh, margin of 7%, one day left out, and the meter alone reading 25% less per degree-day (sample data)](docs/images/checkpoint-proof.png)

### What it will not claim

- **Too small to tell yet.** A change smaller than the model's own margin shows no number. The margin comes from the day-to-day scatter on both sides.
- **Fourteen days first.** No figure until there are 14 days to compare.
- **Only weather both houses saw.** A day colder or hotter than anything the old house was measured in is left out, and the drawer says how many were.
- **Heating and cooling apart.** A job done in December says nothing about cooling until summer. The cooling figure appears on its own when there are cooling days.
- **Only a checked model.** If the old model was not within its accuracy grade when the checkpoint was made, the main figure is withheld and the meter cross-check is all you get.
- **No verdict from a half-learned model.** The house's own figures (time constant, drift, heating rate) appear once the new model has 14 days and has caught up with the old one's coverage. Before that, the same house would read as changed.
- **Only a clean old model.** Make the checkpoint within a week of the work. Until you do, the model keeps learning the changed house as if it were the old one. Entered more than 7 days late, the main figure is withheld and the meter cross-check is all you get.

Five days after the same job, the card shows a dash and says what it is waiting for:

![The same card five days in: no figure, "9 more days needed" (sample data)](docs/images/checkpoint-early.png)

### Where it shows

- **Home**: one card, "Since new windows", with the change and how many days it rests on.
- **House**: the same figure with the before-and-now table.
- **House → How we know**: every unit (kWh, cost, CO₂, margin), the meter cross-check, days left out, your note and earlier checkpoints.

Nothing appears on the panel until a checkpoint exists.

### Backdating, several checkpoints and undo

- **Backdating.** A checkpoint can be dated in the past. The twin refits from the days since, which it keeps for 60 days. The response model is refilled from at most 10 days of recorder history. Dated further back than that, the new model starts thin and fills in as it runs.
- **Several checkpoints.** Each is compared with the house just before it. Two changes less than 30 days apart cannot be told apart and are measured together; the panel says so.
- **Undo.** `heatpump_optimizer.remove_checkpoint` takes the latest checkpoint back and restores the model from before it. Days recorded since are kept. Only the latest checkpoint can be taken back.

```yaml
action: heatpump_optimizer.remove_checkpoint
```

See [Services](docs/services.md#heatpump_optimizeradd_checkpoint--remove_checkpoint) for the response each action returns, and [How it works](docs/how-it-works.md#checkpoints) for the detail.

## Turning on control

Turn on the **Control** switch on the integration's device page (**Settings → Devices & Services → Heat Pump Optimizer**). It applies at once.

With control on, the integration:

- keeps the setpoint inside your comfort range and never crosses the safety limits
- starts cautiously and does more as the model gains data for the current weather
- pre-heats or pre-cools only when its simulation says that beats doing nothing
- pauses for a grace period when someone changes the thermostat by hand

Turning the switch off returns the integration to monitor only. The `pause` and `resume` services are there for automations.

## More

- [Configuration](docs/configuration.md): sensors, energy, price and carbon, sleep schedule, presence, calendars, appliances
- [Entity reference](docs/entities.md)
- [Services, events and automation examples](docs/services.md)
- [How it works](docs/how-it-works.md)
- [Troubleshooting and FAQ](docs/faq.md)
- [Math](docs/math.md)
- [Changelog](CHANGELOG.md)

## Status

This is a young project. It has been developed and run on one house so far: a ducted heat pump with electric strip heat and an Ecobee thermostat, in °F. Other thermostats and °C are handled in the code but have had far less use.

The twin learns each thermostat's behaviour from that house's own runs, but which behaviours it looks for came from one Ecobee: a start and stop point around the setpoint, a reading that sags while the compressor runs, an early start for scheduled steps, and strips staged in by runtime. A thermostat that works differently may fit less well. The Savings tab's **How we know** drawer shows how the twin's compressor and strip hours compare with the real ones, and no savings figure is shown while that grade is poor.

Reports from other setups are welcome in the [issue tracker](https://github.com/negative-video/heat-pump-optimizer/issues).

## License

MIT License. See [LICENSE](LICENSE) for details.

[hacs-badge]: https://img.shields.io/badge/HACS-Custom-41BDF5.svg
[hacs-url]: https://hacs.xyz/
[release-badge]: https://img.shields.io/github/v/release/negative-video/heat-pump-optimizer
[release-url]: https://github.com/negative-video/heat-pump-optimizer/releases
[license-badge]: https://img.shields.io/github/license/negative-video/heat-pump-optimizer
[license-url]: https://github.com/negative-video/heat-pump-optimizer/blob/main/LICENSE
[hacs-install-badge]: https://my.home-assistant.io/badges/hacs_repository.svg
[hacs-install-url]: https://my.home-assistant.io/redirect/hacs_repository/?owner=negative-video&repository=heat-pump-optimizer&category=integration
