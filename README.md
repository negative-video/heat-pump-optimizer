# Heat Pump Optimizer

[![HACS][hacs-badge]][hacs-url]
[![GitHub Release][release-badge]][release-url]
[![License][license-badge]][license-url]

A Home Assistant integration that learns how your house and heat pump respond to the weather, shows you what heating and cooling actually cost, and can optionally run the thermostat schedule for you.

It starts with control off (monitor only). It watches, learns and forecasts, and does not touch your thermostat until you turn on the **Control** switch.

![The Home tab: what it is doing, today's energy and cost, the twin's figures and learning progress (sample data)](docs/images/home.png)

## What you get

- **A forecast you can check.** Indoor temperature for the next 24 hours, drawn next to what actually happened, with the forecast error shown. While it is only watching, the forecast follows your thermostat's own schedule, learned from the setpoints it has used.
- **A measured model of your house.** How fast it drifts with the system off, and how fast the heat pump heats and cools, at each outdoor temperature. Learned from your own thermostat history, not from a spec sheet.
- **The whole house, not one wall.** Add room temperature sensors and the models learn from the average of the rooms instead of the thermostat alone.
- **One savings story, checked by your meter.** A twin of your house, fitted to its own history, replays every day under other schedules. It reports what the optimizer saved, what your setpoints save against holding a fixed temperature, and what one degree costs both ways, in kWh, money and CO₂ priced hour by hour.
- **Energy views.** Runtime against outdoor temperature, by hour and by month, how long each morning warm-up took, and how much resistance strip heat ran.
- **Optional control.** Holds your comfort range, shapes the morning warm-up around the forecast, widens the range when nobody is home, and backs off when someone changes the thermostat by hand.

## Is it for you?

It fits best if you have one heat pump on one thermostat that Home Assistant can already control. Any `climate` entity that accepts `climate.set_temperature` works, including thermostats with separate heat and cool setpoints.

