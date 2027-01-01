"""Forward temperature simulation using the performance model.

Simulates indoor temperature over time given a schedule and weather forecast.
Uses 5-minute time steps to match the thermostat update interval.

The simulated thermostat is *stateful*: it latches on above
``target + differential/2`` and stays on until ``target - differential/2``
(mirrored for heat).  A stateless predicate makes the simulated indoor temp
ride permanently at the ON threshold, which manufactures a comfort violation
for every schedule that legitimately uses a comfort band edge.

Schedule entries may carry a dual setpoint pair (``target_temp_low`` /
``target_temp_high``).  When both are present the simulated thermostat
arbitrates like a real heat_cool thermostat: heat below the low setpoint,
cool above the high one, coast in between.

The model's physics runs on the house temperature H. A thermostat reads
H + b(t), where b is the thermostat offset (engine/indoor_signal.py): an
Ecobee blending in its bedroom sensor at night reads differently from the
house. With an ``offset`` function the simulated thermostat compares
H + b(t) with its setpoint, and temperatures go in and come out on that
scale, so callers keep working in thermostat numbers. Without one, b is 0.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta

from .data_types import ForecastPoint, ScheduleEntry, SimulationPoint
from .moving_air import MovingAir
from .performance_model import PerformanceModel
from .start_timing import gap_left, spread

# Floor on the simulated thermostat differential.  A zero differential
# degenerates into a stateless predicate and reintroduces the ride-at-target
# artifact this module exists to avoid.
MIN_DIFFERENTIAL_F = 0.2

# Auxiliary (electric resistance) strip heat engages when the compressor is
# running and the house is still this far below target.  Mirrors the droop
# staging a real heat pump thermostat uses.
AUX_DROOP_F = 1.5

# Aux is only considered plausible within this margin of the heat balance
# point; above it the compressor has capacity to spare.
AUX_BALANCE_MARGIN_F = 5.0

# Early start ("smart recovery"). A thermostat running its own program starts
# ahead of a scheduled step toward comfort, so the house is there when the
# step arrives. The setpoint it reports does not move until the step.
# A step smaller than this is not worth starting early for.
PREHEAT_STEP_F = 1.5
# The thermostat looks no further ahead than this.
PREHEAT_MAX_LEAD_MIN = 360.0
# Heat already running this far past the setpoint in force is an early start
# under way, not the end of an ordinary cycle.
PREHEAT_UNDERWAY_F = 0.5
# Below this rate (F per hour) the system is taken as unable to close the
# gap, and the early start goes out to the full look-ahead.
PREHEAT_MIN_RATE = 0.05

SETTLED_MIN = 120.0  # a run of unknown length has moved the air as far as it goes

# Opt-in model hooks (docs/internal/TWIN_STATS_SPEC.md 3.6). A model that
# defines neither, such as PerformanceModel, simulates exactly as before.
#
# * ``model.begin_run(start, indoor, forecast)`` returns the model a run uses,
#   for a house that remembers: heat stored in it, sun still arriving
#   (``twin_house.HouseModel``). ``model.end_step(indoor)`` is called with the
#   house temperature after every step.
# * ``model.begin_step(time)`` is called at the top of every step, before any
#   rate is read, for models whose rates vary with the time of day (the twin
#   house model's delayed sun).
# * ``model.aux_rule`` as ``{"runtime_min": R, "lockout_f": L}`` replaces the
#   droop rule with runtime staging: strips come on once the compressor has
#   been heating without a break for R minutes, only at or below L outdoor,
#   and only while the house is below target. Optional keys, as a thermostat's
#   own thresholds work:
#     ``start_gap_f``    the house must be this far below target for the
#                        runtime to bring strips in; once on they stay until
#                        the call for heat ends.
#     ``comp_min_f``     below this outdoor temperature the compressor is
#                        locked out and the strips heat alone.
#     ``night_offset_f`` how far below the model's outdoor temperature the
#                        thermostat's own outdoor reading sits after dark (it
#                        reads a weather service, not the house's sensor).
#                        Both cutoffs are judged on the thermostat's reading.
# * ``model.frost`` as ``{"lo", "hi", "rh", "wet_f", "dry_f"}`` adjusts the
#   compressor's heating rate between ``lo`` and ``hi`` outdoor: by ``wet_f``
#   (negative, F per hour) at or above ``rh`` percent humidity, where the coil
#   frosts and defrosts, and by ``dry_f`` below it. Needs humidity in the
#   forecast points; without it nothing is adjusted.

#
# * ``model.reading`` is how the thermostat itself runs its heating, learned
#   from its own runs. Every key is optional:
#     ``on_f``, ``off_f``  it starts the compressor when it reads this far
#                        below the setpoint and stops this far above it (in
#                        place of the symmetric differential).
#     ``cool_on_f``, ``cool_off_f``  the same for cooling: above the setpoint
#                        and below it.
#     ``release_f``      strips go off once the house is within this of the
#                        setpoint. Absent, they stay until the call ends.
#
# * ``model.air`` is how far the sensors read from the house while air is blown
#   (``moving_air``). The thermostat acts on that reading, and it is the one
#   reported: it is what the sensors will show.


# A heat setpoint raised by this much asks for more heat: the thermostat decides on strips again.
STAGE_SETPOINT_RISE_F = 0.5
# How long after its count ends a thermostat that asks once is still deciding.
STAGE_WINDOW_MIN = 10.0
# Past the count by this much, a thermostat that asks again is taken to be asking again.
STEP_AFTER_MARK_MIN = 10.0


class ThermalSimulator:
    """Simulates indoor temperature forward in time."""

    def __init__(
        self,
        model: PerformanceModel,
        offset: Callable[[datetime], float] | None = None,
        preheat: bool = False,
        early_pace: float | None = None,
        lean: float = 0.0,
    ):
        self.model = model
        # b(t): what the thermostat reads above the house at time t.
        self.offset = offset
        # Whether the simulated thermostat starts early for a scheduled step
        # (see PREHEAT_STEP_F). Off for setpoints the optimizer writes as
        # holds: a thermostat only starts early for its own program.
        self.preheat = bool(preheat)
        # The pace (F per hour) this thermostat allows for a heating early
        # start, learned from its recent ones (``twin.early_pace``). None: the
        # rate the model expects in the weather.
        self.early_pace = early_pace
        # How many usual misses (``start_timing.spread``) nearer to starting the
        # house is taken to be than expected, up to the first start.
        self.lean = float(lean)
        self._slack = 0.0
        self._run_model: PerformanceModel | None = None
        # The stored heat the last run ended with, where the model has any.
        self.end_stored: float | None = None

    @property
    def _house(self) -> PerformanceModel:
        """The model of the run in progress, or the one given."""
        return self._run_model if self._run_model is not None else self.model

    def _offset_at(self, when: datetime) -> float:
        return self.offset(when) if self.offset is not None else 0.0

    def simulate(
        self,
        initial_indoor_temp: float,
        forecast: list[ForecastPoint],
        schedule: list[ScheduleEntry],
        dt_minutes: float = 5.0,
        passive_only: bool = False,
        initial_hvac_on: bool = False,
        initial_mode: str | None = None,
        initial_run_minutes: float | None = None,
        initial_staged_minutes: float | None = None,
        initial_strips_on: bool = False,
        initial_air: dict[str, list[float]] | None = None,
        initial_gap: float = 0.0,
    ) -> list[SimulationPoint]:
        """Simulate indoor temp over the schedule period.

        Args:
            initial_indoor_temp: Starting indoor temperature (°F), on the
                thermostat's scale (H + b at the start)
            forecast: Outdoor temperature timeline
            schedule: Target temps and modes over time
            dt_minutes: Time step (default 5 min to match thermostat interval)
            passive_only: If True, use passive_drift() for all steps regardless
                of schedule (for learning mode where HVAC is not controlled)
            initial_hvac_on: Whether the compressor is already running at the
                start of the window (seeds the hysteresis state)
            initial_mode: "heat" or "cool", what it is running for. Without
                it a running compressor is not carried into the first step.
            initial_run_minutes: How long that run has lasted. None when not
                known: the strips' wait starts from here.
            initial_staged_minutes: How long the thermostat has counted toward
                strips (``twin.StageClock``). None: as long as the run.
            initial_strips_on: Whether strips are running with it. A
                thermostat that asks once has asked, so they are not brought
                in again: without this a forecast begun mid-run dropped them.
            initial_air: What earlier runs have done to the air the sensors
                read, at the start (``MovingAir.units``). If None, what the run
                in progress has done, or still air.
            initial_gap: What the thermostat reads now above the scale given
                in. It decides on that reading, and the gap fades
                (``start_timing.gap_left``). The points stay on the scale.

        Returns:
            List of SimulationPoints at each time step
        """
        if not schedule or not forecast:
            return []

        start_time = schedule[0].start_time
        end_time = schedule[-1].end_time
        dt_hours = dt_minutes / 60.0

        # The physics runs on the house temperature; the thermostat sees it
        # plus the offset.
        air = MovingAir(initial_air)
        if initial_air is None and initial_hvac_on:
            air.step(SETTLED_MIN if initial_run_minutes is None else initial_run_minutes, initial_mode)
        learned_air = getattr(self.model, "air", None)
        if not isinstance(learned_air, dict):
            learned_air = None
        house_temp = initial_indoor_temp - self._offset_at(start_time) - air.apart(learned_air)
        cumulative_runtime = 0.0
        cumulative_aux = 0.0
        hvac_on = bool(initial_hvac_on)
        active_mode = initial_mode if hvac_on and initial_mode in ("heat", "cool") else "off"
        results: list[SimulationPoint] = []
        current_time = start_time
        house = self.model
        if hasattr(type(house), "begin_run"):
            house = house.begin_run(start_time, house_temp, forecast)
        self._run_model = house
        begin_step = getattr(house, "begin_step", None)
        end_step = getattr(house, "end_step", None)
        aux_rule = getattr(house, "aux_rule", None)
        if not isinstance(aux_rule, dict):
            aux_rule = None
        heating_now = hvac_on and active_mode == "heat"
        # Compressor heating without a break, this call.
        heat_run_minutes = float(initial_run_minutes or 0.0) if heating_now else 0.0
        aux_on = bool(initial_strips_on) and heating_now  # strips latched on by the runtime rule
        # The thermostat's count toward strips: from the compressor's start or
        # strips stopping. A raised setpoint asks again (``twin.StageClock``).
        staged_minutes = (
            heat_run_minutes if initial_staged_minutes is None or not heating_now else float(initial_staged_minutes)
        )
        staged_target: float | None = None
        staged = (
            aux_rule is not None and aux_rule.get("runtime_min") is not None and aux_rule.get("lockout_f") is not None
        )
        comp_min = aux_rule.get("comp_min_f") if aux_rule is not None else None
        night_offset = float(aux_rule.get("night_offset_f") or 0.0) if aux_rule is not None else 0.0
        frost = getattr(self._house, "frost", None)
        if not isinstance(frost, dict):
            frost = None
        reading = getattr(self._house, "reading", None)
        if not isinstance(reading, dict):
            reading = None
        self._heat_band = (
            (float(reading["on_f"]), float(reading.get("off_f") or 0.0))
            if reading is not None and reading.get("on_f") is not None
            else None
        )
        self._cool_band = (reading.get("cool_on_f"), reading.get("cool_off_f")) if reading is not None else None
        release = reading.get("release_f") if reading is not None else None
        steps = self._comfort_steps(schedule) if self.preheat and not passive_only else []
        recovering: tuple[datetime, str, float] | None = None  # the step being started early for
        if steps and hvac_on:
            entry = self._get_schedule_entry(start_time, schedule)
            observed = house_temp + self._offset_at(start_time) + air.apart(learned_air) + initial_gap
            recovering = self._preheat_underway(steps, start_time, entry, observed, active_mode)

        started = hvac_on
        while current_time <= end_time:
            minutes_in = (current_time - start_time).total_seconds() / 60.0
            self._slack = 0.0 if started or not self.lean else self.lean * spread(minutes_in)
            if begin_step is not None:
                begin_step(current_time)
            outdoor_temp = self._interpolate_forecast(current_time, forecast)
            entry = self._get_schedule_entry(current_time, schedule)
            moved = air.apart(learned_air)
            # What the model's rates are read at: the sensors' reading, moved
            # air and all, because that is what they were fitted against. Read
            # at the house alone, a run was taken to leak and to draw on the
            # walls as if its own draught were not there, and cooling days came
            # out colder the harder the stored heat pulls.
            indoor_temp = house_temp + moved
            # What the sensors show and the thermostat compares.
            shown = indoor_temp + self._offset_at(current_time)
            observed = shown + (initial_gap * gap_left(minutes_in) if initial_gap else 0.0)

            # Solar condition for this time step (from forecast cloud cover)
            solar_cond = self._interpolate_solar_condition(current_time, forecast)

            aux_running = False
            compressor_heating = False
            # The compressor's rate in this weather, frost included.
            frost_adj = (
                self._frost_adjust(frost, outdoor_temp, self._humidity_at(current_time, forecast))
                if frost is not None
                else 0.0
            )
            # What the thermostat believes it is outside.
            seen_outdoor = outdoor_temp - (night_offset if night_offset and solar_cond == "night" else 0.0)

            if passive_only or entry is None or entry.mode == "off":
                # No HVAC - passive drift only
                hvac_on = False
                active_mode = "off"
                rate = self._house.passive_drift(outdoor_temp, indoor_temp, solar_condition=solar_cond)
            else:
                early = None
                if steps:
                    if recovering is not None and current_time >= recovering[0]:
                        recovering = None
                    if recovering is None:
                        recovering = self._preheat_due(
                            steps, current_time, observed, outdoor_temp, indoor_temp, frost_adj
                        )
                    if recovering is not None:
                        early = self._preheat_running(recovering, observed, hvac_on, active_mode)
                if early is not None:
                    # Running for the coming setpoint. Strips are still judged
                    # against the setpoint in force, which the house is at or
                    # above, so an early start is the compressor's alone.
                    step_mode, hvac_on = early, True
                    target = self._entry_target(entry, early)
                    if target is None:
                        target = recovering[2]
                else:
                    step_mode, target, hvac_on = self._thermostat_step(entry, observed, hvac_on, active_mode)
                active_mode = step_mode
                if not hvac_on or step_mode == "off":
                    rate = self._house.passive_drift(outdoor_temp, indoor_temp, solar_condition=solar_cond)
                elif step_mode == "cool":
                    # Profile deltas represent the OBSERVED indoor temp change
                    # per hour of runtime, which already includes passive drift.
                    # Do NOT add passive_drift on top.
                    rate = self._house.cooling_delta(outdoor_temp, indoor_temp)
                    cumulative_runtime += dt_minutes
                elif step_mode == "heat" and comp_min is not None and seen_outdoor < comp_min:
                    # Compressor locked out by the cold: the strips heat alone.
                    aux_running = True
                    rate = self._aux_only_delta(outdoor_temp, indoor_temp, solar_cond)
                    cumulative_aux += dt_minutes
                    cumulative_runtime += dt_minutes
                elif step_mode == "heat":
                    compressor_heating = True
                    # Same: Profile heating deltas already include drift.
                    rate = self._house.heating_delta(outdoor_temp, indoor_temp) + frost_adj
                    if staged_target is not None and target - staged_target >= STAGE_SETPOINT_RISE_F:
                        # A raised setpoint is a new question. A compressor
                        # already past the runtime is asked now: the morning
                        # step after an early start. One short of it is asked
                        # when it gets there.
                        staged_minutes = min(heat_run_minutes, float(aux_rule["runtime_min"])) if staged else 0.0
                    staged_target = target
                    if staged:
                        asks_once = bool(aux_rule.get("once"))
                        again = aux_rule.get("again_f")
                        asks_again = asks_once and again is not None and seen_outdoor <= again
                        aux_running = self._aux_runtime_engaged(
                            aux_rule,
                            seen_outdoor,
                            observed,
                            target,
                            staged_minutes if asks_once else heat_run_minutes,
                            aux_on,
                            release,
                            step_minutes=max(dt_minutes, STAGE_WINDOW_MIN) if asks_once and not asks_again else None,
                            again_gap=aux_rule.get("again_gap_f") if asks_again else None,
                        )
                        if aux_on and not aux_running:
                            staged_minutes = -dt_minutes  # strips stopped: the count starts over after this step
                    else:
                        aux_running = self._aux_engaged(outdoor_temp, observed, target)
                    if aux_running:
                        aux_rate = self._house.aux_heating_delta(outdoor_temp, indoor_temp) + frost_adj
                        if aux_rate > rate:
                            rate = aux_rate
                        cumulative_aux += dt_minutes
                    cumulative_runtime += dt_minutes
                    heat_run_minutes += dt_minutes
                    staged_minutes += dt_minutes
                else:
                    hvac_on = False
                    rate = self._house.passive_drift(outdoor_temp, indoor_temp, solar_condition=solar_cond)

            started = started or hvac_on
            if not compressor_heating:
                heat_run_minutes = 0.0
                staged_minutes = 0.0
                staged_target = None
            aux_on = aux_running and compressor_heating

            results.append(
                SimulationPoint(
                    time=current_time,
                    indoor_temp=round(shown, 2),
                    outdoor_temp=outdoor_temp,
                    hvac_running=hvac_on,
                    cumulative_runtime_minutes=cumulative_runtime,
                    hvac_mode=active_mode if hvac_on else "off",
                    aux_running=aux_running,
                    cumulative_aux_minutes=cumulative_aux,
                    house_temp=round(house_temp, 2),
                )
            )

            house_temp += rate * dt_hours
            air.step(dt_minutes, active_mode if hvac_on and not aux_running else None)
            if end_step is not None:
                # The stored heat was fitted as following the reading, and starts from it.
                end_step(house_temp + air.apart(learned_air))
            current_time += timedelta(minutes=dt_minutes)

        self.end_stored = getattr(house, "stored", None)
        self._run_model = None
        return results

    # ── Early start for a scheduled step ───────────────────────────

    @staticmethod
    def _entry_target(entry: ScheduleEntry, mode: str) -> float | None:
        """The entry's heat or cool setpoint, None when it has none for ``mode``."""
        if entry.target_temp_low is not None and entry.target_temp_high is not None:
            return entry.target_temp_low if mode == "heat" else entry.target_temp_high
        return entry.target_temp if entry.mode == mode else None

    def _comfort_steps(self, schedule: list[ScheduleEntry]) -> list[tuple[datetime, str, float]]:
        """``(time, mode, new setpoint)`` for each scheduled step toward comfort.

        A heat setpoint going up, or a cool setpoint coming down, by at least
        ``PREHEAT_STEP_F`` between one entry and the next.
        """
        steps: list[tuple[datetime, str, float]] = []
        for before, after in zip(schedule, schedule[1:], strict=False):
            if before.end_time != after.start_time:
                continue
            for mode, sign in (("heat", 1.0), ("cool", -1.0)):
                old = self._entry_target(before, mode)
                new = self._entry_target(after, mode)
                if old is not None and new is not None and sign * (new - old) >= PREHEAT_STEP_F - 1e-9:
                    steps.append((after.start_time, mode, new))
        return steps

    def _preheat_due(
        self,
        steps: list[tuple[datetime, str, float]],
        now: datetime,
        observed: float,
        outdoor_temp: float,
        indoor_temp: float,
        frost_adj: float = 0.0,
    ) -> tuple[datetime, str, float] | None:
        """The next step, if it is time to start for it.

        The thermostat starts once the time it expects to need, the gap to
        the coming setpoint over the pace it allows (``early_pace``, else the
        rate the system manages in this weather), is all the time that is left.
        """
        for step in steps:
            when, mode, target = step
            minutes = (when - now).total_seconds() / 60.0
            if minutes <= 0:
                continue
            if minutes > PREHEAT_MAX_LEAD_MIN:
                return None
            if mode == "heat":
                gap = target - observed + self._slack
                rate = self.early_pace or self._house.heating_delta(outdoor_temp, indoor_temp) + frost_adj
                slack = max(self._house.heat_differential, MIN_DIFFERENTIAL_F) / 2
            else:
                gap = observed - target + self._slack
                rate = -self._house.cooling_delta(outdoor_temp, indoor_temp)
                slack = max(self._house.cool_differential, MIN_DIFFERENTIAL_F) / 2
            if gap <= slack:
                return None
            need = gap / rate * 60.0 if rate > PREHEAT_MIN_RATE else PREHEAT_MAX_LEAD_MIN
            return step if need >= minutes else None
        return None

    def _preheat_underway(
        self,
        steps: list[tuple[datetime, str, float]],
        now: datetime,
        entry: ScheduleEntry | None,
        observed: float,
        mode: str,
    ) -> tuple[datetime, str, float] | None:
        """The step a system already running at the start is running for, if any.

        Heat that runs with the house past the setpoint in force is not
        holding that setpoint: the thermostat has started for the next one.
        """
        now_target = self._entry_target(entry, mode) if entry is not None else None
        if now_target is None:
            return None
        past = observed - now_target if mode == "heat" else now_target - observed
        if past < PREHEAT_UNDERWAY_F:
            return None
        for step in steps:
            minutes = (step[0] - now).total_seconds() / 60.0
            if step[1] == mode and 0 < minutes <= PREHEAT_MAX_LEAD_MIN:
                return step
        return None

    def _preheat_running(
        self,
        step: tuple[datetime, str, float],
        observed: float,
        hvac_on: bool,
        active_mode: str,
    ) -> str | None:
        """``"heat"`` or ``"cool"`` while the early start is running, else None."""
        _when, mode, target = step
        on = hvac_on and active_mode == mode
        if mode == "heat":
            return "heat" if self._should_heat(observed, target, currently_on=on) else None
        return "cool" if self._should_cool(observed, target, currently_on=on) else None

    # ── Stateful thermostat ────────────────────────────────────────

    def _thermostat_step(
        self,
        entry: ScheduleEntry,
        indoor_temp: float,
        hvac_on: bool,
        previous_mode: str,
    ) -> tuple[str, float, bool]:
        """Decide (mode, target, running) for one step of a stateful thermostat.

        Handles both single-setpoint entries and dual-setpoint (heat_cool)
        entries.  ``previous_mode`` carries the latched side across steps so a
        dual-setpoint thermostat does not flip sides mid-cycle.
        """
        low = entry.target_temp_low
        high = entry.target_temp_high

        if low is not None and high is not None:
            # Dual setpoint: whichever side is latched keeps its own hysteresis
            # until it releases, then the other side may pick up.
            if hvac_on and previous_mode == "heat":
                if self._should_heat(indoor_temp, low, currently_on=True):
                    return "heat", low, True
            elif hvac_on and previous_mode == "cool":
                if self._should_cool(indoor_temp, high, currently_on=True):
                    return "cool", high, True

            if self._should_heat(indoor_temp, low, currently_on=False):
                return "heat", low, True
            if self._should_cool(indoor_temp, high, currently_on=False):
                return "cool", high, True
            return "off", indoor_temp, False

        target = entry.target_temp
        if entry.mode == "cool":
            running = self._should_cool(indoor_temp, target, currently_on=hvac_on and previous_mode == "cool")
            return "cool", target, running
        if entry.mode == "heat":
            running = self._should_heat(indoor_temp, target, currently_on=hvac_on and previous_mode == "heat")
            return "heat", target, running
        return "off", target, False

    def _should_cool(
        self,
        indoor_temp: float,
        target_temp: float,
        currently_on: bool = False,
    ) -> bool:
        """Stateful cooling thermostat decision.

        Uses the differential (hysteresis) to prevent short-cycling:
        - Turn ON when indoor temp exceeds target + differential/2
        - Turn OFF when indoor temp drops below target - differential/2

        ``currently_on`` carries the compressor state from the previous step.
        Called without it, this answers "would a resting thermostat start?",
        which is the conservative reading and matches the historical
        stateless behavior.
        """
        half = max(self._house.cool_differential, MIN_DIFFERENTIAL_F) / 2
        on, off = (half if v is None else float(v) for v in getattr(self, "_cool_band", None) or (None, None))
        return indoor_temp > (target_temp - off if currently_on else target_temp + on - self._slack)

    def _should_heat(
        self,
        indoor_temp: float,
        target_temp: float,
        currently_on: bool = False,
    ) -> bool:
        """Stateful heating thermostat decision (mirror of _should_cool)."""
        band = getattr(self, "_heat_band", None)
        if band is not None:
            return indoor_temp < target_temp + (band[1] if currently_on else self._slack - band[0])
        diff = max(self._house.heat_differential, MIN_DIFFERENTIAL_F)
        if currently_on:
            return indoor_temp < target_temp + diff / 2
        return indoor_temp < target_temp - diff / 2 + self._slack

    def _aux_engaged(
        self,
        outdoor_temp: float,
        indoor_temp: float,
        target_temp: float,
    ) -> bool:
        """Whether electric strip heat would be staged in for this step.

        Real thermostats stage aux on droop: the compressor is running but the
        house is still meaningfully below target.  That only happens near or
        below the heat balance point, where compressor capacity has collapsed.
        Modeling it matters because displacing aux runtime is the one heating
        lever with a large, real energy payoff.
        """
        bp = self._house.heat_balance_point
        if bp is None:
            bp = 25.0
        if outdoor_temp > bp + AUX_BALANCE_MARGIN_F:
            return False
        return indoor_temp < target_temp - AUX_DROOP_F

    @staticmethod
    def _aux_runtime_engaged(
        rule: dict,
        outdoor_temp: float,
        indoor_temp: float,
        target_temp: float,
        heat_run_minutes: float,
        on: bool = False,
        release: float | None = None,
        step_minutes: float | None = None,
        again_gap: float | None = None,
    ) -> bool:
        """Runtime staging (``model.aux_rule``), as an Ecobee stages strips.

        ``outdoor_temp`` is the thermostat's own outdoor reading.
        ``heat_run_minutes`` is how long the compressor had been heating
        without a break before this step, and ``on`` whether the strips were
        running in the step before. With ``step_minutes`` the thermostat asks
        once: in the step its count (``heat_run_minutes``, then from whatever
        last restarted it) reaches the runtime, and not again after it.
        """
        lockout = rule.get("lockout_f")
        runtime = rule.get("runtime_min")
        if lockout is None or runtime is None:
            return False
        short = target_temp - indoor_temp
        if outdoor_temp > lockout or short <= 0:
            return False
        start_gap = float(rule.get("start_gap_f") or 0.0)
        if on:
            # Once on, strips stay until the call for heat ends, unless this
            # thermostat is seen to stage back down (``release``).
            return True if release is None else short > release
        waited = heat_run_minutes >= runtime - 1e-9
        if step_minutes is not None:
            waited = waited and heat_run_minutes < runtime + step_minutes - 1e-9
        elif again_gap is not None and heat_run_minutes >= runtime + STEP_AFTER_MARK_MIN:
            # Cold enough that it asks again: by now for less than at the mark.
            start_gap = min(start_gap, again_gap)
        if waited and short >= start_gap - 1e-9:
            return True
        # A big enough gap to the setpoint brings strips in at once.
        gap = rule.get("gap_f")
        return gap is not None and short >= gap

    def _aux_only_delta(self, outdoor_temp: float, indoor_temp: float, solar_cond: str | None) -> float:
        """Net rate with the strips heating and the compressor off."""
        own = getattr(self._house, "aux_only_delta", None)
        if own is not None:
            return own(outdoor_temp, indoor_temp)
        strips = self._house.aux_heating_delta(outdoor_temp, indoor_temp) - self._house.heating_delta(
            outdoor_temp, indoor_temp
        )
        return self._house.passive_drift(outdoor_temp, indoor_temp, solar_condition=solar_cond) + strips

    @staticmethod
    def _frost_adjust(frost: dict | None, outdoor_temp: float, humidity: float | None) -> float:
        """F per hour to add to the compressor's heating rate for frost on the coil."""
        if frost is None or humidity is None:
            return 0.0
        if not (frost["lo"] <= outdoor_temp < frost["hi"]):
            return 0.0
        return float(frost["wet_f"] if humidity >= frost["rh"] else frost["dry_f"])

    @staticmethod
    def _humidity_at(time: datetime, forecast: list[ForecastPoint]) -> float | None:
        """Outdoor relative humidity from the nearest forecast point, None if unknown."""
        if not forecast:
            return None
        nearest = min(forecast, key=lambda p: abs((p.time - time).total_seconds()))
        return nearest.humidity

    def _interpolate_forecast(self, time: datetime, forecast: list[ForecastPoint]) -> float:
        """Get outdoor temp at a given time by interpolating the forecast."""
        if not forecast:
            return 70.0  # fallback

        # Before first point
        if time <= forecast[0].time:
            return forecast[0].outdoor_temp

        # After last point
        if time >= forecast[-1].time:
            return forecast[-1].outdoor_temp

        # Find surrounding points and interpolate
        for i in range(len(forecast) - 1):
            if forecast[i].time <= time <= forecast[i + 1].time:
                span = (forecast[i + 1].time - forecast[i].time).total_seconds()
                if span == 0:
                    return forecast[i].outdoor_temp
                frac = (time - forecast[i].time).total_seconds() / span
                return forecast[i].outdoor_temp + frac * (forecast[i + 1].outdoor_temp - forecast[i].outdoor_temp)

        return forecast[-1].outdoor_temp

    def _get_schedule_entry(self, time: datetime, schedule: list[ScheduleEntry]) -> ScheduleEntry | None:
        """Find the schedule entry covering the given time."""
        for entry in schedule:
            if entry.start_time <= time < entry.end_time:
                return entry
        # Check if time equals the last entry's end_time
        if schedule and time == schedule[-1].end_time:
            return schedule[-1]
        return None

    @staticmethod
    def _interpolate_solar_condition(
        time: datetime,
        forecast: list[ForecastPoint],
    ) -> str | None:
        """Determine solar condition from the nearest forecast point's cloud cover.

        Uses the profiler's forecast classification: cloud_cover < 0.3 = sunny,
        > 0.7 = cloudy, night if sun_elevation <= 0.  Returns None if no data.
        """
        if not forecast:
            return None

        # Find the closest forecast point
        closest = min(forecast, key=lambda pt: abs((pt.time - time).total_seconds()))
        if abs((closest.time - time).total_seconds()) > 7200:
            return None  # too far from any forecast point

        sun_elev = closest.sun_elevation
        if sun_elev is not None and sun_elev <= 0:
            return "night"

        cloud = closest.cloud_cover
        if cloud is not None:
            if cloud < 0.3:
                return "sunny"
            return "cloudy"

        return None

    # ── Convenience methods ────────────────────────────────────────

    def simulate_constant_setpoint(
        self,
        initial_indoor_temp: float,
        forecast: list[ForecastPoint],
        setpoint: float,
        mode: str,
        dt_minutes: float = 5.0,
    ) -> list[SimulationPoint]:
        """Simulate with a single constant setpoint (baseline behavior)."""
        if not forecast:
            return []

        schedule = [
            ScheduleEntry(
                start_time=forecast[0].time,
                end_time=forecast[-1].time,
                target_temp=setpoint,
                mode=mode,
                reason="Constant setpoint (baseline)",
            )
        ]
        return self.simulate(initial_indoor_temp, forecast, schedule, dt_minutes)

    def total_runtime(self, simulation: list[SimulationPoint]) -> float:
        """Total HVAC runtime in minutes from a simulation result."""
        if not simulation:
            return 0.0
        return simulation[-1].cumulative_runtime_minutes

    def total_aux_runtime(self, simulation: list[SimulationPoint]) -> float:
        """Total auxiliary strip-heat runtime in minutes."""
        if not simulation:
            return 0.0
        return simulation[-1].cumulative_aux_minutes

    def total_energy_kwh(self, simulation: list[SimulationPoint]) -> float:
        """Total electrical energy for a simulated plan, in kWh.

        This is the currency every plan comparison uses.  Ratios of °F/hr
        deltas are never allowed to decide anything on their own -- see the
        gross-vs-net decomposition in PerformanceModel.gross_hvac_rate.
        """
        if len(simulation) < 2:
            return 0.0

        dt_hours = (simulation[1].time - simulation[0].time).total_seconds() / 3600.0
        if dt_hours <= 0:
            return 0.0

        total = 0.0
        for point in simulation:
            if not point.hvac_running:
                continue
            watts = self.model.hvac_power_watts(
                point.hvac_mode or "cool",
                point.outdoor_temp,
                aux_active=point.aux_running,
            )
            total += watts * dt_hours / 1000.0
        return total

    def comfort_violations(
        self,
        simulation: list[SimulationPoint],
        comfort_min: float,
        comfort_max: float,
        tolerance: float | None = None,
    ) -> int:
        """Count time steps meaningfully outside the comfort bounds.

        A thermostat holding a band edge necessarily overshoots it by half the
        differential every cycle; that is normal hardware behavior, not a
        planning failure.  Counting those steps as violations flags every
        schedule that uses the band, which is every useful schedule.  So the
        bounds are widened by ``tolerance`` (default: the larger configured
        differential) before counting.
        """
        if tolerance is None:
            tolerance = self.violation_tolerance()

        lo = comfort_min - tolerance
        hi = comfort_max + tolerance

        count = 0
        for point in simulation:
            if point.indoor_temp < lo or point.indoor_temp > hi:
                count += 1
        return count

    def violation_tolerance(self) -> float:
        """Excursion beyond the comfort band that counts as normal cycling."""
        return max(
            self.model.cool_differential,
            self.model.heat_differential,
            MIN_DIFFERENTIAL_F,
        )

    def comfort_excursion_degree_minutes(
        self,
        simulation: list[SimulationPoint],
        comfort_min: float,
        comfort_max: float,
        tolerance: float | None = None,
    ) -> float:
        """Severity of comfort excursions, in degree-minutes beyond tolerance.

        A graded measure so plan candidates can be ranked by how badly they
        miss, not merely whether they miss.  Returns 0.0 for a plan that stays
        within the tolerated band.
        """
        if len(simulation) < 2:
            return 0.0
        if tolerance is None:
            tolerance = self.violation_tolerance()

        dt_minutes = (simulation[1].time - simulation[0].time).total_seconds() / 60.0
        if dt_minutes <= 0:
            return 0.0

        lo = comfort_min - tolerance
        hi = comfort_max + tolerance

        total = 0.0
        for point in simulation:
            if point.indoor_temp > hi:
                total += (point.indoor_temp - hi) * dt_minutes
            elif point.indoor_temp < lo:
                total += (lo - point.indoor_temp) * dt_minutes
        return total
