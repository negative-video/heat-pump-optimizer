# Changelog

## 0.18.2

### Fixed

- **"The plan" and "Your settings" now agree where nothing differs.** The plan view was drawn from the planner's own ranking run, which started at the top of the hour with the compressor at rest. Hours with the same setpoint showed different run times. Both views now start from the house as it is at the same moment.
- **The first backup heat of the season no longer raises "the model is not learning".** A handful of backup heat samples took the overall confidence from 78% to 9%. Backup heat no longer sets it, and the warning asks whether heating or cooling has been learned at all after a week.
- **Backup heat is forecast at the morning setpoint step**, not half an hour after it, when the heat pump has already been running for the step. Measured on 20 months of one thermostat (18 of 19 starts) and two live mornings. Finished days are run again with the corrected rule after the update.
- **The warm-up card counts backup heat and energy for its own night**, not for every night in the forecast.
- **With the thermostat on its own program, warm-ups are no longer judged against the plan.** The log had "all on time" against warm-by times the thermostat never had. It now shows what happened, with no verdict, deadline or planned rows.
- **A warm-up is timed from when the thermostat began heating for it.** A thermostat that starts early had been heating for hours by the setpoint step, so the log showed a 25-minute warm-up for a morning that took nearly three hours. Applies to warm-ups logged after the update.

## 0.18.1

### Changed

- **The next-start range narrows as the start gets closer.** What is added around the forecast now grows with the time to the start, and is learned for each quarter of the day apart. With the start expected within the hour the range is about half as wide as before. Far ahead it is wider than before, because the old one missed more starts there than it claimed.
- **The top line gives the likely range**, which holds half the starts: "Heat next about 3:10 AM, likely 2:25 AM to 3:35 AM". The range that holds 8 in 10 is on the timeline above the running bars and in the Next-start accuracy drawer.
- **Next change** has two new attributes, `next_start_usual_from` and `next_start_usual_to`.
- A range is now kept every half hour of a rest and scored against the start that came, so the record covers starts seen from far off and from close by. Ranges scored before this update are still counted but teach nothing about lead time.

### Fixed

- **By outdoor temperature**: with a cold day ahead, the "next 24 h" label was printed over "backup heat on top". They now take separate lines.
- New screenshots of the one-page panel in the README and the checkpoint page.

## 0.18.0

The setup, the options, the entities and the panel were gone through with one rule: the first view answers a question about the house, and how the software knows is one click down. No option changed its key, so nothing needs entering again.

### Changed

- **Setup is three screens.** Thermostat and weather, then data sources, then the house and its equipment. Setup now asks for your whole-home energy meter and your electricity price, which the energy and cost figures rest on. It no longer asks for comfort limits or presence: control is off after setup, and those are under Configure when you want them.
- **Configure has four areas**: Data sources, House and equipment, The plan, Extras. The "Advanced settings" menu is gone. Every page is still there under one of the four.
- **Backup heat has one name.** Entities, options and the panel said strip heat, aux heat and backup heat for the same thing. "Strip heat energy" is now "Backup heat energy" and "Aux heat running" is "Backup heat running". Entity IDs are kept.
- **The panel is one page.** No tabs. The top line gives indoor, outdoor, today's cost and the next start. Below it: Timeline, By outdoor temperature, Savings, Accuracy.
- **Timeline has three ranges.** Two days by hour with the forecast, five weeks by day with a mark for what is typical for each day's weather, or every month on record.
- **Every day on one chart.** Cost of a day against outdoor temperature, one dot a day, with the typical line and where the next 24 hours land. Also as hours run, heating and heat loss rates, and power draw.
- **Savings shows the model's error.** Each change the twin tried is a bar. A change inside the gray error band reads "too small to tell yet".
- **Tables and model checks are in drawers**, drawn when opened.
- **Shorter wording.** Figures and labels in place of sentences.
- **New colors.** Heating amber, cooling blue, backup heat red and hatched.

### Removed

Nine entities that repeated a figure another entity already had. Each is now an attribute. Automations and dashboards that used one need the new place:

| Removed | Now |
|---------|-----|
| HVAC energy today | HVAC energy, `today_kwh` |
| Strip heat energy today | Backup heat energy, `today_kwh` |
| Optimizer savings total | Optimizer savings (30 days), `total_kwh`, `total_cost`, `total_days`, `since` |
| Savings vs reference (30 days) | Optimizer savings (30 days), `reference_kwh`, `reference_cost`, `reference_pct` |
| Forecast error now | Forecast error, `error_now` |
| Profiler status | Learning progress, `profiler_status`, `by_mode`, `overrides_30d` |
| Meter check baseline | Meter check (30 days), `baseline_source`, `baseline_days` and the per degree-day figures |
| Aux heat threshold | Backup heat expected, `below_f`, `below_source`, `below_learned_f` |
| Active appliances | Appliance heat, `active`, `appliances` |

With a price set, "One degree, energy today" is removed and "Cost of one degree today" carries the kWh as an attribute. Without a price, only the energy one exists.

Six entities that describe the model are switched off on new installs: Predicted indoor temperature, Cooling rate, Heating rate, Plan, A/B trial, Twin bias. An existing install keeps them as they are.

Restoring an exported model is no longer a setup choice. The `import_model` action does it.

## 0.16.1

### Fixed

- **Importing your history again when it came in more than one file.** In 0.16.0 the first file replaced everything learned from earlier imports, and days in the other files were skipped. On the development house that would have dropped half the history and nearly all of the cooling. Import every file you used before, in any order: nothing is replaced until they cover at least half of what was learned, in heating, cooling and backup heat alike, and days in later files are added. If you already imported several files on 0.16.0, restore a backup from before that import, then update and import them all.

## 0.16.0

**After updating, import your thermostat history again** (the same Beestat file). What earlier versions learned does not say how much heat your house holds, or where your thermostat starts cooling. The forecast improves without it, and more with it. The House tab says so until it is done.

### Added

- **When heating or cooling starts next.** A tile on the Today tab, and attributes on **Next change**, give the likely time and a range meant to be right 8 times in 10. The range is checked against each real start and adjusts to your home. How past ones did is under Details.
- **Heat stored in the house.** Walls, floors and furniture take up heat and give it back hours later. The forecast, the plan and the savings all know this now.
- **Moving air at the start of a run.** When heat, cooling or the fan comes on, the air around the sensors can move the reading the wrong way first. This is learned from your own starts and no longer mistaken for the house changing.

### Changed

- **One model of the house.** The forecast and the plan ran on lookup tables while the savings used the twin's own model. All of them use the twin's now. The tables carry a new home's first two weeks.
- On 20 months of the development house's history the forecast missed by 0.62°F an hour ahead (0.68 in 0.15.4), 1.24°F at 6 hours (1.38) and 1.53°F at 24 hours (1.81). The next start was 45 minutes off instead of 55.
- **The simulated thermostat** starts and stops cooling where yours does, and goes by the thermostat's own reading where that differs from the rooms.

### Fixed

- **Backup heat on very cold days.** Hours too cold for the compressor counted as compressor heat, so backup heat was learned at under half its strength and expected to run too long.

## 0.15.4

### Fixed

- **A plan with nothing for the current hour.** Some weather services (Met.no) list hours from the next one on. The plan then started an hour late: **Predicted indoor temp** was blank or stopped moving, and with control on the thermostat was left alone until the hour turned. The current hour is filled in now, from the outdoor sensor where there is one.
- **The outdoor sensor's reading** replaced the next hour's forecast from half past each hour. It only ever replaces the current hour's now.
- **Planning again every five minutes** from half past the hour, when the next hour was forecast to be more than 5°F warmer or colder than it is now.

## 0.15.3

### Fixed

