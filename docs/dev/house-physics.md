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

## How hard the stored heat pulls is not seen in two hours

The fit works on the change over two hours. Over two hours the walls have
hardly moved, so it cannot tell how hard they pull on the air. On the 20 months
it put that pull at 0.02 and 0.08°F/h per degree on the two halves of the days.
Fitted on how well whole days are followed, told when the equipment ran, it is
0.2 on both halves, and nothing else in the model changes much:

| Told when the equipment ran, miss 1 / 3 / 6 / 12 / 24 h ahead, °F | |
|---|---|
| Two-hour fit, pull fitted (v0.16.1) | 0.49 / 0.81 / 1.05 / 1.27 / 1.43 |
| Two-hour fit around a pull of 0.2 | 0.48 / 0.76 / 0.94 / 1.04 / 1.11 |
| Every coefficient fitted on whole days | 0.50 / 0.78 / 0.93 / 1.02 / 1.05 |

Days held out in two-week blocks. Heating days went from 1.42 to 1.15, cooling
days from 1.00 to 0.84.

- **So the pull is chosen by following whole days** (`TwinFit.stored_pull`):
  each day is run with the other half's fit at every pull tried, and the one
  that strays least wins. The rest stays a two-hour fit, kept as sums.
- **Longer spans do not fix a linear fit.** Over 6, 12 or 24 h every
  coefficient shrinks (heat from 1.6 to 0.45°F/h at 24 h): the thermostat holds
  the temperature whatever the weather does, so over a day nothing seems to
  have any effect.
- **Read the rates where they were fitted.** The fit takes its indoor
  temperature from the sensors, blown air and all (1.7°F low while cooling
  runs). The simulator read the rates at the house without it. With a pull near
  nothing that hid; with the right pull, cooling days leaned 0.45°F cold. Read
  at the reading, their lean is 0.07 and their miss fell from 0.94 to 0.75°F.
- **The first three hours: still air pulls less than blown air.** One pull of
  0.15 to 0.2 missed 8 to 10% more at 1 and 3 h than the fitted one, all of it
  in stretches where nothing ran (1 h: 0.32 to 0.35°F; while the equipment ran
  most of the time it was better, 0.64 to 0.61). It was scatter, not a lean,
  in every month and at every hour. Two causes:
  - Moving air trades heat with the walls and what is in the rooms faster. On
    the house's own days 0.1 in still air and 0.2 to 0.3 with the blower on
    beats any single figure at 1, 3 and 6 h, and costs still stretches 1%. The
    fit carries the second figure as `stored_blowing`, chosen with the first.
  - Whole days chose the pull, and their misses are the largest, so they
    decided alone: near-ties a day ahead, far apart in the first hours. Each
    length followed (a day, six hours, two) now counts as its miss beside the
    fit's own. Through the coordinator: 1 h 0.62 to 0.60, 3 h 0.99 to 0.93
    against the released version, next start level.
- **Split a miss by whether anything ran** before blaming the model's form. The
  bench on the thermostat's blended reading showed a third of this cost; the
  integration's own days (`TwinFit` and `told_day`, no coordinator) showed all
  of it in seconds.
- **The lean by time of day is the house's recent habit.** Followed from
  midnight, heating days ran 0.3°F warm in the first six hours and 0.4°F cold
  after 6 PM, with any pull and with the fitted one. A constant does not centre
  it (0.007°F/h). See the next section.
- **It finds what forecasts best, not the truth.** On a made-up house whose
  reading dips while heat runs, with the dip left out, the fit says 0.10, whole
  days say 0.15 and the truth is 0.25. Count the moving air first.
- **Tried and left out, because whole days got no better:** sun on four walls
  instead of one, sun and the outdoors acting on the stored heat, a daily rhythm
  of gains, and heating that bends with the outdoor temperature. Each moved the
  24 h miss by 0.01°F or less.
- **A thermostat export's "indoor temperature" is not one place.** The Ecobee
  weighs its own sensor at a half by day and as little as a tenth at night, when
  the bedroom reads 2.4°F warmer, and the weights changed over the months. Score
  a house model on days with the sensors themselves.

## What the house lately does at each hour

What an hour did beyond what the fit said (`leftover_day`), measured on the
house's own 219 sensor days, each followed by the half of the fit that never
saw it. One hour's leftover is 0.63°F wide and nearly all sensor noise: it
says nothing about the next hour (r = -0.03), a little about the same hour
tomorrow (r = 0.16).

| added to the forecast | 1 h | 3 h | 6 h | 12 h | 24 h |
|---|---|---|---|---|---|
| nothing | 0.463 | 0.705 | 0.915 | 1.081 | 1.185 |
| the usual leftover at that hour, whole history | 0.465 | 0.709 | 0.921 | 1.081 | 1.182 |
| "today is off": the last 6 h, fading over 3 h | 0.487 | 0.761 | 0.966 | 1.119 | 1.167 |
| the same, last 24 h, fading over 12 h | 0.468 | 0.727 | 0.945 | 1.112 | 1.190 |
| same hour over recent days, 10-day half-life, neighbours | 0.447 | 0.688 | 0.871 | 1.037 | 1.153 |

- **A filter on the last hours' misses makes this house's forecasts worse** at
  every length tried. There is too little in an hour's miss that lasts.
- **A pattern fixed over the whole history does nothing.** It moves with the
  season, and the fit's sun terms already hold what never moves.
- **The last weeks at the same hour** (`TwinFit.daily_rhythm`) is what helps,
  and it centres the lean: heating, cooling and other days all within 0.02°F
  on those days. Through the coordinator the gate's leans went from 0.11, 0.04
  and 0.18 to 0.01, 0.05 and 0.05°F, the house alone on heating days from 0.98
  to 0.92°F and next start from 44.9 to 42.5 minutes.
