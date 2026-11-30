# Heat Pump Optimizer

[![HACS][hacs-badge]][hacs-url]
[![GitHub Release][release-badge]][release-url]
[![License][license-badge]][license-url]

A Home Assistant integration that learns how your house and heat pump respond to the weather, shows you what heating and cooling actually cost, and can optionally run the thermostat schedule for you.

It starts in **monitor-only** mode. It watches, learns and forecasts, and does not touch your thermostat until you turn control on.

![The Now tab: the last 24 hours and the forecast for the next 24](docs/images/now.png)

## What you get

- **A forecast you can check.** Indoor temperature for the next 24 hours, drawn next to what actually happened, with the forecast error shown. While it is only watching, the forecast follows your thermostat's own schedule, learned from the setpoints it has used.
- **A measured model of your house.** How fast it drifts with the system off, and how fast the heat pump heats and cools, at each outdoor temperature. Learned from your own thermostat history, not from a spec sheet.
- **The whole house, not one wall.** Add room temperature sensors and the model learns from the average of all of them instead of the thermostat alone.
- **Energy views.** Runtime against outdoor temperature, by hour and by month, how long each morning warm-up took, and how much resistance strip heat ran.
- **Optional control.** Holds your comfort range, shapes the morning warm-up around the forecast, widens the range when nobody is home, and backs off when someone changes the thermostat by hand.

## Is it for you?

It fits best if you have one heat pump on one thermostat that Home Assistant can already control. Any `climate` entity that accepts `climate.set_temperature` works, including thermostats with separate heat and cool setpoints.

It is a weaker fit for multi-zone systems. See the [FAQ](docs/faq.md#does-it-work-with-multi-zone-systems-or-mini-splits).

**About savings.** On a flat electricity rate, changing *when* a heat pump runs saves little: expect single-digit percent. Shifting runtime pays when it avoids resistance strip heat, dodges an expensive time-of-use window, or keeps the house comfortable on a day the system would otherwise fall behind. The setpoint you choose usually matters more than the timing, and this integration is built to show you that honestly rather than to promise a number. The reasoning is in [How it works](docs/how-it-works.md#background).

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

Setup has six screens. Only the first needs an answer; the rest are pre-filled or optional, and all of it can be changed later under **Configure**. Changes apply when you save them.

| Screen | What it asks |
|--------|--------------|
| **Equipment** | Your thermostat and weather source. Monitor-only is ticked by default. |
| **HVAC System Specs** | Home size, tonnage, auxiliary heat. Optional. |
| **Air Sensors** | Extra indoor and outdoor sensors. Detected ones are pre-filled. Optional, but see [Room sensors](#room-sensors). |
| **Presence Detection** | People or presence sensors for home and away. Optional. |
| **Thermal Model** | Learn automatically (the default) or restore an exported model. |
| **Temperature Boundaries** | Your comfort range and the safety limits that are never crossed. |

A **Heat Pump** entry then appears in the sidebar.

## What to expect

| When | What happens |
|------|--------------|
| **First hours** | Up to 10 days of your existing thermostat and weather history are replayed, so the model does not start from zero. The Now tab starts forecasting, against your thermostat's usual schedule once it has two days of it. |
| **First two weeks** | Model coverage fills in for the weather you get. The Energy tab builds its hourly and daily views; its trend lines need 10 days. |
| **About a month** | The Twin tab starts reporting. |
| **A new season** | Heating and cooling are learned separately. The first cold snap or heat wave fills in temperatures the model has not seen yet. |

## The dashboard

**Now** (shown above): the last 24 hours and the next 24. Indoor and outdoor temperature, setpoint, the planned setpoint, the range the plan promises to stay within, and when the system ran or is expected to run.

The forecast describes what the house will do, so it follows whoever is setting the temperature. With control on, that is the plan. In monitor-only mode, or while the integration is paused or overridden, it is your thermostat's own program: the current setpoint is held until the time of day your thermostat usually changes it, then its typical weekday or weekend schedule is followed. A note in the header says when the forecast is following the thermostat. On the development house this cut the 24-hour forecast error from 2.5°F to 0.9°F, because the thermostat starts its morning warm-up hours before the plan would.

**Model**: what has been learned. Each dot is a measured rate of temperature change at one outdoor temperature. The bars underneath show how much data backs each degree.

![The Model tab](docs/images/model.png)

**Energy**: where the runtime goes. Daily heating hours against outdoor temperature with a fitted line, runtime by month, heating minutes by hour of day, and how long each morning warm-up took. Days when resistance strip heat ran are marked.

![The Energy tab](docs/images/energy.png)

This example has 21 months behind it because past thermostat history was imported. A new install starts with the days it has seen. If you have a [Beestat](https://beestat.io/) export, the [`import_thermostat_history`](docs/services.md#heatpump_optimizerimport_thermostat_history) service loads earlier seasons.

**Twin**: a model fitted to your house replays each day twice, once with your real schedule and once holding a fixed reference temperature, to estimate what your schedule saves and what one degree costs. It grades its own accuracy and shows no figures until it has about a month of data. The twin simulates your thermostat holding a setpoint, so it works from the thermostat's own reading, not the room-sensor average. This tab is the newest part and is still being validated.

**Overview**: a summary of the above.

The integration also creates about 65 entities for your own dashboards and automations. Most are diagnostic. See the [entity reference](docs/entities.md).

## Room sensors

A thermostat measures one spot. If that spot gets afternoon sun, or the thermostat blends in a remote sensor when a room is occupied, the model learns that as if the whole house did it.

Add indoor temperature sensors during setup, or later under **Configure → Advanced settings → Indoor sensing**, and the model learns from, forecasts and plans against the average of all of them, the thermostat included. The average is kept on the thermostat's scale, so your comfort range and setpoints still mean what they say, and the Now tab draws its indoor line on that scale too.

On the house this was developed on, two weeks of history gave these forecast errors:

| Forecast ahead | Thermostat only | Thermostat + 4 room sensors |
|----------------|-----------------|-----------------------------|
| 1 hour | 0.46°F | 0.24°F |
| 6 hours | 1.11°F | 0.62°F |
| 24 hours | 1.22°F | 0.61°F |

Those figures use the heating runtime and weather that actually happened, so they measure the model alone. Two things help:

- Put sensors in rooms that differ: sunny and shaded sides, upstairs and down.
- Leave out a sensor that sits in moving air or next to equipment. One noisy sensor costs more than it adds.

The average is protected from readings that are not the house changing temperature:

- A sensor that goes quiet is kept for 3 hours; one that reports unavailable is dropped until it returns.
- A sensor reading more than 6°F from the rest is left out until it has been back in line for an hour, so one that gets moved or covered does not drag the average.
- While only the fan is running, the thermostat's reading moves toward the rooms. It is stood in for until 30 minutes after the fan stops.

With no room sensors the model uses the thermostat's own reading, as before. Details are in the [configuration guide](docs/configuration.md#optional-sensors).

## Turning on control

1. Open **Settings → Devices & Services → Heat Pump Optimizer → Configure → Operating mode**
2. Turn off **Monitor only** and save

With control on, the integration:

- keeps the setpoint inside your comfort range and never crosses the safety limits
- starts cautiously and does more as the model gains data for the current weather
- pre-heats or pre-cools only when its own simulation says that beats doing nothing
- pauses for a grace period when someone changes the thermostat by hand

An **Optimizer Enabled** switch stops it at any time. Turning monitor-only back on returns it to watching.

## More

- [Configuration](docs/configuration.md): sensors, energy rates, sleep schedule, presence, calendars, appliances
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
