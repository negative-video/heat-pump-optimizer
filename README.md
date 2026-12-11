# Heat Pump Optimizer

[![HACS][hacs-badge]][hacs-url]
[![GitHub Release][release-badge]][release-url]
[![License][license-badge]][license-url]

A Home Assistant integration that learns how your house and heat pump respond to the weather, reports what heating and cooling cost, and can run the thermostat schedule.

Control is off after setup (monitor only). The integration learns and forecasts, and does not change the thermostat until you turn on the **Control** switch.

![The Home tab: what it is doing, today's energy and cost, the twin's figures and learning progress (sample data)](docs/images/home.png)

The screenshots on this page use sample data.

## What it does

- Forecasts indoor temperature for the next 24 hours and plots it against what happened.
- Measures how fast the house drifts, and how fast the heat pump heats and cools, at each outdoor temperature.
- Learns from the average of your room temperature sensors if you add them.
- Fits a twin of the house to its own history and replays each day under other schedules. The twin reports what control saved, what your setpoints save against holding a fixed temperature, and what one degree costs in each direction, in kWh, money and CO₂.
- Shows runtime by outdoor temperature, hour and month, and how much strip heat ran.
- Learns what the heat pump and its strip heat draw from your whole-home meter, so energy, cost and CO₂ are in real kWh without a power sensor on the unit.
- With control on, holds your comfort range, shapes the morning warm-up around the forecast, widens the range when nobody is home, and pauses when someone changes the thermostat by hand.
- Weighs strip heat when it plans the night: if the morning warm-up is expected to need it, a shallower setback or a stepped warm-up is used when that takes less energy in total.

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

## The dashboard

| Tab | What it shows |
|-----|---------------|
| **Home** | What the integration is doing, today's energy and cost, the twin's three figures, and learning progress. |
| **Today** | The last 24 hours and the forecast for the next 24, with setpoints and when the system ran or is expected to run. |
| **House** | The measured rate of temperature change at each outdoor temperature, and how much data backs each degree. |
| **Energy** | Heating hours against outdoor temperature, runtime by month and by hour of day, morning warm-up times, and days when strip heat ran. A **Meter check** card says whether your metered energy agrees with the twin, and a **Power draw** card shows what the heat pump draws at each outdoor temperature. |
| **Savings** | The twin in detail: each day replayed under your real setpoints, your usual schedule, the plan, a fixed reference temperature, and a degree either side. |

![The Today tab: the last 24 hours and the forecast for the next 24](docs/images/today.png)

With control on, the forecast follows the plan. With control off, or while the integration is paused or overridden, the forecast follows your thermostat's own program. On the development house this cut the 24-hour forecast error from 2.5°F to 0.9°F.

![The House tab](docs/images/house.png)

![The Energy tab](docs/images/energy.png)

If you have a [Beestat](https://beestat.io/) export, the [`import_thermostat_history`](docs/services.md#heatpump_optimizerimport_thermostat_history) service loads earlier seasons into the Energy tab, the twin and the learned power draw.

![The Savings tab](docs/images/savings.png)

No savings figures are shown while the twin's accuracy grade is poor. See [How it works](docs/how-it-works.md#how-the-twin-reports-savings).

The integration also creates entities for your own dashboards and automations. A bare install (thermostat and weather only) has 34, or 35 if the thermostat reports humidity. See the [entity reference](docs/entities.md).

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

This is a young project. It has been developed and run on one house so far: a ducted heat pump with electric strip heat and an Ecobee thermostat, in °F. Other thermostats and °C are handled in the code but have had far less use. Reports from other setups are welcome in the [issue tracker](https://github.com/negative-video/heat-pump-optimizer/issues).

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
