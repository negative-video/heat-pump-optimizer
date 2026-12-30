# What the house taught us

Findings from the December 2026 review of the forecast math. Read this before
changing the house model, the simulated thermostat, or how either is scored.
All of it was measured on one house: 20 months of five-minute thermostat
exports (about 850 h of heating and 2,300 h of cooling) and 11 December days with
six room sensors. The effects are physics and should hold elsewhere. The sizes
are this house's own.

## A forecast miss is a finding

- **Weather was not the cause.** Weather services missed by 3 to 4°F, yet
  replaying the forecasts with the weather and the setpoints that really came
  gave the same misses as the live ones (0.60/0.68/0.78/0.87/0.95°F at
  1/3/6/12/24 h, against 0.58/0.81/0.82/0.88/0.97 live).
- **Beating "no change" one day ahead is hard.** A house on a schedule is back
  where it was 24 h later. Over 20 months v0.15.4 missed by 1.97°F at 24 h and
  "no change" by 1.49. Always show that comparison.
- **When the equipment runs is a separate problem from what the house does.**
  Score the house by telling it when the equipment really ran. Otherwise a wrong
  house and a wrong thermostat hide each other: v0.15.4's house alone was off by
  1.5 to 2°F while its closed-loop forecast looked better, because the simulated
  thermostat kept pulling a wrong house back to the setpoint.

## The house stores heat

One temperature is not enough. Walls, floors and furniture follow the air hours
later and give their heat back. Told when the equipment ran, miss 24 h ahead:

| Days | Lookup tables | One temperature, refitted | With stored heat | No change |
|---|---|---|---|---|
| Heating | 2.90 | 1.75 | 1.48 | 1.86 |
| Cooling | 3.53 | 1.19 | 0.85 | 1.18 |
| Neither | 2.94 | 1.41 | 1.07 | 1.57 |

- The stored heat can be taken as a slow average of the air temperature, 4 to
  16 h behind it. It needs no Kalman filter: given the lag, the rest is linear.
- Symptoms of leaving it out: the first minutes of a run warm the air faster
  than the model says and later ones slower, the air drops quickly after a run
  and then levels off, and evenings after a warm day stay warm.
- Lookup tables by outdoor temperature fail for a second reason: each cell also
  holds the average sun, hour and indoor temperature of whenever it was filled.

## Still air at the start of a run

When heat, cooling or the fan starts, the air in the ducts and around the
thermostat moves first. The reading can go the wrong way before it goes the
right way. Change since just before the start, thermostat's own reading:

| Minutes | 5 | 10 | 15 | 20 | 30 | 40 |
|---|---|---|---|---|---|---|
| Heating (580 starts) | -0.49 | -0.65 | -0.64 | -0.53 | -0.25 | +0.10 |
| Cooling (908 starts) | -0.07 | -0.53 | -1.02 | -1.46 | -1.91 | -1.96 |
| Fan alone (143 starts) | -0.26 | -0.54 | -0.72 | -0.69 | -0.50 | -0.33 |

- Heating dips in 94% of starts. Cooling is still above where it began after
  5 minutes in 40% of them.
- The thermostat's own sensor swings far more than the rooms: 1.3°F down for
  heat, 2.1°F for the fan, 3.5°F for cooling against 0.8°F in a bedroom. The
  rooms are flat for about 5 minutes after heat starts, then rise steadily.
- **So it is the reading, not the house.** A model taught on a thermostat's
  reading alone averages the dip into the heat: the tables learned a net
  0.9°F/h of heating from it, and about 2 from the room sensors.
- It also decides when the thermostat stops, so it belongs in the simulated
  thermostat for heat, cooling and the fan alike.

## When the thermostat starts

- Heat starts 1.0 to 1.2°F below the setpoint on the thermostat's own reading
  (half of 277 starts), but 0.75 to 1.35 on the house average plus its usual
  offset. Cooling starts 0.7 to 0.9 above. It had been taken to start at 0.5.
- **The gap between thermostat and house fades.** Kept whole it is worse than
  the usual gap for that hour (0.64 against 0.52°F after an hour), and so is
  dropping it. After an hour 60 to 85% is left (depending on how it is read),
  after two 50 to 65%, after three 40%.
- **The likely start is not where the line crosses.** Any wobble sets the
  thermostat off, so the expected line crosses late: 57 minutes on average for
  heat. Taking the house half a usual miss nearer the start took the miss on
  the next start from 55 to 45 minutes, more than anything else did. On the
  month of room sensors it makes no difference (50 and 51).
- **How sure a start is depends on the slope.** With nothing running the
  forecast is off by 0.6°F eight times in ten after an hour, 0.85 after two,
  1.0 after three, much the same in heating, cooling and on the room sensors. A
  house levelling off by the start point turns that into hours, one cooling fast
  into minutes.
- **A temperature spread alone makes a poor range.** About 40% of the starts it
  missed followed a setpoint changed by hand, which no spread in temperature
  stands for. A smaller spread with minutes on either side holds 80% with a
  narrower range.
