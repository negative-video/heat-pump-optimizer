"""Shared data structures for the heat pump optimizer."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import Enum


class IndoorWeightingMode(str, Enum):
    """How indoor sensors are weighted based on room occupancy."""

    EQUAL = "equal"  # All sensors averaged equally (default, current behavior)
    OCCUPIED_ONLY = "occupied_only"  # Only occupied rooms contribute
    WEIGHTED = "weighted"  # Occupied rooms get higher weight


@dataclass
class AreaSensorGroup:
    """A room/area with its associated sensors and occupancy state."""

    area_id: str
    area_name: str
    temp_entities: list[str] = field(default_factory=list)
    humidity_entities: list[str] = field(default_factory=list)
    motion_entities: list[str] = field(default_factory=list)
    occupied: bool = False
    last_motion: datetime | None = None
    current_temp: float | None = None
    current_humidity: float | None = None
    current_apparent_temp: float | None = None


@dataclass
class EntitySuggestion:
    """A discovered HA entity with confidence ranking for auto-population."""

    entity_id: str
    friendly_name: str
    confidence: str  # "high" | "medium" | "low"
    reason: str  # e.g., "Same device as thermostat", "Name contains 'outdoor'"


@dataclass
class ForecastPoint:
    """A single point in a weather forecast timeline."""

    time: datetime
    outdoor_temp: float
    carbon_intensity: float | None = None
    electricity_rate: float | None = None
    wind_speed_mph: float | None = None
    humidity: float | None = None  # relative humidity 0-100
    cloud_cover: float | None = None  # 0-1 fraction
    solar_irradiance_w_m2: float | None = None  # direct measurement in W/m²
    sun_elevation: float | None = None  # degrees above horizon
    pressure_hpa: float | None = None  # atmospheric pressure in hPa
    weather_condition: str | None = None  # HA weather condition string (e.g., "rainy")
    precipitation: bool = False  # derived: True if rainy/snowy/etc.
    # Per-hour comfort bounds (set by strategic controller from occupancy timeline)
    comfort_min: float | None = None  # °F, None = use global comfort range
    comfort_max: float | None = None  # °F, None = use global comfort range
    # Heat setpoint for this hour when it is deliberately above comfort_min:
    # a morning recovery in progress, where the occupant is promised the
    # daytime floor at a later time and the thermostat is already heading
    # there. None = the setpoint is the comfort floor, as usual.
    heat_target: float | None = None

    @property
    def effective_outdoor_temp(self) -> float:
        """Outdoor temp adjusted for wind chill (heating) or wet-bulb (cooling).

        Wind chill: wind increases apparent cold, making heat pump work harder.
        Uses simplified NWS wind chill formula for temps below 50°F.
        Wet-bulb: high humidity reduces evaporative cooling efficiency.
        """
        temp = self.outdoor_temp

        # Wind chill correction for heating scenarios (cold temps)
        if self.wind_speed_mph is not None and temp < 50.0 and self.wind_speed_mph > 3.0:
            # NWS wind chill formula (simplified for °F and mph)
            wc = (
                35.74
                + 0.6215 * temp
                - 35.75 * (self.wind_speed_mph**0.16)
                + 0.4275 * temp * (self.wind_speed_mph**0.16)
            )
            return min(temp, wc)  # wind chill only makes it feel colder

        return temp


HOUR = timedelta(hours=1)


def hour_in_progress(forecast: list[ForecastPoint], now: datetime) -> ForecastPoint | None:
    """The point for the hour ``now`` falls in.

    Not the nearest one: from half past, that is the next hour's.
    """
    return next((pt for pt in forecast if pt.time <= now < pt.time + HOUR), None)


def cover_current_hour(forecast: list[ForecastPoint], now: datetime) -> list[ForecastPoint]:
    """An hourly forecast with the hour in progress in it.

    Some services (Met.no) list hours from the next one on. A plan made from
    that has no entry for now, so nothing is predicted or written until the
    hour turns. The next hour's weather stands in for the missing one.
    """
    if len(forecast) < 2 or forecast[1].time - forecast[0].time > HOUR:
        return forecast
    first = forecast[0]
    if not now < first.time <= now + HOUR:
        return forecast
    return [replace(first, time=first.time - HOUR), *forecast]


@dataclass
class OccupancyForecastPoint:
    """Predicted occupancy for a time window (from calendar or reactive sensors)."""

    start_time: datetime
    end_time: datetime
    mode: str  # "home", "away", "vacation"
    source: str  # "calendar", "reactive", "forced"
    confidence: float = 1.0  # 1.0 for calendar events, lower for inferred


@dataclass
class PreconditionPlan:
    """Result of the pre-conditioning planner."""

    start_time: datetime
    arrival_time: datetime
    estimated_runtime_minutes: float
    estimated_energy_kwh: float
    estimated_cost: float | None  # None if no rate data
    temperature_gap: float  # degrees F to recover
    should_start_now: bool = False  # True when departure detected and HVAC must start
    arrival_source: str = "calendar"  # "calendar" or "travel_sensor"


@dataclass
class ScheduleEntry:
    """A time window with a target temperature and HVAC mode.

    ``target_temp`` is the single-setpoint target the tactical layer and the
    thermostat writer use.  On shoulder days the planner also fills in
    ``target_temp_low``/``target_temp_high`` so a heat_cool thermostat can
    arbitrate between a heat floor and a cool ceiling itself, instead of the
    integration whipsawing a single setpoint between the two representations.
    """

    start_time: datetime
    end_time: datetime
    target_temp: float
    mode: str  # "cool", "heat", "off"
    reason: str = ""
    # Dual setpoint pair (both set, or both None)
    target_temp_low: float | None = None  # heat floor
    target_temp_high: float | None = None  # cool ceiling

    @property
    def is_dual_setpoint(self) -> bool:
        """Whether this entry carries a heat floor / cool ceiling pair."""
        return self.target_temp_low is not None and self.target_temp_high is not None


@dataclass
class SimulationPoint:
    """A single point in a thermal simulation timeline."""

    time: datetime
    indoor_temp: float
    outdoor_temp: float
    hvac_running: bool
    cumulative_runtime_minutes: float
    hvac_mode: str = "off"  # which side ran this step: "cool", "heat", "off"
    aux_running: bool = False  # electric strip heat staged in
    cumulative_aux_minutes: float = 0.0
    # The house temperature (H) behind indoor_temp, which is H plus the
    # thermostat offset at this time (engine/indoor_signal.py). Equal to
    # indoor_temp when the simulation has no offset.
    house_temp: float | None = None


@dataclass
class OptimizedSchedule:
    """Result of the optimizer: a schedule with savings estimate."""

    entries: list[ScheduleEntry]
    baseline_runtime_minutes: float
    optimized_runtime_minutes: float
    savings_pct: float
    comfort_violations: int = 0  # should be 0
    simulation: list[SimulationPoint] = field(default_factory=list)
    # How badly the plan leaves the comfort band, in degree-minutes beyond the
    # tolerated hysteresis excursion.  0.0 means the plan never really misses.
    comfort_excursion_degree_minutes: float = 0.0
    # Which candidate the planner shipped, e.g. "flat" or "pre-cool 4h @ 2.0F".
    plan_label: str = "flat"
    # True when entries carry a heat floor / cool ceiling pair (shoulder days).
    dual_setpoint: bool = False
    # Energy estimates for the flat baseline and the shipped plan
    baseline_kwh: float | None = None
    optimized_kwh: float | None = None
    # The same two priced hour by hour, when the price changes through the
    # horizon. A plan that moves runtime to cheaper hours uses more kWh and
    # costs less, so ``savings_pct`` (energy) can be negative while these
    # show the saving.
    baseline_cost: float | None = None
    optimized_cost: float | None = None
    # What the planner weighed and what its choice would do hour by hour
    # (PlanResult.summary()). ``simulation`` is replaced by the thermostat's
    # own schedule when the optimizer is not in control; this is not.
    planner: dict | None = None


@dataclass
class HourScore:
    """Efficiency score for a single hour in the forecast."""

    hour: datetime
    outdoor_temp: float
    efficiency_score: float  # lower = better time to run HVAC


@dataclass
class ApplianceConfig:
    """Configuration for a single auxiliary appliance that impacts the thermal envelope."""

    id: str  # unique slug, e.g. "hpwh_garage"
    name: str  # user-friendly name, e.g. "Heat Pump Water Heater"
    state_entity: str  # entity_id to read state from (binary_sensor, water_heater, switch, sensor)
    active_states: list[str]  # states meaning "running", e.g. ["on"] or ["Compressor Running"]
    thermal_impact_btu: float  # BTU/hr when active (negative = cooling, e.g. -4000 for HPWH)
    thermal_factor: float | None = None  # BTU per watt; None = use static thermal_impact_btu
    power_entity: str | None = None  # optional: sensor reporting W/kW (real-time power)
    estimated_watts: float | None = None  # fallback power draw when active (e.g. 500W for HPWH)
    humidity_impact: float | None = None  # %RH/hr (negative = dehumidify)
    controllable: bool = False  # Phase 2: whether optimizer can schedule this appliance
    control_entity: str | None = None  # Phase 2: entity for on/off control


@dataclass
class ApplianceState:
    """Runtime state of a single auxiliary appliance."""

    config: ApplianceConfig
    is_active: bool = False
    current_power_watts: float | None = None


@dataclass
class ValidationReport:
    """Results from validating model predictions against observed data."""

    n_samples: int
    mean_absolute_error: float  # degrees F
    r_squared: float
    mode: str  # "cool", "heat", "resist"
    details: list[dict] = field(default_factory=list)


@dataclass
class DayAnalysis:
    """Analysis of a single day's optimization potential."""

    date: str
    mode: str
    actual_runtime_minutes: float
    optimized_runtime_minutes: float
    savings_pct: float
    peak_outdoor_temp: float
    min_outdoor_temp: float
    hourly_scores: list[HourScore] = field(default_factory=list)
    baseline_simulation: list[SimulationPoint] = field(default_factory=list)
    optimized_simulation: list[SimulationPoint] = field(default_factory=list)