- **Next change with control off.** It named the plan's next step, which the thermostat was never going to take. It now shows the thermostat's own next change.
- **Energy, price and carbon settings.** Without a power sensor chosen, the page filled in the integration's own power sensor and then refused to save it. Its own sensors are never suggested now, on any page.
- **Humidity and thermostat profile settings.** Both pages refused to save unless a sensor or profile entity was chosen. They can be left blank now, and a chosen profile entity can be cleared.
- **Target setpoint with control off.** It showed the plan's setpoint. It now shows the one the thermostat holds, and the phase on **Status** no longer names the plan's steps.
- **A day with its own schedule.** A thermostat that sets back earlier on Fridays was expected to do so at the usual weekday time. When the last two of a weekday took a step up to an hour earlier or later than usual, the forecast and **Next change** expect it at that time.
- **Aux heat threshold.** It shows the thermostat's own setting where you entered one, as the dashboard does, not the learned figure.
- **Thermostat history imported right after setup.** The days in Home Assistant's own history were skipped, and what the import had taught about the house could be lost. Both are kept now, in either order.
- **Leftover entities.** Turning off room-aware sensing or the calendar removes the entities they made.
- **Electricity rates** can be entered to four decimals.

### Changed

- Steps that fail and are skipped are logged as a warning, once until they work again, instead of only at debug level.

## 0.15.2

### Fixed

- **Backup heat and cooler outside alerts.** With a whole-home meter, neither alert updated and both stayed off. They work now, and a fault in one no longer stops the other.
- **Rate plan comparison.** It failed on the same homes. It works now.
- Faults in these features are logged as warnings instead of being hidden.
- A change that would use slightly more energy, but less than the twin can tell, reads "too small to tell yet" in the drawer.

## 0.15.1

### Fixed

- **Action descriptions.** The price fields of `compare_rate_plan` asked for steps finer than Home Assistant allows, which made it drop the descriptions and input forms of every action. The actions themselves still worked.

## 0.15.0

### Added

- **What would save most, on the Home tab.** The changes that would save most over a month of the recent weather, largest first: a degree less comfort, another setback depth, a morning warm-up an hour later, the thermostat's early start turned off, and a lower strip heat lockout. Each is the twin running your last three weeks again with one thing changed, and each says what it costs in comfort and backup heat. A change smaller than the twin can tell over the days it ran stays in the drawer, and so does a lower strip heat lockout until backup heat has been checked. Heating season only for now.
- **Time-of-use rates and planning around expensive hours.** A new **Time-of-use rates** page in the options takes a peak and an off-peak window. Hourly prices are also read from a rate entity's own forecast (Nord Pool, Octopus Agile and similar). When prices differ through the day, the planner tries pre-heating or pre-cooling ahead of the expensive blocks and uses a shift only if the day comes out at least 3% cheaper without leaving comfort. The Today chart shades the costly hours and the planner drawer shows each candidate's cost. With one price all day nothing changes, and a switch turns it off.
- **Rate plan comparison, on the Savings tab.** Enter another plan and the hours your house really used are priced under both: a month on each, the difference, and the share of your energy that fell in its peak hours. From the whole-home meter when there is one, otherwise the heat pump's own hours. Also the `compare_rate_plan` and `clear_rate_plan` actions.
- **Backup heat expected.** A binary sensor that is on while the next 24 hours of the forecast have strip heat in them, with when it starts, how long, and the cost. A line on the Home tab, the `heatpump_optimizer_strip_heat_expected` event, and a blueprint that sends one notification the evening before.
- **Cooler outside.** A binary sensor that is on in cooling season while the outdoor air is cooler than the house, dry enough, and forecast to stay that way. A line on the Home tab, an event, a blueprint, and on the Energy tab the share of recent cooling that ran while it was cooler outside.
- **Your house so far, on the Home tab.** Until the twin has figures of its own, the Home tab shows what the replayed thermostat history already says: heating hours a day, the hardest day, where heating starts, and the days backup heat ran.
- **Checkpoints from the panel.** The House tab has a form for recording a change to the house. It asks once more before it starts the model again.

### Changed

- **The electricity rate now has a time.** With time-of-use windows set and no rate entity, energy is priced at the window the hour falls in, not the flat rate.
- **A saving has to be larger to count as one.** The Savings tab and the setback card used to accept anything above the twin's average miss, which can sit near zero by luck. They now also need it to be above the twin's daily error averaged over the days used. On the development house, savings of 1 to 3% changed sign between the two halves of a month.

## 0.14.4

### Fixed

- **The twin's mornings ran about an hour late when its history came from other sensors.** An imported export reads the house with the thermostat's own sensors, and rooms can cool faster than those do. The twin learned mostly from the export, so its nights cooled too slowly and its morning heat came on late. Your own recent days now count for more than older ones when that predicts days it has not seen better, and by how much is measured, not assumed. On the development house over 22 days, morning heat went from 56 to 29 minutes late and the twin's indoor miss from 1.4 to 0.8°F. Stored days are run again once.
- **Two days of backup heat could grade the twin poor and hide every savings figure.** Backup heat changes a lot from day to day. On a real winter where the twin had it right to 4% overall, two days of it landed within the limit for fair only 58% of the time. It now counts toward the grade after 10 days with backup heat, real or simulated. Until then the grade can be fair at best, and the Savings tab says under How we know that backup heat is not checked yet.

## 0.14.3

### Added

- **Weather services are checked against your outdoor sensor.** Each configured service's outdoor forecast is saved once an hour and scored when its time comes, at 3, 6, 12 and 24 hours ahead. The first service in your list is used until another has been clearly closer on the same hours over at least 5 days. Then that one takes over by itself, and the rest stay as fallbacks. Needs an outdoor temperature sensor. The scores are on the Today tab, under Details. This matters because the plan can be no better than the weather it is given: on the development house one night was forecast 10°F too warm.

## 0.14.2

### Fixed

- **The forecast follows how early your thermostat starts now, not how it used to.** The early start was held to a fixed number of minutes learned from old history, so after a thermostat reset the forecast sat cold for an hour or more while the house was already warming. It now learns the pace the thermostat allows itself from its last five early starts. Long starts count, a short fan break no longer ends one, and a cold night spent holding the old setpoint is left out. On the development house the forecast's morning starts in December went from 58 minutes off, nearly always late, to 37. Stored days that still have their inputs are run again once.
- **A forecast made while the heat is running carries the run on.** It used to stop the heat at once when the house was near the setpoint, because it forgot that the thermostat reads low during a run. It also forgot an early start already under way, and how long the compressor had run toward the strips' wait.

## 0.14.1

### Fixed

- **The setback depth summary no longer says a deeper setback "gives it back" when the curve is flat.** Where the deeper runs save the same, the house never cooled that far, and the card says so. It also gives the saving as a share of heating or cooling.
- **Small amounts on the setback depth chart keep their cents** on the axis.

## 0.14.0

### Added

- **Setback depth, on the Savings tab.** What setting back by 2°, 4°, 6° and 8° saves in a month against never setting back, for your comfort temperature and the hours your schedule sets back (10 pm to 6 am when it holds one temperature). Each depth is the twin running your last three weeks of days with your thermostat's early start and backup heat, so the chart shows where a deeper setback starts paying its savings back in the morning warm-up. It also says how much backup heat each depth adds and how long the house stays short of the comfort temperature. It is rebuilt after each day and after a restart, and changes nothing stored. A result smaller than the twin's own error against your meter moves to the drawer.
- **One degree over a month.** A tile with what a degree more comfort costs over a month of the recent weather, and its share of your heating or cooling. The sensors carry it as `month_kwh`, `month_cost` and `month_share`.

### Changed

- **The one-degree tiles say each thing once.** "1° warmer, today" is the cost of holding a degree more for the whole of today. What a degree the other way saves rides on the same tile, since it is nearly always the same figure.

## 0.13.1

### Changed

- **The "Cost of a degree" chart is easier to read.** It is drawn in money when a rate is set, like the tiles above it. The mild days where a degree costs little are shaded and labelled, each dot says how many days it rests on, and one line says how closely the twin and the meter's trend agree.

### Fixed