- **It adds to the drift and never changes a coefficient.** An earlier filter
  let one stream of misses move nine coefficients, which then traded errors.
  It is capped at 0.3°F an hour, needs about five recent days at an hour, and
  fades when the house is not followed. The twin's own days do not use it.
- **The pattern is what was running, not the clock** (one house's 11 days,
  264 hours, January 2027). Hours with the blower running alone, nothing else:
  0.38°F colder than the fit said, against 0.04 with the air still. Hours of
  45 minutes or more of heating: 0.33°F warmer. An owner's automation ran the
  blower for hours from about 11:30 PM to even out two bedrooms, so the
  correction sat at its cap from 11 PM to 1 AM and looked like a habit of the
  house. All six room sensors fell about twice as fast with the blower on
  (1.0 to 1.3°F an hour against 0.55), none rose: it is not only mixing. Each
  day's hours corrected from the other days: by the clock 0.461 to 0.44°F, by
  blower and heating minutes 0.424 (nights 0.423, 0.373, 0.317).
- **A blower term was tried and is not worth its relearn.** More loss while
  the blower runs alone, fitted with the house, and the forecast given the
  blower's usual share of each hour: it fits the same in both halves of the
  export (0.024 and 0.033 a degree-hour against 0.042 of loss). The forecast
  did not move (room sensors 0.707 to 0.706°F, next start 46.3 to 46.1
  minutes): the clock pattern already carries an average night. Told when the
  blower ran, the house went from 0.477 to 0.457°F and its lean from 0.10 to
  0.02. The twin's heating hours on the house's 11 days went from 0.97 to 1.01
  of the real ones, day by day 6.3 to 6.2 hours off in 64. On 20 months nothing
  moved (day error 18.3% both, indoor 0.80 to 0.81°F).
- **Heating by outdoor temperature is a straight line.** On 626 days each hour
  of 45 minutes or more of heating was 0.0 to 0.2°F over the fit in every
  band from under 15°F to 50°F. A slope seen in 11 days was their few hours.
- **The twin's total energy is 3.3% over, and it is the strips.** The
  compressor is at 1.002 of the real energy (released: 0.995) and cooling days
  at 0.985 (0.968). Strips are at 1.13 in both, 1.48 in December 2025. The
  released total of 2.5% had the compressor's shortfall hiding part of that.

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

## When the thermostat brings in the strips

Measured on 20 months of 5-minute rows (737 compressor heating runs, 220 strip
runs), December 2026. The twin was running 13% more strip time than the house.

- **It decides once, as a count ends.** The count starts when the compressor
  starts, or when strips stop with the compressor still running. 147 of 219
  starts came in the one 5-minute row 30 to 35 minutes into that count.
- **A raised setpoint asks again, at once.** With the compressor 45 minutes or
  more into a run when the setpoint rose (the morning step after an early
  start), 18 of 19 strip starts came in that same 5-minute row and none 30
  minutes after it. With the compressor 5 to 25 minutes in, strips came 30
  minutes after the compressor started, not after the step (7 of 7). The
  simulator had restarted the count at the step, so on two live mornings at
  24°F the forecast had strips half an hour late and half as long (January
  2027). Over the 20 months the twin's strip time day by day came 3% closer
  (24 days closer, 14 further) and the total did not move.
- **At that moment it is nearly a rule.** Under 30°F and 1.5°F or more short,
  strips started about nine times in ten (119 of 129, seven of the misses in
  one fortnight). At 30 to 33°F about half the time, above 33
  never. At 1.0 to 1.5°F short about a third of the time.
- **Past that moment it does not ask again**, in ordinary cold. At 20 to 33°F a
  house 1.5°F or more short with the compressor alone got strips in under 2% of
  the 5-minute rows that followed: hours on the compressor, and no strips. The
  twin brought them in the moment the gap was reached.
- **In deep cold it does ask again.** Under 20°F a late start came in 12 to 28%
  of rows, at only 0.5 to 1.0°F short. Learned as the usual outdoor temperature
  of the late starts.
- **Strips stop at the setpoint**, 0.1°F short at the median, and in 189 of 220
  runs the compressor stops with them.
- **What is left is not the rule.** With it the twin runs 7% too much strip time
  (was 13%). The rest is the simulated house arriving at the 30-minute mark
  1.5°F short when the thermostat's own reading was not: mornings after a deep
  setback, when the rooms were 2 to 3°F under the thermostat. Moving the line
  to match would be tuning the rule to hide that.
- **At the mark the answer is close to a coin toss near 1°F short.** Plain
  runs, no raised setpoint, under 28°F: 1.5°F or more short brought strips 98
  times in 99, 1.0 to 1.5°F short 11 in 19, under 1.0°F once in 33. A run
  starts about 1.0°F short, so this is whether the compressor gained anything
  in half an hour. On a live morning at 24°F strips came 33 minutes into each
  new run at 0.9 and 1.3°F short on the thermostat's own reading; the
  simulated house sat 1.1°F short and got none, 50 minutes forecast against 75
  real. With the line at 1.0°F that morning comes out at 75, and the 219 twin
  days go from 1.08 to 1.30 of the real strip time (1.25°F: 1.22). The line
  stays where the history puts it; each home's own starts record the gap and
  move it once there are ten. That morning's outdoor forecast, 3.5°F warm,
  cost another 15 minutes.
- **How to look:** count from each restart and each raised setpoint, then tabulate starts
  against rows at risk. A start rate per 5-minute row reads small: 2% a row is
  one start in four hours, 70% a row is every time.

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