It is a weaker fit for multi-zone systems. See the [FAQ](docs/faq.md#does-it-work-with-multi-zone-systems-or-mini-splits).

**About savings.** On a flat electricity rate, changing *when* a heat pump runs saves little: expect single-digit percent. Shifting runtime pays when it avoids resistance strip heat, or keeps the house comfortable on a day the system would otherwise fall behind. The setpoint you choose usually matters more than the timing, and this integration is built to show you that honestly rather than to promise a number. The reasoning is in [How it works](docs/how-it-works.md#background).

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

Setup has six screens. Only the first needs an answer; the rest are pre-filled or optional. Each thermostat gets one entry: adding the same thermostat twice is refused.

| Screen | What it asks |
|--------|--------------|
| **Equipment** | Your thermostat and weather source, and whether to start in monitor only (ticked by default). |
| **HVAC System Specs** | Home size, tonnage, auxiliary heat. Optional. |
| **Air Sensors** | Extra indoor and outdoor sensors. Detected ones are pre-filled. Optional, but see [Room sensors](#room-sensors). |
| **Presence Detection** | People or presence sensors for home and away. Optional. |
| **Thermal Model** | Learn automatically (the default) or restore an exported model. |
| **Temperature Boundaries** | Your comfort range and the safety limits that are never crossed. |

A **Heat Pump** entry then appears in the sidebar.

Afterwards, control is the **Control** switch (see [Turning on control](#turning-on-control)). The thermostat and weather source are changed with **Reconfigure** on the integration's page (three-dot menu), and what has been learned is kept. Everything else is under **Configure**, and applies when you save it. The [configuration guide](docs/configuration.md) covers every option.

## What to expect

| When | What happens |
|------|--------------|
| **First hours** | Up to 10 days of your existing thermostat and weather history are replayed, so the model does not start from zero. The Today tab starts forecasting, against your thermostat's usual schedule once it has two days of it. |
| **First two weeks** | Model coverage fills in for the weather you get. The Energy tab builds its hourly and daily views; its trend lines need 10 days. |
| **About a month** | The twin starts reporting on the Home and Savings tabs. It fits itself on about four weeks of your days and grades itself against your real runtime before it shows a figure. |
| **Once control is on** | The optimizer's effect is measured against your usual schedule, and the meter check compares your metered energy on those days with your optimizer-off days. |
| **A new season** | Heating and cooling are learned separately. The first cold snap or heat wave fills in temperatures the model has not seen yet. |

## The dashboard

**Home**: the one-page summary. What the integration is doing, in a sentence; today's energy and cost; the twin's three figures (what the optimizer saved, savings against holding a reference temperature, and what one degree costs both ways); and how far learning has come.

The screenshots on this page use sample data.

**Today**: the last 24 hours and the next 24. Indoor and outdoor temperature, setpoint, the planned setpoint, the range the plan promises to stay within, and when the system ran or is expected to run.

The forecast describes what the house will do, so it follows whoever is setting the temperature. With control on, that is the plan. With control off, or while the integration is paused or overridden, it is your thermostat's own program: the current setpoint is held until the time of day your thermostat usually changes it, then its typical weekday or weekend schedule is followed. A note in the header says when the forecast is following the thermostat. On the development house this cut the 24-hour forecast error from 2.5°F to 0.9°F, because the thermostat starts its morning warm-up hours before the plan would.

![The Today tab: the last 24 hours and the forecast for the next 24](docs/images/today.png)

**House**: what has been learned. Each dot is a measured rate of temperature change at one outdoor temperature. The bars underneath show how much data backs each degree.

![The House tab](docs/images/house.png)

**Energy**: where the runtime goes. Daily heating hours against outdoor temperature with a fitted line, runtime by month, heating minutes by hour of day, and how long each morning warm-up took. Days when resistance strip heat ran are marked. A **Meter check** card compares your metered energy with the twin's figure for what the optimizer saved, and says whether the two agree.

![The Energy tab](docs/images/energy.png)

A new install starts with the days it has seen. If you have a [Beestat](https://beestat.io/) export, the [`import_thermostat_history`](docs/services.md#heatpump_optimizerimport_thermostat_history) service loads earlier seasons.

**Savings**: the twin in detail. A model fitted to your house replays each day under your real setpoints and under other schedules: your usual schedule, the optimizer's plan, a fixed reference temperature, and a degree either side of your setpoints. Every figure is in kWh, money and CO₂, with each hour's energy priced at that hour's rate and grid carbon intensity. The twin grades its own accuracy against your real runtime and shows no savings figures while the grade is poor. The details are in [How it works](docs/how-it-works.md#how-the-twin-reports-savings).

![The Savings tab](docs/images/savings.png)

The integration also creates entities for your own dashboards and automations: about a dozen everyday ones and the rest diagnostics. A bare install (thermostat and weather only) has 31, or 32 if the thermostat reports humidity; features you set up add their own. See the [entity reference](docs/entities.md).

## Room sensors

A thermostat measures one spot. If that spot gets afternoon sun, or the thermostat blends in a remote sensor when a room is occupied, a model that learns from the thermostat learns that as if the whole house did it.

Add indoor temperature sensors during setup, or later under **Configure → Advanced settings → Indoor sensing**, and the integration keeps two numbers apart:

- **The house (H)**: the average of your room sensors, each counted equally. Every model learns from it.
- **The thermostat offset (b)**: what the thermostat reads above the house. It is kept for each hour of the day, because it follows the thermostat's comfort settings (an Ecobee blending its bedroom sensor at night, for example).

The thermostat acts on its own reading, so every simulated thermostat (the plan, the forecast of your thermostat's schedule, and the twin) runs while H + b is on the wrong side of its setpoint. Comfort ranges, setpoints and the Today tab stay on the thermostat's scale, so they still mean what they say. The **Indoor temperature** entity is H + b; its attributes show the house, the thermostat and the offset. With no room sensors, H is the thermostat's own reading and b is 0.

On the house this was developed on, two weeks of history gave these forecast errors:

| Forecast ahead | Thermostat only | Thermostat + 4 room sensors |
|----------------|-----------------|-----------------------------|
| 1 hour | 0.46°F | 0.24°F |
| 6 hours | 1.11°F | 0.62°F |
| 24 hours | 1.22°F | 0.61°F |

Those figures use the heating runtime and weather that actually happened, so they measure the model alone.

What you can do:

- Put sensors in rooms that differ: sunny and shaded sides, upstairs and down.
- Leave out a sensor that sits in moving air or next to equipment. One noisy sensor costs more than it adds.
- A temperature sensor on the thermostat's own device can be included; it counts as one more room. Use it only if it reports the thermostat's own sensor and not its blended reading.

What the integration does on its own:

- Rooms are never weighted by who is in them. Occupancy weighting (room-aware sensing) only feeds the feels-like temperature.
- Each sensor's usual difference from the house is remembered, so a sensor that drops out or comes back does not move H. A sensor that goes quiet is kept for 3 hours; one that reports unavailable is left out until it returns.
- A reading more than 6°F from the median of all readings, the thermostat's included, is left out until it has been back in line for an hour, so one that gets moved or covered does not drag the average.
- While only the fan is running, and for 30 minutes after, sensors on the thermostat's own device are set aside and the offset is not updated: the moving air pulls their reading toward the rooms.

Details are in the [configuration guide](docs/configuration.md#indoor-temperature-h--b).

## Turning on control

Turn on the **Control** switch on the integration's device page (**Settings → Devices & Services → Heat Pump Optimizer**). It applies at once.

With control on, the integration:

- keeps the setpoint inside your comfort range and never crosses the safety limits
- starts cautiously and does more as the model gains data for the current weather
- pre-heats or pre-cools only when its own simulation says that beats doing nothing
- pauses for a grace period when someone changes the thermostat by hand

Turning the switch off returns it to watching. The `pause` and `resume` services are there for automations; the **Status** entity reads **Paused** while they hold it.

## More

- [Configuration](docs/configuration.md): sensors, energy, price and carbon, sleep schedule, presence, calendars, appliances
- [Entity reference](docs/entities.md)
- [Services, events and automation examples](docs/services.md)
- [How it works](docs/how-it-works.md)
- [Troubleshooting and FAQ](docs/faq.md)
- [Math](docs/math.md)
- [Changelog](CHANGELOG.md)

## Status

This is a young project. It has been developed and run on one house so far: a ducted heat pump with electric strip heat and an Ecobee thermostat, in °F. Other thermostats and °C are handled in the code but have had far less use. Reports from different setups are welcome in the [issue tracker](https://github.com/negative-video/heat-pump-optimizer/issues).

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