- **The backup heat threshold on the dashboard is the thermostat's setting, where one is entered.** It showed the older learned figure, which the simulations no longer use.
- **Importing thermostat history rebuilds the forecast.** What the import taught about the thermostat used to wait for the next scheduled plan, up to four hours.

## 0.13.0

The twin's thermostat now behaves like the one on the wall. On the development house the twin's strip heat over a winter of history went from 0.82 times the real hours to 1.01, and its compressor hours from 1.26 times to 1.09.

### Added

- **The twin learns how your thermostat runs its heating.** From your own heating runs it learns how far below the setpoint the thermostat starts the compressor and where it stops, how much lower it reads than the house while the compressor runs alone, how early it starts for a scheduled step, and whether strips go off ahead of the compressor. Each is learned on its own evidence and has a default until then. On the development house the thermostat starts 1.0°F low, reads 0.6°F low during a run, and starts at most about 95 minutes early, so a cold morning arrives short of the setpoint and strips come in, as they really do.
- **Thermostat thresholds in the HVAC system options:** no strip heat above, no compressor below, and how far the thermostat's outdoor reading sits below your sensor at night. Optional, in the unit Home Assistant uses. Blank means learned. After a thermostat reset, a setting takes effect at once.
- **Strips alone below the compressor minimum**, when that threshold is set.
- **Outdoor humidity is recorded with each day**, and the twin learns how much more slowly the compressor heats in cold, humid hours when the outdoor coil frosts. On the development house the effect is small.

### Changed

- **Strips come in only when the house is well short of the setpoint** (1.5°F unless your strip starts show otherwise) after the compressor's runtime, and stay until the call for heat ends unless your thermostat is seen to stage them down.
- **Days the integration recorded are run again** when a threshold or the learned thermostat behaviour changes.

### To do after updating

- Import your Beestat exports once more. Earlier imports kept neither the thermostat's runs nor outdoor humidity. Without them the thermostat's behaviour is learned from new days only, which takes a week or two of heating.

## 0.12.2

### Fixed

- **The twin and the forecast now start heating early, as the thermostat does.** An Ecobee with Smart Recovery begins warming hours before a scheduled step while still showing the old setpoint. The twin waited for the step, then had a large gap to close in the cold and called for strip heat the house never used: 4 times the real strip hours on the development house, which dropped the twin's grade to poor and hid the savings figures. The simulated thermostat now starts once the time it needs is all the time left, on the compressor alone, and only when the house's own days show the thermostat doing it. Stored days are run again on the first start.

## 0.12.1

Found by making and removing a checkpoint on the development house.

### Fixed

- **A checkpoint no longer calls an unchanged house better or worse after a week.** The house's own figures (time constant, drift, heating rate) wait until the new model has 14 days and has caught up with the old one's coverage; energy per degree-day waits for 7 metered days.
- **A mild day with no runtime counts toward the season the old house would have needed.** It used to count as a cooling day, which put a cooling figure on a December checkpoint.
- **Removing a checkpoint puts back the forecast scores and the twin's runs** for the days since, as they were. Scores were lost and the days were simulated again, which moved the twin's grade.

### Changed

- **The power draw chart covers the readings, not zero up, and each point carries its figure.** A draw that moves by tenths of a kilowatt was a flat line.

## 0.12.0

### Added

- **Checkpoints: tell the integration the house changed.** After new windows, insulation, air sealing or a new heat pump, the `heatpump_optimizer.add_checkpoint` action marks the date. Learning restarts from that day, and the house before the work is kept as a model. Each day since is then run through that old model with the real weather and settings, so the Home and House tabs can say "Since new windows: heating 25% less" with the cost and CO₂ beside it, and the House tab lists what changed: how long the house holds its heat, drift on a cold night, heating and cooling rate, and after an equipment change the draw. No figure is shown until 14 days are in and the change is larger than the model's own error; a meter-only cross-check rides with it. Make the checkpoint within a week of the work; later than that, only the meter cross-check is shown. `remove_checkpoint` undoes the latest one. See the README.
- **The plan, beside your settings.** While the integration is not in control, the Today chart has a **Your settings | The plan** switch that shows the setpoints the scheduler would choose and what they would do, with what it weighed in a drawer.

### Changed

- **The dashboard says less and shows more of the house.** Each tab leads with facts about the house. Facts about the model (bias, forecast error, sample counts, audit tables) are one click down in that tab's **How we know** drawer. A modeled figure carries one line saying how well it is checked. Cards with nothing to report are left out, a figure appears in one place, and finished setup steps collapse to a line.
- **Savings on Home are two figures:** against holding one temperature, and saved by control.

### Fixed

- **No more 30-hour days on the heating hours chart.** Backup heat runs alongside the compressor, so its hours were counted twice.
- **The Today chart draws how much of each coming hour the system is expected to run**, not only whether it is on at the top of the hour.

## 0.11.2

### Fixed

- **The Power draw card shows the draw on a phone.** Its draw column was hidden on narrow screens, leaving only the outdoor bands and hours.

### Changed

