# What to connect

[Back to the README](../README.md)

The integration runs on a thermostat and a weather source. Everything else is optional, and each thing you connect makes a specific part better. Setup asks for the first five on its **Data sources** screen. All of them can be added later under **Configure → Data sources**.

Ordered by how much they add.

| Connect | What it adds | Without it |
|---------|--------------|------------|
| **Whole-home energy meter** (a long-term statistic, such as a utility or panel meter) | Energy and cost in metered kWh. The heat pump's draw at each outdoor temperature and the size of the backup heat are worked out from the meter and the hours it ran. The twin is checked against the meter. | Energy is rated watts times runtime. |
| **Electricity price** (a rate entity or a flat rate) | Every figure in money: today's cost, savings, the cost of a degree. Time-of-use windows and rate plan comparison. | Figures stay in kWh. |
| **Room temperature sensors** | The model learns the house, not one spot on a wall. On the development house the 24-hour forecast error halved (1.22°F to 0.61°F with four sensors). | The thermostat's own reading. Sun on the thermostat reads as the whole house warming. |
| **Outdoor temperature sensor** | Your own outdoor reading in place of the weather service's. Weather services are scored against it and the better one is used. | The weather service's current temperature. |
| **Backup heat type and size** (on the House and equipment screen) | Backup heat counted at its real size, and the entities and warnings for it. | A generic size until the meter has measured it. |
| **Room and outdoor humidity** | Feels-like temperature, and the summer "cooler outside" notice checks the dew point. | The thermostat's humidity, if it reports one. |
| **HVAC power sensor** (a real meter on the unit) | Measured power in place of every estimate. | The draw learned from the whole-home meter. |
| **People or presence sensors** | A wider comfort range while nobody is home, with control on. | Always treated as home. |
| **Calendars** | Pre-conditioning for a known arrival, with control on. | None. |
| **Grid carbon intensity** | CO₂ figures weighted hour by hour. | A fixed figure, or none. |
| **Solar production, wind speed, sun** | Net power, wind chill on the backup heat threshold, solar gain. | Left out. |
| **A [Beestat](https://beestat.io/) export** | Earlier seasons of an Ecobee's history, for the house chart, the twin and the learned power draw. See [`import_thermostat_history`](services.md#heatpump_optimizerimport_thermostat_history). | Up to 10 days of recorder history. |

## Which sensors to pick

- **Room sensors**: rooms that differ, sunny and shaded sides, upstairs and down. Leave out a sensor in moving air or next to equipment. See [Room sensors](configuration.md#room-sensors).
- **Whole-home meter**: the statistic the Energy dashboard uses for grid consumption. Hourly readings that arrive a day late are fine. See [Learning the power draw](configuration.md#learning-the-power-draw-from-a-whole-home-meter).
- **HVAC power sensor**: only a real meter. A template that multiplies a fixed wattage by the running state adds nothing, and hides what the meter would have taught.
