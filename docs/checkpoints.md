# When the house changes: checkpoints

[Back to the README](../README.md)

New windows, attic insulation, air sealing or a new heat pump change how the house behaves. Everything the integration learned before then describes a house that no longer exists: it would forecast with the old drift, price runtime at the old equipment's draw, and blur the old and new houses together for months while the averages caught up.

A checkpoint tells the integration the date and what changed. It does two things:

1. **Relearns the house from that day**, cleanly, without the old house mixed in.
2. **Measures the change**: energy, cost, CO₂, and the house's own figures, before against after.

![The card after a checkpoint, in an earlier version: "Since new windows", heating 25% less, the amount saved and the days it rests on (sample data)](images/checkpoint-home.png)

## Adding one

Open the panel, and under the house chart open **Record a change to the house**, on the day of the work or afterwards. The same thing as an action, from **Developer tools → Actions**:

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

## What is relearned and what is kept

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

## How the change is measured

Comparing last month's bill with this month's says little, because the weather, your setpoints and your tariff all moved too. The integration holds those still.

**The main figure.** The model of the house as it was is kept. On every day after the checkpoint it is run with that day's real weather and your real setpoints, and the result is set against what the house actually used. The difference is the change from the work alone. Cost and CO₂ use one rate and one carbon figure on both sides, so a tariff change is not read as an improvement.

**The cross-check.** The meter alone, in energy per degree-day, before against after, using only weather both sides saw. It cannot tell a change in settings from a change in the house, which is why it is the check and not the headline. It is shown in the drawer.

**The house's own figures**, before and now, each marked better, worse or about the same:

- time constant (how long the house holds its temperature)
- heat lost per hour in the cold, and gained per hour in the heat
- heating and cooling rate
- energy per degree-day
- after an equipment change: heating and cooling draw, backup heat draw, and the temperature below which backup heat comes on

![The before-and-now card, in an earlier version: the change, then each figure before and now, marked better or about the same, and what is still being learned (sample data)](images/checkpoint.png)

The proof is one click down, in the **Since (your change): method** drawer under the house chart: both sides in kWh, the difference in cost and CO₂, the margin, days left out, and the meter cross-check.

![The drawer: house before 331 kWh, used 247 kWh, margin of 7%, one day left out, and the meter alone reading 25% less per degree-day (sample data)](images/checkpoint-proof.png)

## What it will not claim

- **Too small to tell yet.** A change smaller than the model's own margin shows no number. The margin comes from the day-to-day scatter on both sides.
- **Fourteen days first.** No figure until there are 14 days to compare.
- **Only weather both houses saw.** A day colder or hotter than anything the old house was measured in is left out, and the drawer says how many were.
- **Heating and cooling apart.** A job done in December says nothing about cooling until summer. The cooling figure appears on its own when there are cooling days.
- **Only a checked model.** If the old model was not within its accuracy grade when the checkpoint was made, the main figure is withheld and the meter cross-check is all you get.
- **No verdict from a half-learned model.** The house's own figures (time constant, drift, heating rate) appear once the new model has 14 days and has caught up with the old one's coverage. Before that, the same house would read as changed.
- **Only a clean old model.** Make the checkpoint within a week of the work. Until you do, the model keeps learning the changed house as if it were the old one. Entered more than 7 days late, the main figure is withheld and the meter cross-check is all you get.

Five days after the same job, the card shows a dash and says what it is waiting for:

![The same card five days in: no figure, "9 more days needed" (sample data)](images/checkpoint-early.png)

## Where it shows

- **Home**: one card, "Since new windows", with the change and how many days it rests on.
- **House**: the same figure with the before-and-now table.
- **By outdoor temperature → Since (your change): method**: every unit (kWh, cost, CO₂, margin), the meter cross-check, days left out, your note and earlier checkpoints.

Nothing appears on the panel until a checkpoint exists.

## Backdating, several checkpoints and undo

- **Backdating.** A checkpoint can be dated in the past. The twin refits from the days since, which it keeps for 60 days. The response model is refilled from at most 10 days of recorder history. Dated further back than that, the new model starts thin and fills in as it runs.
- **Several checkpoints.** Each is compared with the house just before it. Two changes less than 30 days apart cannot be told apart and are measured together; the panel says so.
- **Undo.** `heatpump_optimizer.remove_checkpoint` takes the latest checkpoint back and restores the model from before it. Days recorded since are kept. Only the latest checkpoint can be taken back.

```yaml
action: heatpump_optimizer.remove_checkpoint
```

See [Services](services.md#heatpump_optimizeradd_checkpoint--remove_checkpoint) for the response each action returns, and [How it works](how-it-works.md#checkpoints) for the detail.