- **Hours that do not match what the power fit knows are set aside.** A dryer running while the strips are on used to pull the strip size up (by 0.3 kW when it happened in one strip hour in ten, on the development house's year). After each fit, every hour is now compared with what the fit and the household's routine expect; hours that are far off are left out and the fit is made again, until the two agree. The same protects the heating and cooling draw from a dryer, oven or car charger. The Meter review card notes the extra energy in a strip hour.
- **The meter only adds strip time where strips are known to run.** A large load in an hour warmer than nearly all strip heat on record is listed as possible, not counted as strips.

## 0.11.1

### Fixed

- **Always-on appliances no longer stop the power draw from being learned.** Two configured appliances that are on at the same times (a fish tank and a refrigerator, say) gave the fit two terms it could not tell apart, and it gave up on the heat pump as well. An appliance now needs to switch within days to get a term, appliances that switch together share one, and a term that still cannot be solved is dropped.

## 0.11.0

### Added

- **The power draw is learned from history, not only from now on.** The days replayed from the recorder at install and every day of a thermostat history import now feed the fit, and the meter's own statistic is read back to cover them. A house with a year of Beestat data and a utility meter gets its full heating and cooling curve after one import instead of a week per outdoor band.
- **Strip heat is checked against the meter the morning after.** Once a day's readings arrive, a strip run the duct probe or a sensor flagged is dropped if the meter never saw the energy, and a run they missed is added when the meter shows most of a strip kit's worth. The thermostat's own count is left alone. The Energy tab has a **Meter review** card with each day's split into heat pump, strip heat and everything else.

### Changed

- **Draw between outdoor bands is a line, not a step.**
- **Strip hours nobody saw are estimated against hours that could not have had strips**, not the day's median, which hid them on the coldest days. On the development house, with the thermostat's count hidden, this finds 131 of 141 strip hours (was 50).
- **The hourly record keeps 800 days** (was 400), so two winters fill the coldest bands.
- A meter statistic that answers with nothing no longer clears the readings already held.

## 0.10.6

### Changed

- **The forecast spread on Today follows the time of day.** It was one 30-day error figure per lead time, drawn evenly around the forecast, so it was as wide on a quiet night with the heat off as during a morning warm-up, and it pinched between 6 and 12 hours on noise. It is now set by lead time and hour of day, never narrows further ahead, and shifts with the forecast's known lean. The House tab's forecast table says how many past readings it held.

## 0.10.5

### Fixed

- **The twin grades stored days as soon as it can.** Days closed before the twin's house fit had enough data were only simulated at the next restart, so the twin could sit at 0 graded days after the fit was ready. They are now simulated after the day close that readies the fit, and right after a history import. A day that started cold only because the day before was still waiting is run again so it continues from that day.

## 0.10.4

### Fixed

- **Defrost no longer reads as strip heat.** The duct probe learned its compressor-only level from a single heating run that included a defrost, set it too low, and reported strips when the supply air recovered. Defrost dips are now left out, the level needs three heating runs or comes from recorder history, and readings far below the rest no longer pull it down. On the development house this logged 8.2 kWh of strip heat that never ran.
- **Next change shows the next real change, in your time zone.** It showed plan times in UTC and named the next hour even when the target did not change.

### Added

- `duct_compressor_level_f` attribute on **Strip heat energy**: the compressor-only supply temperature the duct probe has learned.

## 0.10.3

### Fixed

- **The model's history replay tells strip heat from the compressor.** With a duct probe and no backup heat sensor, the replay behind Replay history and Reset model now works out when strips ran, so strip-assisted warming is filed under backup heat and not learned as the compressor's rate. It only understood a thermostat's own equipment report before.

### Changed

- The diagnostic that reports power net of solar is now named **Net HVAC power**, so it is not confused with the new **HVAC power** sensor. Its entity ID is unchanged.
- The README and docs cover the whole-home meter, strip heat detection, backup heat at warm-up and the new sensors.

## 0.10.2

### Fixed

- Past days are re-priced when the integration starts, so removing the HVAC power sensor or changing the strip heat size takes effect on history at once. It used to wait for the next power fit.

## 0.10.1

### Added

- **Power draw card on the Energy tab.** The heat pump's learned draw by outdoor temperature, the backup heat size, the terms for your appliances, and how far behind the meter is. Before the first result it says how many hours are recorded.
- **Warm-ups can climb in steps.** If your thermostat is seen to bring in backup heat at once when the room is far below the setpoint, the planner also tries raising the setpoint a little each hour, staying under that gap, and uses it when it saves at least 0.5 kWh.

### Changed

- **History replay reads the duct probe.** On a new install with a duct probe and no backup heat sensor, the replayed days now show when strip heat ran.

### Fixed

- An appliance's running state can be a `select` or `input_select`, such as a mini-split's mode. The form refused them.

## 0.10.0

### Added

- **The heat pump's draw is learned from a whole-home meter.** Set **Whole-home energy statistic** under Energy, price & carbon to the statistic your Energy dashboard uses for grid consumption. The integration then works out what the compressor draws at each outdoor temperature and how big the strip heat is, from the hours each ran. It needs about a week and 30 hours of running before the first result.
  - The meter is checked hourly and its last seven days are re-read each time, so it works with meters that publish late or revise hours. A day is used once its readings stop changing.
  - Appliances you have configured each get their own term, so they are not counted as the heat pump.
  - Energy, cost and CO₂ use the learned figures once they exist, and stored days are re-priced. A power sensor on the unit itself still takes priority.
- **Three sensors for the Energy dashboard:** HVAC power, Heat pump energy and Strip heat energy.
- **Strip heat is weighed when the night is planned.** With Warm by a set time, if the morning warm-up is expected to need strip heat, the planner checks whether holding the house warmer overnight uses less energy in total, and does that when it saves at least 0.5 kWh. It never goes above the sleep heating maximum. **Avoid backup heat at warm-up** in Sleep schedule turns this off.
- The planned morning on the Energy tab shows the backup heat it expects. The Backup heat card on Savings shows cost by cause.
- **Strip heat no signal saw is estimated from the meter.** For homes with no way to detect strip heat, or hours when the probe was down. The estimate is an attribute of Strip heat energy and is not added to any total. A large appliance running in a cold hour can be mistaken for strips.

### Changed

- **Strip heat detection from a duct probe is rebuilt.** It learns the supply temperature with the compressor alone and reports strips while the duct sits well above that. The old fixed thresholds (110°F, or 100°F and rising) missed strips that held a steady temperature below them.
- A thermostat that reports its running equipment is used first, then the sensor you chose, then the duct probe. The Aux heat running sensor says which one answered.
- The planner now uses the rule the twin learns for when your thermostat brings in strips, including a large gap to the setpoint.
- **The power estimate during strip heat is compressor plus strips.** It was the strip size alone. Strip heat size means the strips only.

### Fixed

- Clearing an entity under Energy, price & carbon or HVAC system now removes it. The old value was kept, and a discovered sensor was suggested again.

## 0.9.0

### Changed

- Rewrote the text throughout: setup and Configure screens, service descriptions, repair notices, the dashboard, the README and the docs. It is shorter and plainer, and how the integration behaves has not changed.
- Setup and Configure screens use sentence-case titles and shorter labels. Some options and menu entries are renamed: Control behavior (was Optimizer behavior), Calendars & pre-conditioning, Wet room sensors, Appliances. Stored settings are unaffected.
- Morning warm-up choices are now Warm by a set time, Hold and wait, and Step up when sleep ends.
- Services are renamed in the UI: Replan now, Pause, Resume, Reset model, Replay history, Export model, Import model. Service IDs are the same, so automations keep working.
- On the dashboard, Status reads Learning and Overridden (were Getting ready and Standing back), matching the Status sensor.
- The README screenshots are redrawn with the new text.

### Removed

- The unused "Minimum time between setpoint changes" label. The option was not shown in Configure.

### Fixed

- Docs: the tactical controller's disturbed state starts at a 3°F forecast error, not 2°F. The Meter check baseline sensor has three states, and `reset_model` keeps the thermostat offsets.

## 0.8.1

### Fixed

- **Manifest metadata for hassfest and HACS validation.** The manifest keys are in the required order and the integration declares its categories (heat pumps and air conditioning; thermostats and heating). Nothing about how the integration runs has changed.

## 0.8.0

### Changed

- **A rebuilt dashboard with one design.** The tabs are now **Home · Today · House · Energy · Savings**.
  - **Home** is new and opens first: what the integration is doing, in a sentence, with a button to turn control on or off; today's running time, energy, cost and CO₂; the twin's three figures (what the optimizer saved, against holding the reference, and a degree both ways) in kWh, money and CO₂; and learning progress laid out like the README's "What to expect", with time estimates from the real thresholds. Figures that need a rate or a carbon intensity say where to add one instead of showing empty tiles.
  - **Today** (was Now), **House** (was Model) and **Savings** (was Twin) share one set of tiles and charts: units on every axis, a crosshair with a readout on every time chart that works with a mouse, touch and the arrow keys, and expert tables folded into Details. **Energy** gains a **Meter check** card.
  - The old Overview is gone, with its debug line and the "Enabled"/"Active" labels it showed in monitor-only mode.
  - Temperatures follow your unit everywhere: a °C install no longer draws the past in °C and the forecast in °F on one chart. Numbers, dates, times and money follow your locale and currency.
  - It looks and behaves like Home Assistant: the sidebar menu button on a phone, theme colours for status, keyboard-navigable tabs, a phone layout with stacked tables, and reduced motion when asked for.
  - The panel reads everything from the integration's own websocket, not from entity attributes, so renaming or disabling entities cannot break it.

- **Shorter settings.** Configure now opens on Temperature boundaries, Sleep schedule, Presence & away, Energy, price & carbon, HVAC system and Advanced settings. Operating mode is gone (the **Control** switch replaces it); Solar panels is one field under Energy; Thermostat profile control moved under Advanced.
- **Thermostat and weather source are changed with Reconfigure** (the integration's page, three-dot menu), Home Assistant's own flow for it, and what has been learned is kept.
- **One entry per thermostat.** Adding the same thermostat twice is refused; existing entries take their thermostat as their unique ID on upgrade.

- **Fewer, clearer entities.** An everyday set sits on the device page: **Control** (switch), **Status**, **Target setpoint**, **Next change**, **Indoor temperature**, **Feels-like temperature** (with a humidity source), **HVAC energy**, **Optimizer savings (30 days)**, **Cost of one degree today** (with a rate; otherwise **One degree, energy today**), **Learning progress**, **Controlling thermostat**, **Manual override** and **Aux heat running** (with strip heat). Everything else is a diagnostic, and the noisy ones (Forecast error now, Plan, Profiler status) are disabled by default. Entities for features you have not set up (rooms, calendars, appliances, a power sensor, strip heat) are no longer created.
  - **Control** replaces the monitor-only option, the Optimizer Enabled switch's meaning, and the need to reconfigure: on, the integration runs the thermostat; off, it only watches. It is always present and applies at once. (The pause and resume services remain for automations; Status shows **Paused** while they, or an A/B trial block, hold it.)
  - **Status** is one ENUM sensor: watching, learning, controlling, paused or overridden. It replaces Current Phase (now an attribute) and the free-text Learning Progress; **Learning progress** is now a percentage.
  - Names come from translations, so the friendlier names in `strings.json` are finally used. Existing entity IDs are kept by the registry; new installs get IDs from the new names.
  - **Indoor temperature** is the house on the thermostat's scale (H + b), the temperature the forecast and plan use, with the house, the thermostat and the offset as attributes.
  - **Meter check (30 days)** replaces Measured Savings 30 Days, which was tagged as an energy total on a rolling window (wrong statistics). Savings figures no longer carry the energy device class, so only consumption shows up in the Energy dashboard.
  - Cooling and heating rates follow your unit (°C/h on a Celsius install).
  - Big attributes (the plan's lists, the offset profile, room lists) are kept out of the recorder.
  - All entities belong to one service device named after the entry.
- **Removed or folded in:** Current Phase, Projected Schedule Savings (an attribute of Next change), Model Confidence (Learning progress), Thermal Mass (an attribute of Thermal time constant), House Thermal Load, Weighted Indoor Temperature, Measured Savings Today, Learning Active.

- **The meter check.** The weather-normalized regression of your optimizer-off days and the A/B trial now check the twin rather than compete with it: the panel's data says whether the meter agrees with the twin's optimizer effect within their uncertainties.
- **HVAC Energy Today and HVAC Energy Total count all the time.** Today is live rather than lagging up to an hour, and the total no longer stops while the model learns, so it is a proper Energy-dashboard meter.

- **The twin prices every figure hour by hour, in money and CO₂.** Each day keeps its hourly electricity price, grid carbon intensity and metered energy; each run's energy is priced at the hours it falls in. Savings against the reference, the optimizer's effect and the degree figures come in kWh, money and grams of CO₂. Before, the twin had no carbon at all and priced 30 days of energy at whatever the rate was at that moment.
- **What one degree costs, both ways.** The twin runs every day a degree warmer and a degree cooler than your real setpoints: "one more degree of comfort costs X a day; one degree back saves Y". The degree is your own (1°C on a Celsius install). It is looked up by today's full-day mean outdoor temperature (the hours so far and the forecast), and on auto (heat_cool) days the two setpoints keep a 2°F gap, as a real thermostat insists, instead of crossing.
- **The optimizer's effect no longer expires.** The household's usual schedule is kept per season, so after months of control the twin still has something to compare against.
- **Lifetime figures from the twin.** The optimizer's effect summed over every stored day it ran, in kWh, money and CO₂, once the twin is trusted.
- **Carbon intensity units.** The CO₂ sensor is converted from g/kWh, kg/kWh, lb/MWh or t/MWh; an indoor air CO₂ sensor (ppm) or a fossil share (%) is refused instead of read as g/kWh, and setup no longer suggests one. A new **Fixed grid carbon intensity** option (g/kWh) covers installs without an intensity sensor.
- The twin payload drops the hourly re-simulation of today, which nothing displayed.

- **One indoor signal, built one way: H + b.** H is the house temperature: an equal-weight average of your room sensors, screened for a stray sensor, never weighted by occupancy. b is the thermostat offset: what the thermostat reads above H, kept as a profile by hour of day because it follows the comfort-setting schedule (an Ecobee blending its bedroom sensor at night). Every model learns from H; every simulated thermostat (the plan, the thermostat-schedule forecast, the twin) runs while H + b is on the wrong side of its setpoint, because that is what the real one compares. Comfort ranges, setpoints and the Now tab stay on the thermostat's scale (H + b). With no room sensors H is the thermostat's reading and b is 0, as before.
  - Before, learning used the average with the thermostat in it plus a one-day running offset, so a nightly change in what an Ecobee blends became a slow ramp the model learned as drift. In a simulation, a 2–5°F nightly blend shift showed up as 0.04–0.10°F/h of false drift against a real drift of about 0.15°F/h. H does not move at all in that case.
  - A sensor that drops out or rejoins no longer moves H: each sensor's usual difference from the house is remembered. A new sensor joins without a step.
  - Sensors on the thermostat's own device count as rooms, and are set aside while only the fan runs (the fan-only stand-in is no longer needed). The thermostat's reading still votes in the outlier screen, so two room sensors can be judged against a third reading.
  - The live cycle, the history replay, both recorder backfills and the Beestat import all build H with the same code.
- **The twin learns from H and its thermostat runs on H + b.** The twin had gone back to the thermostat's own reading in 0.7.2; it now keeps each day's hourly offset and simulates every arm against it. **The twin starts over** on upgrade: its stored fit mixed signals that cannot be separated. The recorder backfill refills the last ten days; import a Beestat export again for older seasons.
- **The Beestat import rebuilds the house from the room sensor columns.** `Indoor Temperature` (what the Ecobee compared with its setpoints) becomes the offset. Beestat keeps about three months of sensor data against a year of thermostat data: days with no sensor columns feed the runtime views only and stay out of the twin. The service reports them as `runtime_only`.
- **Occupancy-weighted room averaging feeds the feels-like temperature only.** It used to feed the model too, which rebuilt Ecobee's "Follow Me" effect inside the integration.
- **New Thermostat Offset diagnostic sensor** (with room sensors only): b at this time of day, this cycle's reading, and the hourly profile.

### Removed

- **Options that did nothing:** UV index, barometric pressure and crawlspace temperature sensors (read nowhere), door and window sensors (they only raised a repair issue about themselves), solar panel area, count and efficiency, solar export rate and grid import (stored, never used), the demand-response trigger entity (the `demand_response` service needs none), and the thermostat deadband (only the removed comparison house used it). They are dropped from existing entries on upgrade.

- **The simulated comparison house ("counterfactual") and its sensors.** It held a midpoint thermostat in a copy of the house and booked the difference as savings, using a power curve whose capacity and COP fell by the same factor (so its "Modeled COP Effect" was really the gap between rated and metered watts). The twin replaces it. Removed: Modeled Savings Today, Cost Saved Today, CO2 Avoided Today, Baseline Energy Today, Worst Case Energy Today, Runtime Savings Today, Modeled COP Effect, Rate Arbitrage Savings Today, Carbon Shift Savings Today, Baseline/Optimized Average COP, COP Improvement, Comfort Hours Gained, Baseline Comfort Violations, Baseline Avg Indoor Temp, Baseline Confidence, Savings Accuracy, Avoided Aux Heat kWh Today.
- **Energy Saved Total, Cost Saved Total and CO2 Avoided Total.** They banked the weather regression's figure priced at a 24-hour average. **Optimizer Savings Total** replaces them: the twin's effect over every day the optimizer ran, with money and CO₂ as attributes and the regression's own total alongside for comparison.
- **The baseline capture and the savings accuracy tier** (and its `accuracy_tier_changed` event). The twin's usual-schedule build replaces the capture; `baseline_complete` now fires when the twin first has it.

- **Thermostat sensor blending options** (occupancy, schedule and median modes), the **Thermostat Blend Suspected** binary sensor and **Cross-Sensor Temp Spread**. H no longer contains the thermostat's blended reading, so there is nothing to mitigate; the offset sensor shows the difference.
- **The "indoor sensors diverging" repair issue.** It could never fire, and the house average screens a stray sensor itself.

### Fixed

- **Fan-only running was counted at full heating or cooling power** without a power sensor. The fan's own estimate (300 W) only applied to an action Home Assistant never reports (`fan_only`); it now matches `fan`.
- **The Beestat import lost second-stage runtime and emergency heat.** Beestat stores stage 1 as the time only stage 1 ran, so a row in stage 2 read as off; both stages are now added, for the compressor and the strips. Emergency heat (`auxiliary_heat`) was read as the system being off. A Celsius export is now converted.
- **The history replay read a °C thermostat as °F.** Climate attributes carry no unit of their own; the replay now uses the system's unit for them. It also passes strip heat to the profiler (from the thermostat's equipment report) instead of always "off".
- **Entering a time-of-use schedule stopped planning.** The schedule was stored as raw JSON text and then read as a list inside the planning step, which raised an error on every plan. The time-of-use field is removed: rates come from a rate entity or the flat rate. A fixed time-of-use tariff can be expressed as a template sensor (see the configuration guide).
- **Temperature differences were converted like temperatures on °C installs.** Prediction Error, Model Accuracy and Cross-Sensor Spread were tagged as temperatures, so Home Assistant converted a 0.5°F error to about −17.5°C. They now carry no temperature device class and are published in your unit (1°F = 5/9°C).
- **Optimizer Active was on in monitor-only mode.** It now means the integration is writing setpoints right now.
- **The Optimizer Enabled switch turned itself off during a manual override.** It now shows whether you have paused control, and an override or a stale forecast leaves it alone.
- **CI failed on every push.** hassfest rejected the `homeassistant` key in `manifest.json` (it belongs in `hacs.json`) and the entity `description` keys in `strings.json`; the tests needed numpy, which only the unused calibrator imported. The HACS check now finds brand icons in `custom_components/heatpump_optimizer/brand/`.

### Removed

- **Carbon and cost weights.** They only reordered a diagnostic ranking of hours; the planner has not derived setpoints from it for several releases.
- **The coefficient calibrator.** It was the slow outer loop of the EKF removed earlier and had not run since.

## 0.7.4

### Fixed

- **The first forecast after a restart started from the wrong temperature.** A plan made before the first five-minute update had no model temperature to start from and used the thermostat entity's own value, which on an Ecobee is a whole degree. On the development house the forecast began at 64.0°F with the house at 63.5°F, and stayed that far off until the next hourly plan. The same happened after saving a settings change, which reloads the integration. The first plan now starts from the current sensor average plus the stored thermostat offset, or from the thermostat's own sensor where there is no offset yet.
- **A plan made when the thermostat came back from being unavailable** started from the temperature recorded before it dropped out. It now runs after that cycle has read the house.

### Changed

- **README**: the room sensor notes separate what you can do from what the integration does on its own.

## 0.7.3

### Fixed

- **Fan-only running was read as the house cooling.** With only the blower on, the air at the thermostat is swapped for air from the rest of the house and its reading moves toward the rooms. On the development house the thermostat fell about 1.4°F an hour through fan-only runs while the rooms drifted at their usual 0.15°F an hour, and it came back in the half hour after the fan stopped. The thermostat is one of the sensors in the whole-house average, so each run looked like the house cooling: it was learned as drift and it put a miss in the forecast. While only the fan runs, and for 30 minutes after, the thermostat is now taken to sit where it last sat relative to the rooms in still air. The history replay does the same. With no room sensors there is nothing to stand in with, so those cycles are not learned from.
  - A ten-day replay of the whole integration scored its own forecasts at 0.75°F against 0.87°F at 24 hours and 0.83°F against 0.88°F at 12 hours, with the bias a day ahead down from 0.38°F to 0.16°F. Shorter lead times were unchanged.
  - The Indoor Temp Source sensor gains a `thermostat_held` attribute, true while the stand-in is in use.
  - The twin still records the thermostat's reading as it is, fan dips included.
- **Prediction Error and Model Accuracy were measured on the wrong scale.** They compared the forecast, which is in the model's temperature, with the plain average of the indoor sensors, so the thermostat offset showed up as a standing error. On the development house that was a 0.6°F bias on a forecast that was within 0.2°F. The same figure drives the corrections the optimizer makes when the house strays more than 1°F from the plan. Both are now measured in the model's temperature. The Apparent Temperature sensor is unchanged.

## 0.7.2

### Fixed

- **The twin was fitted on one temperature and fed another.** Its history (the recorder backfill and any imported thermostat export) is the thermostat's own reading. Since 0.6.0 each new day was recorded in the whole-house signal instead. The twin simulates a thermostat holding a setpoint, and the thermostat holds its own reading, so new days are recorded in that reading again. Where the thermostat has its own temperature sensor, the recorder backfill now uses it instead of the thermostat entity's rounded value.
- **A step between the recorded line and the forecast on the Now tab.** The recorded indoor line was the plain average of the indoor sensors; the forecast starts from that average on the thermostat's scale. On the development house the two met 0.6°F apart. The recorded line and the Indoor figure above it are now on the forecast's scale, which is also the scale of the setpoints and the comfort range drawn beside them. The dashboard's history backfill does the same.
- **"Optimizer active" shown in monitor-only mode.** The Learning Progress sensor, and the banner the dashboard builds from it, said the optimizer was active while it was only watching. The sensor now reads "Monitor only" with the model's confidence, and the banner is not shown.

## 0.7.1

### Fixed

- **Clear nights were forecast as sunny days.** The simulation reads day or night from the forecast's sun elevation, and only the regular five-minute update filled that in. A plan started any other way (at startup, after a settings change, from a service call or an occupancy change) had none, so a clear night used the sunny-day drift and the forecast showed the house holding its temperature until dawn. Found on the live install right after 0.7.0: the forecast was flat through a 50°F night. Every plan now gets sun elevation.

## 0.7.0

### Changed

- **The forecast follows your thermostat when the integration is not in control.** In monitor-only mode, while paused, during a manual override and before control has started, the indoor forecast was a simulation of the integration's own plan, which the house was not following. On the development house the plan warms up by 9:00 and the thermostat starts at 6:30, so the forecast ran cold: 2.4°F low a day ahead, worse than assuming no change. The forecast now simulates the thermostat's own program instead. The current setpoint is held until the time of day the thermostat usually changes it, then its typical weekday or weekend schedule is followed, read from the setpoints of recent days. Two days of history are enough to start; until then the current setpoint is held, where a new install used to forecast the house drifting with no heat at all.
  - A ten-day replay of the whole integration scored its own forecasts at 0.29°F against 0.44°F at one hour, 0.69°F against 1.19°F at six hours and 0.87°F against 2.49°F at 24 hours. The bias a day ahead went from about 2.4°F to 0.4°F, and the forecast now beats assuming no change at every lead time.
  - The forecast starts at the current time instead of the top of the hour.
  - A compressor that is already running is carried into the forecast, so it finishes its cycle instead of restarting from rest.
  - With control on, the forecast follows the plan as before.
- **Saved settings apply at once.** Changes made under Configure did nothing until the integration was reloaded by hand. Saving now reloads it, and what it has learned is kept.
- **Optimization Schedule sensor** gains a `forecast_basis` attribute: `thermostat`, `plan` or `passive`. The dashboard header says when the forecast is following the thermostat.
- **README and docs** cover the forecast basis and no longer tell you to reload after changing a setting.

## 0.6.1

### Fixed

- **One stray sensor could wreck the whole-house model.** 0.6.0 averaged every indoor sensor with no check. On the development house a sensor had spent an evening in a fridge ten days earlier; the history replay took its 29°F as the house cooling and learned a drift line that had the house falling to 53°F with 80°F outside. With three or more readings, one that is more than 6°F from the median is now left out of the average until it has been back in line for an hour, and a cycle in which one sensor jumps more than 1°F while the others hold still is not learned from. The same screen runs live and in the replay.
- **README pointed at the wrong settings page** for adding room sensors after setup.

## 0.6.0

### Changed

- **The model learns from the whole house.** With room temperature sensors configured, learning, forecasts, planning and forecast scoring now use the average of every indoor sensor and the thermostat, instead of the thermostat's reading alone. Until now the room sensors only fed the dashboard average. The average is kept on the thermostat's scale by a slowly tracked offset, so comfort ranges and setpoints are unchanged. With no room sensors nothing changes, except that a thermostat's own sensor entity is used where it is finer than the thermostat entity's rounded value.
  - On the development house, forecasts from two weeks of history (using the runtime and weather that happened) had half the error: 0.24°F against 0.46°F at one hour and 0.61°F against 1.22°F at 24 hours. A ten-day replay of the whole integration scored its own forecasts at 0.53°F against 0.84°F at one hour and 2.39°F against 2.80°F at 24 hours.
  - The history replay builds the same signal from each sensor's history.
  - Learning skips the step a sensor puts in the average when it joins or leaves.
  - The existing model keeps learning on the new signal. Call `reset_model` for a clean start.
- **Indoor Temp Source sensor** gains `model_temperature`, `thermostat_temperature`, `thermostat_offset` and `thermostat_entities` attributes.
- **Dashboard indoor line** now shows the temperature the forecast is made in, so the two join up.

### Fixed

- **The indoor average was smoothed up to three times per update.** Two diagnostic reads each advanced the smoothing, one of them with the thermostat left out. They now leave it alone.

## 0.5.8

### Fixed

- **The default model forecast a warming house.** Before the model has learned anything (a new install, or after a reset) the built-in default is used. Its drift curve described a house that sits 22°F above outdoors with no heat: with the system off, 65°F indoors and 60°F outside, it forecast 74°F a day later. The default now settles 7°F above outdoors. Heating and cooling rates are unchanged.
- **Cooling planned on cold mornings.** The planner chose its mode from a balance point that says nothing about the cooling limit, so a 37°F morning ahead of a mild afternoon was planned as "cool". Cooling is now planned only when the coming hours average warm enough to lift the house to its cooling limit. In a ten-day replay this removed every such hour (7 of 240).
- **A balance point from a few hours of data was trusted.** Three hours into learning the fitted balance point could be 31°F, which planned cooling in freezing weather. It is now used only once the drift fit has enough data.
- **The history replay learned from a different temperature than live learning.** Live learning records the thermostat's own reading; the replay added in 0.5.7 averaged in the room sensors. The replay now uses the thermostat's reading too (its own sensor entity when one is configured, which is finer than the thermostat entity's rounded value).

### Changed

- **Docs: what the indoor sensors feed.** The configuration guide and FAQ said room sensors and the blending options protect the model. They shape the whole-house average on the dashboard and the feels-like temperature; the model learns from the thermostat's reading.

## 0.5.7

### Fixed

- **The history replay never ran.** The step that waits for the recorder called a method the recorder does not have, so the 10-day replay failed at first start, after `reset_model` and from `rebootstrap`, each time logging "recorder check failed". It now waits correctly.
- **The replay placed thermostat history at the wrong times.** On a thermostat left in one mode, every temperature, action and setpoint row was dated to when the mode last changed. Rows are now dated to when they were recorded.
- **The replay could stall Home Assistant.** Lookups scanned the whole history for every 5-minute step, about 3 seconds of blocking on ten days of data. It now takes a fraction of a second.
- **Quiet sensors were dropped from the average.** A sensor whose value had not changed for 15 minutes was treated as dead and left out until it changed again. Sensors that report every 15 minutes went in and out all day, which moved the averaged indoor temperature without the house changing, and switched the outdoor reading between the sensor and the forecast. A reading now stands for 3 hours, counted from the sensor's last report. Sensors that are offline are still skipped. The replay follows the same rule, and it no longer learns a rate from the step when a sensor joins or leaves the average.
- **The thermostat could be counted twice.** If an indoor sensor belongs to the thermostat's own device, its reading was averaged in next to the thermostat's temperature, giving that one reading double weight. Such a sensor now stands in for the thermostat's temperature and is counted once. The history replay follows the same rule.
- **Dashboard error after an update.** A browser tab left open across an update could log "the name heatpump-optimizer-panel has already been used".
- **Overlapping chart labels.** Runtime by month printed the year beside the month, so "Nov 25" ran into "Dec"; the year now sits on its own line. The Twin daily and aux heat charts no longer print the first day's date on top of the next month start.

### Changed

- **New installs start in monitor-only mode.** Setup now defaults to watching and learning without touching the thermostat. Existing installs keep their current mode.
- **Weekend warm-by default is 9:00 instead of 12:00.** Existing installs that relied on the old default keep 12:00.
- **Money figures use Home Assistant's currency.** The dashboard no longer hardcodes "$".
- **Device manufacturer** now reads "negative-video" instead of a personal name.
- **Monitor-only help text** no longer mentions the removed EKF and says that a mode change needs a reload.
- **Shorter README.** The front page is now a short introduction with screenshots. Configuration, entities, services, FAQ and math moved to `docs/`. The deprecated LP optimizer section was dropped.

## 0.5.6

### Fixed

- **Days recorded before the twin was ready were never simulated.** Days closed while the twin fit lacked data stayed unsimulated even after a history import made the fit ready, so the twin waited for a week of new days before grading itself. On startup, stored days that still have their inputs are now simulated, keeping the watts they were closed with.

## 0.5.5

### Fixed

- **Twin "today" ignored the reference setting.** Today's "Holding the reference" figure was always simulated at 72°F, while the label showed the configured reference. It now uses the configured temperature.

## 0.5.4

### Fixed

- **Changing the twin's reference temperature left old days at the old one.** The re-simulation the twin spec calls for was never wired up, so after changing the reference, stored days kept the old figure and the savings mixed two yardsticks. On startup or reload, stored days are now re-run at the configured reference. Days whose inputs are gone (older than 60 days, and imported history) are flagged and left out of the savings figures.
- **Now chart: forecast lines started before "now".** The indoor and outdoor forecast lines and the error fan began at the forecast hour before the current time, so they overlapped the past. They now start exactly at "now".

## 0.5.3

### Fixed

- **HVAC Energy Today missed evening hours.** Hours were grouped by UTC date, so in US Eastern time everything after 7 pm counted toward the next day. The day now follows your local time zone.
- **Restarts lost energy.** Home Assistant does not unload integrations when it stops, so the last hour or so of energy, twin data and forecast scores was dropped on every restart. State is now saved when Home Assistant stops.
- **Twin used rated watts instead of your power sensor.** The recorder backfill never read the HVAC power sensor, so the twin converted runtime with rated watts (one figure for heat and cool). Backfilled days now carry metered watts per mode. Days already stored are filled once from the recorder. The Twin tab showed a fixed 3500/3500 W before any day was valid; it now shows the watts actually in use.
- **Warm-night forecasts could run away.** A drift line fitted on a few days of one weather condition (for example a week of 42-52°F nights) was extrapolated far outside that range: with the heat off and 60°F outside, the forecast reached 74°F overnight. Condition-specific drift lines are now used only near the outdoor temperatures they were fitted on, and the year-round line covers the rest.

## 0.5.2

### Fixed

- **Runaway indoor forecasts.** The plan's forecast could climb without limit (95°F with the heat set to 63 and 45°F outside), or fall without limit in hot weather. The profiler had fitted a separate drift line for cloudy hours that sloped the wrong way, and the drift's indoor-temperature correction reused that slope. That turned "a warmer house cools faster" into "a warmer house warms faster". A drift fit that does not rise with outdoor temperature is now rejected, and the indoor correction always uses the main drift line's slope, kept above zero. Present since solar-aware drift was added; it showed once the cloudy fit had enough data.

## 0.5.1

### Fixed

- Home Assistant logged a warning for the three twin kWh sensors: the energy device class is only allowed with a total, and these are trailing-window measurements. They keep the kWh unit without the device class.

## 0.5.0

### Added

- **Twin.** A simulated copy of the house replays every day from your real setpoints, then reruns the same day holding a reference temperature (72 by default), 1 F warmer, the optimizer's plan and your usual schedule. Every comparison is twin against twin on the same weather, so model error cancels instead of showing up as savings.
  - The twin's rates are fitted from the house's own history: heat loss to outside, heating and cooling strength by outdoor temperature, strip heat, and sun on the roof and one wall, including heat stored and released hours later. The wall direction is picked from the data.
  - Strip heat follows how the thermostat actually stages it: after a learned stretch of compressor runtime (30 minutes on an Ecobee), below a learned outdoor temperature.
  - Each day is simulated by a fit that never saw it, and the twin is graded against real runtime. A poor grade hides every modeled figure.
  - New Twin tab: accuracy, savings against the reference, optimizer effect, cost of one degree, aux heat by cause (recovery, cold, other), and same weather last year.
  - New sensors: Twin Accuracy, Twin Savings vs Reference 30 Days, Twin Optimizer Effect 30 Days, Cost of a Degree Today.
  - New options for the reference heat and cool setpoints.
  - New service `import_thermostat_history` reads a Beestat 5-minute export so the twin and the Energy tab start with last season.
  - The twin backfills from recorder history once on first start.

### Fixed

- The runtime-to-weather fit compared each candidate against a rounded copy of the best one, so near-ties could pick the wrong balance temperature.

## 0.4.0

### Added

- **Dashboard tabs.** The sidebar panel gains Now, Model and Energy tabs beside the existing cards (now under Overview).
  - Now: the last 24 hours and the next 24 on one time axis, with indoor, setpoints, the promised band, outdoor and compressor duty; the plan as a table; input health.
  - Model: rate against outdoor temperature for drift, heating and cooling, with observation counts per bin; forecast error by lead time against assuming no change; bias by hour and by outdoor temperature.
  - Energy: daily runtime against outdoor temperature with a degree-day fit; runtime by month; minutes by hour of day; a log of morning recoveries.
- A dashboard archive behind those tabs: each plan's forecast is scored at 1, 3, 6, 12 and 24 hours; an hourly log is kept for two months and a daily roll-up for two years; each morning recovery is timed. The hourly log and recoveries are backfilled once from recorder history. Served to the panel over a websocket command.

### Fixed

- "Warm by" recoveries were sized a full degree short. Arrival was checked against the thermostat differential (1°F by default) instead of the half degree intended, so a plan that would still be at 62°F at the target time counted as on time. Arrival is now the warmest simulated temperature between the start and the target, within 0.5°F of the daytime minimum.
- The panel's compressor activity came out wrong on a heat/cool thermostat: action changes are attribute changes there, and the history was read by the wrong timestamp.

## 0.3.1

### Fixed

- The sidebar panel was a blank page. `panel.js` had a syntax error (a dangling `else` left by the estimator removal), so the browser refused to load it.
- The panel looked entities up by internal key, while entity IDs come from display names. Seventeen lookups never matched: the panel was permanently in its "learning" layout, and the savings, model-accuracy and pre-conditioning figures never appeared. Entities are now resolved through the frontend entity registry, with the ID suffix as a fallback.
- The Building Profile and learning cards graded an R-value, thermal mass, HVAC tonnage and solar gain from sensors that no longer exist. They now show what is measured: the thermal time constant and the current heating and cooling rates.
- The House Thermal Load card no longer lists removed components as "+0 BTU/hr".

### Added

- `tools/validate.py` and the test suite parse the panel's JavaScript, so a syntax error fails validation instead of reaching a browser.

## 0.3.0

Found by replaying the real setup path and five-minute cycle against ten days of recorder data from a live house, plus a winter simulation of schedule alternatives.

### Added

- **Morning warm-up.** How the heat setpoint returns from the sleep minimum to the daytime minimum is now an occupant preference instead of a clock time. "Warm by a set time" (default: 9:00 on weekdays, 12:00 on weekends) holds the sleep minimum and starts just in time, sized by simulation. "Hold a modest temperature, finish when it warms up outside" holds an interim temperature and finishes once the forecast reaches a threshold. The previous step-at-sleep-end behavior remains available. Configure under Sleep Schedule.
- `tools/validate.py` and the test suite now fail on a name that is used but never defined in a module.

### Fixed

- The integration could not be imported: `coordinator_helpers.py` used `@callback` without importing it.
- Opening Configure → Equipment raised an error: the step used a variable it never defined.
- On a heat/cool (auto) thermostat the heat setpoint could be written to 70-76°F. The side to write was guessed from the indoor temperature against the wrong comfort band. Both setpoints are now always written explicitly, each clamped to its own band.
- Away and vacation targets could fall below the safety floor: the dual-setpoint write had no clamp and the away widening was applied twice.
- The "safe default" written on every Home Assistant stop or reload, and repeatedly during a forecast outage, was a comfort-band midpoint (heat 70°F in winter). The optimizer now restores the flat comfort edges, once, and only if it has something of its own to undo.
- A user pause was lost on restart, and unloading while paused wrote a setpoint.
- Pausing or a manual override stopped the profiler, the aux-heat learner and energy metering, not just control.
- Passive-drift and HVAC-rate lookups assumed every table was recorded at 72°F indoors. Each bin now carries the indoor temperature it was recorded at. On a house that winters at 62°F, six-hour coast forecasts improved from 2.4°F to 1.0°F mean error.
- Thinly observed bins were used verbatim, producing a heating table that read +0.12°F/hr at 46-47°F and +2.18 at 48°F. Exported tables are now shrunk toward the trendline and smoothed across neighbouring bins.
- Mode detection chose "cool" on a 31°F morning when the afternoon was mild.
- Mild days produced no plan at all, left the thermostat at its last setpoint and re-planned every five minutes.
- Tactical corrections could raise the heat setpoint above the comfort floor (or lower the cool setpoint below the ceiling) because the house was colder (or warmer) than the model predicted. Corrections may now only relax a pre-conditioning target toward the flat edge.
- Override detection compared the heat setpoint it wrote with the cool setpoint the thermostat reported, and treated its own writes as manual overrides.
- Savings accrued whether or not the optimizer was controlling anything. Hours in monitor-only mode, paused or overridden now claim nothing, and the lifetime totals are banked from measured days instead of the digital twin. Totals from earlier versions are retired on first load.
- The digital twin was consulted before it had closed the hour, so its result was never used.
- After an upgrade the counterfactual ran at a default 30,000 BTU/hr instead of the configured tonnage.
- A calendar's default "home" marked an empty house as occupied; a calendar "away" was ignored when no presence entities were configured.
- Auxiliary appliance states were never refreshed, so their sensors stayed unknown.
- `away_comfort_delta`, `override_grace_period_hours`, `occupancy_debounce_minutes` and `cost_weight` were read from options and then ignored.
- A configured outdoor sensor that had gone stale was silently replaced by the forecast without raising the repair issue.
- "Calibrated" savings accuracy was reported regardless of how wrong recent temperature forecasts had been.
- Restarting cleared today's energy, the forecast-error history and the stale-sensor window.

### Removed

- Weather Heat Transfer, Solar Heat Gain, Occupancy Heat Gain and Boundary Zone Heat Transfer sensors. Nothing had produced their values since the thermal estimator was removed. Their registry entries, and those of four older estimator sensors, are cleaned up on upgrade.
- The "Enable coefficient calibration" option, which no longer did anything.

### Changed

- Effective Cooling/Heating Rate have new entity IDs (`..._effective_cooling_rate`, `..._effective_heating_rate`). Their unit had changed from BTU/hr to °F/h under the old IDs, which the recorder reports as a unit conflict.
- Auxiliary appliance heat is no longer subtracted from profiler observations. It stays inside the measured drift, because nothing added it back at prediction time.

## 0.1.0

Initial release.

- Adaptive thermal model via Extended Kalman Filter (two-node RC circuit, 8-state estimation)
- Beestat temperature profile import for fast initialization
- Three-tier hierarchical control (strategic scheduling, tactical drift correction, watchdog override detection)
- Forecast-based setpoint optimization (work-based heuristic and optional LP solver)
- Counterfactual digital twin for savings tracking with decomposition (runtime, COP, rate, carbon)
- Occupancy-aware scheduling with calendar integration and pre-conditioning
- Room-aware indoor temperature weighting by occupancy
- Demand response support with temporary constraint system
- Multi-entity sensor fallback chains for resilience
- 45+ sensor entities for diagnostics, savings tracking, and model transparency
- Model export/import for backup and transfer
