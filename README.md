# Heat Pump Optimizer

[![HACS][hacs-badge]][hacs-url]
[![GitHub Release][release-badge]][release-url]
[![License][license-badge]][license-url]

A Home Assistant integration that learns how your house and heat pump respond to the weather, reports what heating and cooling cost, and can run the thermostat schedule.

After setup it only monitors: it learns and forecasts, and does not change the thermostat until you turn on the **Control** switch.

![The top of the panel: indoor and outdoor now, today's cost, what comes next, and two days by hour with the forecast (sample data)](docs/images/panel.png)

## What it does

- Forecasts indoor temperature for the next 24 hours and plots it against what happened.
- Measures how fast the house drifts, and how fast the heat pump heats and cools, at each outdoor temperature.
- Learns what the heat pump and its backup heat draw from your whole-home meter. No power sensor on the unit is needed.
- Fits a twin of the house to its own history and replays each day under other schedules: what control saved, what a degree costs, what a setback saves.
- Warns the evening before backup heat is expected, and in summer when it is cooler outside than in.
- With control on, holds your comfort range, shapes the morning warm-up around the forecast, widens the range when nobody is home, and pauses when someone changes the thermostat by hand.

## Who it fits

The integration fits one heat pump on one thermostat that Home Assistant can already control. Any `climate` entity that accepts `climate.set_temperature` works, including thermostats with separate heat and cool setpoints. Multi-zone systems are a weaker fit. See the [FAQ](docs/faq.md#does-it-work-with-multi-zone-systems-or-mini-splits).

On a flat electricity rate, changing when a heat pump runs saves little. Expect single-digit percent. It pays more when it avoids backup heat or the system would otherwise fall behind. The setpoint usually matters more than the timing. See [How it works](docs/how-it-works.md#background).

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

Setup has three screens. Only the first needs an answer. Each thermostat can have one entry.

| Screen | What it asks |
|--------|--------------|
| **Thermostat and weather** | Your thermostat and one or more weather sources. |
| **Data sources** | Room and outdoor sensors (detected ones are pre-filled), your whole-home energy meter, and your electricity price. All optional. [What to connect](docs/what-to-connect.md) lists what each adds. |
| **House and equipment** | Home size, heat pump size, backup heat. Optional. |

A **Heat Pump** entry then appears in the sidebar. Comfort limits are not needed until you turn on control.

Everything else is under **Configure**, in four areas: **Data sources**, **House and equipment**, **The plan** and **Extras**. See the [configuration guide](docs/configuration.md). To change the thermostat or weather source, use **Reconfigure** in the three-dot menu on the integration's page. What has been learned is kept either way.

## What to expect

| When | What happens |
|------|--------------|
| First hours | Up to 10 days of existing thermostat and weather history are replayed. The panel starts forecasting. |
| First two weeks | The house model fills in for the weather you get. The trend lines on the house chart need 10 days. |
| About a month | The twin, a model fitted to your own days, starts reporting savings. It is graded against your real runtime before it shows a figure. |
| A new season | Heating and cooling are learned separately. |
| After work on the house | Add a [checkpoint](docs/checkpoints.md). The model relearns from that day and the panel compares the house before and after. |

The panel lists what it is still waiting for:

![The panel on the first day: monitoring only, and the learning steps with what each still needs (sample data)](docs/images/first-day.png)

## The dashboard

One page. Each section has a line of figures and a chart. Tables and model checks are in the drawers under each chart.

| Section | What it shows |
|---------|---------------|
| **Top** | Indoor and outdoor now, today's cost, the next start, and what control would change. |
| **Timeline** | Two days by hour with the forecast, five weeks by day against typical for the weather, or every month on record. |
| **By outdoor temperature** | Cost of a day at any outdoor temperature. Also hours run, heating and heat loss rates, and power draw. |
| **Savings** | Changes the twin tried, in money a month, with the model's error marked. |
| **Accuracy** | Forecast and energy model error, against your thermostat and meter. |

![By outdoor temperature: each day's cost against its outdoor temperature, with the typical line and where the next 24 hours land (sample data)](docs/images/by-temperature.png)

![Savings: changes the twin tried, in money a month. Accuracy: forecast error by lead time (sample data)](docs/images/savings-accuracy.png)

No savings figure is shown while the twin's accuracy grade is poor, and a result smaller than the twin can tell reads "too small to tell yet". See [How it works](docs/how-it-works.md#how-the-twin-reports-savings).

The integration also creates entities for your own dashboards and automations: 28 on a bare install, 22 of them switched on. See the [entity reference](docs/entities.md).

## Turning on control

Set your comfort range first, under **Configure → The plan → Comfort range**. The top of the panel shows the range control would keep to, and how the plan differs from your thermostat's own schedule over the next day.

Then press **Turn on control** at the top of the panel, or turn on the **Control** switch on the device page. It applies at once. With control on, the integration:

- keeps the setpoint inside your comfort range and never crosses the safety limits
- starts cautiously and does more as the model gains data for the current weather
- pre-heats or pre-cools only when its simulation says that beats doing nothing
- pauses for a grace period when someone changes the thermostat by hand

Turning it off returns the integration to monitor only.

## More

- [What to connect](docs/what-to-connect.md): each data source and what it adds
- [Configuration](docs/configuration.md): every option, by area
- [Checkpoints](docs/checkpoints.md): new windows, insulation or a new heat pump
- [Entity reference](docs/entities.md)
- [Services, events and automation examples](docs/services.md)
- [How it works](docs/how-it-works.md)
- [Troubleshooting and FAQ](docs/faq.md)
- [Math](docs/math.md)
- [Changelog](CHANGELOG.md)

## Status

A young project, developed and run on one house so far: a ducted heat pump with electric backup heat and an Ecobee thermostat, in °F. Other thermostats and °C are handled in the code but have had far less use.

The twin learns each thermostat's behavior from that house's own runs. The behaviors it looks for came from one Ecobee: a start and stop point around the setpoint, a reading that sags while the compressor runs, an early start for scheduled steps, and strips staged in by runtime. A thermostat that works differently may fit less well. The panel's **Model vs. meter by day** drawer compares the twin's compressor and strip hours with the real ones.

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