- **Cooling stops at two places.** Most runs end at the setpoint. The long ones,
  drying the house, go on 1.5°F past it. The usual stop is neither, and a
  forecast does best with the mean of the two. Indoor humidity would tell them
  apart: not tried.

## One model for forecast, plan and savings

Since the review the forecast and the plan run on the twin's fit
(`TwinFit.live_model`), with stored heat and moving air in it. The lookup tables
only carry a new home's first two weeks, and modes the house has hardly used.
Against v0.15.4 on the same history:

| Miss | v0.15.4 | One model | And start timing |
|---|---|---|---|
| Forecast 1 / 3 / 6 / 12 / 24 h ahead, °F | 0.68 / 1.11 / 1.38 / 1.63 / 1.81 | 0.63 / 0.97 / 1.25 / 1.45 / 1.51 | 0.62 / 0.99 / 1.24 / 1.44 / 1.53 |
| House alone, heating / cooling / other days, °F | 1.41 / 2.02 / 1.50 | 1.09 / 0.94 / 0.84 | the same |
| First 40 min of heat / cooling / fan, °F | 0.52 / 0.69 / 0.29 | 0.42 / 0.58 / 0.23 | 0.41 / 0.60 / 0.22 |
| Next start, min | 55 | 51 | 45 |
| Length of a run, min | 27 | 20 | 19 |
| Heat pump energy, in all | 3.8% | 2.8% | 2.5% |

A day ahead is still no better than "no change" (1.49). What is left there is
mostly the thermostat's schedule: better start times did not move it.

The published range for the next start is meant to miss 20% of them. It missed
20% over the 20 months and 12% on the room sensors, at an average width of
4.1 h (12 h where the house may never get there). The backtest refuses more than
25% and 35%.

What building it taught:

- **Count the moving air once.** Left in the readings the house is fitted on, it
  was learned as cooling of the house and then added to the reading again.
- **Strips hide the dip.** Runs they had joined, treated as ordinary ones, made
  strips look a third weaker (3.7 to 2.4°F/h) and run a quarter too long.
- **Strips heating alone are not compressor heat.** Below the thermostat's limit
  the compressor is off, but those hours counted as its heat too. In the test
  house strips came out at 1.4°F/h instead of 3.3, and the twin read 23% high in
  a cold spell, 2 to 5% once they were told apart. GitHub's test house found it.
- **Other sensors, other habits.** What an export's sensors do at a start is not
  what the rooms do. Learned apart, or the rooms inherit it.
- **The hours across midnight count.** Left out, the hours after an evening
  setback counted half and the house came out 0.06°F/h too warm.
- **Stored heat carries over midnight.** Started again from the day before's
  mean it was out by half a degree after a cold snap.
- **Looking must not change anything.** Asking for the model every cycle closed
  the run being followed, so no live run was ever learned from.
- **Old sums cannot learn a new column.** An updated home gains most of the
  improvement at once (1.58°F a day ahead), and the rest when its thermostat
  history is imported again. The panel's House tab says so.

## Measuring

`tools/backtest.py` holds these rules for the forecast; use them by hand too.

- **Score the path the panel shows**, through the real coordinator. The old gate
  scored the twin and the schedule and could not see the forecast: turning off
  early start, or flipping the sign of the thermostat offset, changed nothing.
- **Learn only from the past.** Go through history in order.
- **Average size and lean are two scores.** Heat made 20% too weak moved the
  average miss from 1.51 to 1.52 and the lean from 0.24 to 0.36°F.
- **Sort days by what they really were.** Days with a little heat lean the other
  way from heating days and cancel them in one average.
- **Prove a check can fail.** Break the thing on purpose and see it refused.
- **A change can help the last ten days and hurt the year.** v0.14.2's early
  start helped the December forecast by 5% and made 1 to 3 h forecasts 3 to 4%
  worse over 20 months.
- **Compare like with like.** A rate with the house's losses in it (net) and one
  without (gross) differ by the whole heat loss.
- **Start the replay with what the house had.** Judged on 11 days of room
  sensors and an export read by others, the model leaned 0.37°F warm. With the
  19 days its rooms had been read before those, 0.24, and 27 days of hourly
  means show no lean (+0.0015°F/h, give or take 0.015). The archive's `hourly`
  table holds such days, and both versions learn from them.
- **A fix that moves a lean has not found it.** Trusting recent days more took
  the rooms' lean to 0.3 and put 0.08°F on the heating days of 20 months.
- **Watch a run stop as well as start.** While it runs, warm air and a strong
  machine look the same. After it stops only the air is left: the rooms drop
  0.25°F more in an hour than they go on cooling, as their own learned figure
  says. The export's says a rise. Its lean was smaller for the wrong reason.
- Not solved: the model runs warm from about 21:00 to 01:00 (0.2°F/h) and cool
  from 03:00 to 05:00 and 09:00 to 10:00. Wind does not explain its misses.
- Home Assistant forgets its history after about ten days. `replay_check.py`
  adds each pull to a private archive, so keep running it.
