"""Sensor entities for the Heat Pump Optimizer."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfEnergy, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import HeatPumpOptimizerCoordinator
from .sensor_base import (
    OptimizerBaseSensor,
    _DailyResetMixin,
    _TemperatureDeltaMixin,
)

_LOGGER = logging.getLogger(__name__)


class _RateMixin(_TemperatureDeltaMixin):
    """A rate of temperature change per hour, in the user's unit."""

    @property
    def native_unit_of_measurement(self) -> str:
        return f"{super().native_unit_of_measurement}/h"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensor entities from a config entry."""
    coordinator: HeatPumpOptimizerCoordinator = entry.runtime_data

    hub = coordinator.sensor_hub
    has_rate = bool(getattr(coordinator, "_rate_entity_id", None) or getattr(coordinator, "_flat_rate", None))
    climate = hass.states.get(coordinator.climate_entity_id) if hasattr(hass, "states") else None
    has_humidity = bool(hub._indoor_humidity_entities) or (
        climate is not None and climate.attributes.get("current_humidity") is not None
    )
    has_aux = getattr(coordinator, "_aux_heat_type", "unknown") in ("electric_strip", "unknown")

    # The everyday set: what a dashboard or an automation wants.
    entities = [
        StatusSensor(coordinator, entry),
        TargetSetpointSensor(coordinator, entry),
        NextActionSensor(coordinator, entry),
        IndoorTempSourceSensor(coordinator, entry),
        HvacEnergyCumulativeSensor(coordinator, entry),
        HvacPowerSensor(coordinator, entry),
        CompressorEnergySensor(coordinator, entry),
        TwinPlanEffect30dSensor(coordinator, entry),
        CostOfADegreeSensor(coordinator, entry),
        LearningProgressSensor(coordinator, entry),
    ]
    if has_humidity:
        entities.append(ApparentTemperatureSensor(coordinator, entry))
    if has_rate:
        entities.append(DegreeCostSensor(coordinator, entry))

    # Diagnostics, for power users.
    entities += [
        PredictedTempSensor(coordinator, entry),
        PredictionErrorSensor(coordinator, entry),
        ModelAccuracySensor(coordinator, entry),
        ThermalTimeConstantSensor(coordinator, entry),
        EffectiveCoolingCapacitySensor(coordinator, entry),
        EffectiveHeatingCapacitySensor(coordinator, entry),
        ScheduleSensor(coordinator, entry),
        OutdoorTempSourceSensor(coordinator, entry),
        MeterCheck30dSensor(coordinator, entry),
        EnergyBaselineStatusSensor(coordinator, entry),
        ABTrialSensor(coordinator, entry),
        TwinAccuracySensor(coordinator, entry),
        TwinReferenceSavings30dSensor(coordinator, entry),
        OptimizerSavingsTotalSensor(coordinator, entry),
        HvacEnergyTodaySensor(coordinator, entry),
        ProfilerStatusSensor(coordinator, entry),
    ]
    # Only for what is configured.
    if getattr(coordinator, "_power_entity_id", None):
        entities.append(NetHvacPowerSensor(coordinator, entry))
    if hub._indoor_temp_entities:
        entities.append(ThermostatOffsetSensor(coordinator, entry))
    if getattr(coordinator, "calendar_occupancy", None) is not None:
        entities += [OccupancyForecastSensor(coordinator, entry), PreconditioningStatusSensor(coordinator, entry)]
    if getattr(coordinator, "area_manager", None) is not None:
        entities.append(OccupiedRoomsSensor(coordinator, entry))
    if getattr(getattr(coordinator, "appliance_manager", None), "_configs", None):
        entities += [ApplianceThermalLoadSensor(coordinator, entry), ActiveAppliancesSensor(coordinator, entry)]
    if has_aux:
        entities += [
            AuxHeatThresholdSensor(coordinator, entry),
            AuxHeatKwhTodaySensor(coordinator, entry),
            StripEnergySensor(coordinator, entry),
        ]
    # Entities of a feature that has been turned off, which would stay behind
    # as permanently unavailable. Only where the options alone decide.
    turned_off = []
    if getattr(coordinator, "area_manager", None) is None:
        turned_off.append("occupied_rooms")
    if getattr(coordinator, "calendar_occupancy", None) is None:
        turned_off += ["occupancy_forecast", "preconditioning_status"]
    _remove_obsolete_entities(hass, entry, turned_off)
    async_add_entities(entities)


# Sensors that no longer exist. Their registry entries would otherwise linger
# as permanently unavailable entities after an upgrade.
#
# - cooling_capacity / heating_capacity / envelope_r_value / thermal_mass_temp
#   were states of the removed thermal estimator.
# - effective_*_capacity were republished in F/h under the same unique_id
#   after reporting BTU/hr; a unit change on an existing statistic makes the
#   recorder raise a repair, so they are now effective_*_rate.
# - The four heat-flow components were itemised estimator states. Nothing
#   has produced them since, so they could only ever read "unknown".
OBSOLETE_SENSOR_KEYS = (
    "cooling_capacity",
    "heating_capacity",
    "envelope_r_value",
    "thermal_mass_temp",
    "effective_cooling_capacity",
    "effective_heating_capacity",
    "weather_heat_transfer",
    "solar_heat_gain",
    "occupancy_heat_gain",
    "boundary_zone_heat_transfer",
    # Went with the blend modes; Thermostat Offset reports the difference now.
    "cross_sensor_spread",
    # The simulated comparison house ("counterfactual") and its breakdown, the
    # baseline capture and the accuracy tier: the twin is the savings story
    # now. The old lifetime totals counted a different thing (the measured
    # regression) and are replaced by Optimizer Savings Total.
    "savings_kwh_today",
    "savings_cost_today",
    "savings_co2_today",
    "baseline_kwh_today",
    "worst_case_kwh_today",
    "runtime_savings_today",
    "cop_savings_today",
    "rate_savings_today",
    "carbon_shift_savings_today",
    "baseline_avg_cop",
    "optimized_avg_cop",
    "cop_improvement_pct",
    "comfort_hours_gained",
    "baseline_comfort_violations",
    "baseline_avg_indoor_temp",
    "baseline_confidence",
    "savings_accuracy_tier",
    "avoided_aux_heat_kwh_today",
    "savings_kwh_cumulative",
    "savings_cost_cumulative",
    "savings_co2_cumulative",
    # Folded into other entities: phase into Status, projected savings into
    # Next Change, model confidence into Learning Progress, thermal mass into
    # Thermal Time Constant. The house thermal load sum was a constant times
    # a slope; the occupancy-weighted average only feeds Feels-Like now; the
    # measured savings moved to the Meter Check under a measurement state class.
    "current_phase",
    "estimated_savings",
    "model_confidence",
    "thermal_mass",
    "house_thermal_load",
    "weighted_indoor_temp",
    "measured_savings_today",
    "measured_savings_30d",
)


def _round_or_none(value: Any, digits: int) -> float | None:
    """A rounded number, or None for anything that is not one."""
    try:
        return None if value is None else round(float(value), digits)
    except (TypeError, ValueError):
        return None


def _remove_obsolete_entities(hass: HomeAssistant, entry: ConfigEntry, turned_off: list[str]) -> None:
    """Drop registry entries for sensors this version or this configuration no longer provides."""
    try:
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(hass)
        for key in (*OBSOLETE_SENSOR_KEYS, *turned_off):
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{key}")
            if entity_id:
                registry.async_remove(entity_id)
    except Exception:  # noqa: BLE001 - cleanup must never block setup
        _LOGGER.warning("Obsolete entity cleanup skipped", exc_info=True)


class TargetSetpointSensor(OptimizerBaseSensor):
    """The setpoint the house is held to now: the thermostat's own with control off, else the plan's."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "target_setpoint", "Target Setpoint")
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:thermostat"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("target_setpoint")


class NextActionSensor(OptimizerBaseSensor):
    """The next setpoint change, in words."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "next_action", "Next Change")
        self._attr_icon = "mdi:clock-outline"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("next_action")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        start = data.get("next_start") or {}
        return {
            # When heating or cooling starts next. All None while it runs, or with no start in sight.
            "next_start_mode": start.get("mode"),
            "next_start_earliest": start.get("earliest"),
            "next_start_likely": start.get("likely"),
            "next_start_latest": start.get("latest"),
            "plan": data.get("plan_label"),
            # The plan's runtime against holding the comfort-band edge.
            "projected_savings_pct": data.get("savings_pct"),
            # Set only when the price changes through the day: what the plan
            # costs against holding the comfort-band edge.
            "projected_cost": _round_or_none(data.get("plan_cost"), 2),
            "projected_flat_cost": _round_or_none(data.get("plan_flat_cost"), 2),
            "forecast_basis": data.get("forecast_basis"),
        }


class PredictedTempSensor(OptimizerBaseSensor):
    """Model's predicted indoor temperature right now."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "predicted_indoor_temp", "Predicted Indoor Temp")
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:home-thermometer"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("predicted_indoor_temp")


class PredictionErrorSensor(_TemperatureDeltaMixin, OptimizerBaseSensor):
    """Difference between actual and predicted indoor temp (noisy: disabled by default)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "prediction_error", "Prediction Error")
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:chart-line-variant"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self._delta(self.coordinator.data.get("prediction_error"))


class ModelAccuracySensor(_TemperatureDeltaMixin, OptimizerBaseSensor):
    """Rolling mean absolute error of model predictions."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "model_accuracy", "Model Accuracy (MAE)")
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:bullseye-arrow"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self._delta(self.coordinator.data.get("model_accuracy_mae"))

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        attrs = {}
        bias = self.coordinator.data.get("model_bias")
        if bias is not None:
            attrs["model_bias"] = round(self._delta(bias), 2)
        age = self.coordinator.data.get("forecast_age_minutes")
        if age is not None:
            attrs["forecast_age_minutes"] = age
        solar = self.coordinator.data.get("solar_coefficient")
        if solar is not None:
            attrs["solar_coefficient"] = solar
        return attrs


# ── Measured thermal characterisation sensors ───────────────────────


class ThermalTimeConstantSensor(OptimizerBaseSensor):
    """How long the house holds a temperature offset, in hours.

    The reciprocal of the measured passive-drift slope. This is the number
    that actually decides whether pre-conditioning can work: coolth stored
    overnight has to survive until the afternoon peak, and on a house with a
    short time constant it does not.

    Replaces the EKF's Envelope R-Value and Thermal Mass Temp entities, which
    reported states that were never separately identifiable.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "thermal_time_constant", "Thermal Time Constant")
        self._attr_native_unit_of_measurement = "h"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:timer-sand"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("thermal_time_constant_hours")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        data = self.coordinator.data
        return {
            "drift_slope_per_hour": data.get("thermal_drift_slope"),
            "envelope_loss_btu_per_hour_f": data.get("thermal_envelope_loss"),
            "passive_observations": data.get("thermal_observations"),
            "source": data.get("thermal_source"),
            # Seeded from floor area, not learned.
            "thermal_mass_btu_per_f": data.get("thermal_mass_btu_per_f"),
            "model": "single-node approximation from measured passive drift",
        }


class EffectiveCoolingCapacitySensor(_RateMixin, OptimizerBaseSensor):
    """Cooling capacity adjusted for current outdoor temperature."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(
            coordinator,
            entry,
            "effective_cooling_rate",
            "Effective Cooling Rate",
        )
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:snowflake-thermometer"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self._delta(self.coordinator.data.get("effective_cooling_capacity"))


class EffectiveHeatingCapacitySensor(_RateMixin, OptimizerBaseSensor):
    """Heating capacity adjusted for current outdoor temperature."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(
            coordinator,
            entry,
            "effective_heating_rate",
            "Effective Heating Rate",
        )
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:fire-alert"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self._delta(self.coordinator.data.get("effective_heating_capacity"))


class ScheduleSensor(OptimizerBaseSensor):
    # Big lists change every cycle: kept out of the recorder, and the entity
    # is off by default (the panel reads the plan over its websocket).
    _attr_entity_registry_enabled_default = False
    _unrecorded_attributes = frozenset({"entries", "forecast", "weather_forecast", "morning_recovery"})

    """Current schedule entry count, with full schedule as attributes."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "schedule", "Optimization Schedule")
        self._attr_icon = "mdi:calendar-clock"

    @property
    def native_value(self) -> int | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("schedule_entries")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        attrs = {}
        # Cap schedule/forecast entries to stay under HA's 16 KB attribute limit.
        # Full data remains available via coordinator.data for the sidebar panel.
        detail = self.coordinator.data.get("schedule_detail")
        if detail:
            attrs["entries"] = detail[:24]
        forecast = self.coordinator.data.get("forecast_detail")
        if forecast:
            attrs["forecast"] = forecast[:24]
            attrs["forecast_basis"] = self.coordinator.data.get("forecast_basis", "plan")
        # Always include weather forecast — panel needs it for the weather chart
        weather = self.coordinator.data.get("weather_forecast")
        if weather:
            attrs["weather_forecast"] = weather[:24]
        recovery = self.coordinator.data.get("morning_recovery")
        if recovery:
            attrs["morning_recovery"] = recovery
        attrs["mode"] = self.coordinator.data.get("mode")
        attrs["last_optimization"] = self.coordinator.data.get("last_optimization")
        attrs["savings_pct"] = self.coordinator.data.get("savings_pct")
        attrs["baseline_runtime"] = self.coordinator.data.get("baseline_runtime")
        attrs["optimized_runtime"] = self.coordinator.data.get("optimized_runtime")
        return attrs


# ── SensorHub diagnostic sensors ────────────────────────────────────


class OutdoorTempSourceSensor(OptimizerBaseSensor):
    _unrecorded_attributes = frozenset({"entities", "source_health_sources"})

    """Outdoor temperature currently used by the optimizer, with source info."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "outdoor_temp_source", "Outdoor Temp Source")
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:thermometer"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        info = self.coordinator.data.get("outdoor_temp_info", {})
        return info.get("value")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        info = self.coordinator.data.get("outdoor_temp_info", {})
        attrs = {
            "source": info.get("source", "unknown"),
            "stale": info.get("stale", False),
            "entity_count": info.get("entity_count", 0),
            "entities": info.get("entities", []),
        }
        # Environment context for panel
        rate = self.coordinator.data.get("electricity_rate")
        if rate is not None:
            attrs["electricity_rate"] = round(rate, 4)
        co2 = self.coordinator.data.get("co2_intensity")
        if co2 is not None:
            attrs["co2_intensity"] = round(co2, 0)
        wind = self.coordinator.data.get("wind_speed_mph")
        if wind is not None:
            attrs["wind_speed_mph"] = round(wind, 1)
        solar = self.coordinator.data.get("solar_irradiance")
        if solar is not None:
            attrs["solar_irradiance"] = round(solar, 0)
        health = self.coordinator.data.get("source_health")
        if health is not None:
            attrs["source_health_status"] = health.get("status", "unknown")
            attrs["source_health_healthy"] = health.get("healthy", 0)
            attrs["source_health_total"] = health.get("total", 0)
            attrs["source_health_sources"] = health.get("sources", {})
        return attrs


class IndoorTempSourceSensor(OptimizerBaseSensor):
    """The house temperature on the thermostat's scale (H + b).

    H is the equal-weight average of the room sensors, b the thermostat's
    usual offset from it at this time of day (engine/indoor_signal.py). This
    is the temperature the forecast and the plan are made in. With no room
    sensors it is the thermostat's own reading.
    """

    _unrecorded_attributes = frozenset({"entities", "thermostat_entities"})

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "indoor_temp_source", "Indoor Temperature")
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:home-thermometer"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        info = self.coordinator.data.get("indoor_temp_info") or {}
        value = info.get("model_temperature")
        return value if value is not None else info.get("value")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        info = self.coordinator.data.get("indoor_temp_info") or {}
        return {
            "house_temperature": info.get("house_temperature"),
            "thermostat_temperature": info.get("thermostat_temperature"),
            "thermostat_offset": info.get("thermostat_offset"),
            "room_average": info.get("value"),
            "source": info.get("source", "unknown"),
            "stale": info.get("stale", False),
            "entity_count": info.get("entity_count", 0),
            "entities": info.get("entities", []),
            "thermostat_entities": info.get("thermostat_entities", []),
        }


class NetHvacPowerSensor(OptimizerBaseSensor):
    """Net HVAC power draw after solar offset."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "net_hvac_power", "Net HVAC Power")
        self._attr_device_class = SensorDeviceClass.POWER
        self._attr_native_unit_of_measurement = "W"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:flash"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        # Read gross power from SensorHub, then compute net
        hub = self.coordinator.sensor_hub
        gross = hub.read_power_draw()
        if gross is None:
            return None
        return hub.read_net_power_draw(gross)

    @property
    def extra_state_attributes(self) -> dict:
        hub = self.coordinator.sensor_hub
        gross = hub.read_power_draw()
        solar = hub.read_solar_production()
        net = hub.read_net_power_draw(gross) if gross is not None else None
        return {
            "gross_power_watts": gross,
            "solar_production_watts": solar.value if solar else None,
            "net_power_watts": net,
            "solar_entity": hub._solar_production_entity,
        }


# ── Savings tracking sensors ────────────────────────────────────────


class EnergyBaselineStatusSensor(OptimizerBaseSensor):
    """How the meter check's weather regression was derived."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["none", "profile_seed", "measured"]

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "energy_baseline_status", "Energy Baseline Status")
        self._attr_icon = "mdi:chart-scatter-plot"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        value = self.coordinator.data.get("energy_baseline_source")
        return value if value in self._attr_options else None

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        data = self.coordinator.data
        return {
            "kwh_per_cooling_degree_day": data.get("energy_baseline_kwh_per_cdd"),
            "kwh_per_heating_degree_day": data.get("energy_baseline_kwh_per_hdd"),
            "baseline_days": data.get("energy_baseline_days"),
            "optimized_days": data.get("energy_baseline_optimized_days"),
            "days_until_measured_fit": data.get("energy_baseline_days_remaining"),
            "degree_day_base_f": 65.0,
        }


class ABTrialSensor(OptimizerBaseSensor):
    """Result of the A/B validation trial, in measured kWh per degree-day."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["idle", "running_on", "running_off", "completed"]

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "ab_trial", "A/B Validation Trial")
        self._attr_icon = "mdi:ab-testing"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        trial = self.coordinator.data.get("ab_trial") or {}
        if trial.get("active"):
            phase = self.coordinator.data.get("ab_trial_phase") or "on"
            return "running_off" if phase == "off" else "running_on"
        if trial.get("completed"):
            return "completed"
        return "idle"

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        trial = self.coordinator.data.get("ab_trial") or {}
        return {
            "verdict": trial.get("verdict"),
            "conclusive": trial.get("conclusive"),
            "optimizer_on_kwh_per_degree_day": trial.get("optimizer_on_kwh_per_degree_day"),
            "optimizer_off_kwh_per_degree_day": trial.get("optimizer_off_kwh_per_degree_day"),
            "difference_pct": trial.get("difference_pct"),
            "optimizer_on_days": trial.get("optimizer_on_days"),
            "optimizer_off_days": trial.get("optimizer_off_days"),
            "period_days": trial.get("period_days"),
            "total_days": trial.get("total_days"),
            "start_date": trial.get("start_date"),
        }


class HvacEnergyTodaySensor(_DailyResetMixin, OptimizerBaseSensor):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    """Actual HVAC energy consumed today (kWh).

    Compatible with HA Energy Dashboard. Use HA's utility_meter integration
    to create weekly, monthly, or yearly tracking from this sensor.
    """

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "hvac_energy_today", "HVAC Energy Today")
        self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.TOTAL
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:flash"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("actual_kwh_today")


class HvacEnergyCumulativeSensor(OptimizerBaseSensor):
    """All-time cumulative HVAC energy consumed (kWh).

    Compatible with HA Energy Dashboard. Counts all the time, whatever the
    integration is doing.
    """

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "hvac_energy_cumulative", "HVAC Energy Total")
        self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:flash"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("actual_kwh_cumulative")


class HvacPowerSensor(OptimizerBaseSensor):
    """What the HVAC system is drawing now (W).

    A reading from the power sensor when one is configured. Otherwise an
    estimate: the draw learned from the whole-home meter at the current
    outdoor temperature, or the rated figure until that is learned. Made for
    the Energy dashboard's power field beside HVAC energy.
    """

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "hvac_power", "HVAC Power")
        self._attr_device_class = SensorDeviceClass.POWER
        self._attr_native_unit_of_measurement = "W"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 0
        self._attr_icon = "mdi:flash"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("hvac_power_watts")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        fit = data.get("power_fit")
        if data.get("hvac_power_measured"):
            source = "measured"
        else:
            source = "fitted" if fit else "rated"
        return {
            "source": source,
            "meter": data.get("power_fit_meter"),
            "meter_lag_hours": data.get("power_fit_meter_lag_hours"),
            "meter_error": data.get("power_fit_meter_error"),
            "hours_recorded": data.get("power_fit_hours_recorded"),
            "fit": fit,
        }


class CompressorEnergySensor(OptimizerBaseSensor):
    """All-time heat pump energy without strip heat (kWh), for the Energy dashboard."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "compressor_energy_cumulative", "Heat Pump Energy")
        self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:heat-pump"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("compressor_kwh_cumulative")


class StripEnergySensor(OptimizerBaseSensor):
    """All-time strip heat energy (kWh), for the Energy dashboard."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "strip_energy_cumulative", "Strip Heat Energy")
        self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.TOTAL_INCREASING
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:radiator"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("strip_kwh_cumulative")

    @property
    def extra_state_attributes(self) -> dict:
        """Strip hours the whole-home meter suggests for days no signal covered. Not in the total."""
        data = self.coordinator.data or {}
        return {
            "signal": data.get("aux_signal_source"),
            # Compressor-only supply air the duct probe has learned; strips read 12 F above it.
            "duct_compressor_level_f": data.get("duct_compressor_level_f"),
            "estimated_from_meter_hours": data.get("strip_hours_estimated") or {},
        }


# ── Calendar Occupancy / Pre-conditioning ──────────────────────────


class OccupancyForecastSensor(OptimizerBaseSensor):
    """Predicted occupancy mode from calendar timeline."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "occupancy_forecast", "Occupancy Forecast")
        self._attr_icon = "mdi:calendar-account"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("occupancy_mode")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        transition = self.coordinator.data.get("next_occupancy_transition")
        attrs = {
            "source": self.coordinator.data.get("occupancy_forecast_source", "reactive"),
            "timeline_segments": self.coordinator.data.get("occupancy_timeline_segments", 0),
            "next_transition": transition.get("time") if transition else None,
            "next_transition_type": transition.get("type") if transition else None,
        }
        # Expose occupancy timeline segments for panel rendering
        timeline = self.coordinator.occupancy_timeline
        if timeline:
            attrs["timeline"] = [
                {
                    "start": seg.start_time.isoformat(),
                    "end": seg.end_time.isoformat(),
                    "mode": seg.mode,
                }
                for seg in timeline[:24]
            ]
        return attrs


class PreconditioningStatusSensor(OptimizerBaseSensor):
    """Pre-conditioning plan status and details."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "preconditioning_status", "Pre-conditioning Status")
        self._attr_icon = "mdi:home-clock"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("precondition_status", "not_configured")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        plan = self.coordinator.data.get("precondition_plan")
        if plan is None:
            return {"configured": self.coordinator.data.get("occupancy_forecast_source", "reactive") == "calendar"}
        return {
            "scheduled_start": plan.get("scheduled_start"),
            "arrival_time": plan.get("arrival_time"),
            "arrival_source": plan.get("arrival_source"),
            "estimated_runtime_minutes": plan.get("estimated_runtime_minutes"),
            "estimated_energy_kwh": plan.get("estimated_energy_kwh"),
            "estimated_cost": plan.get("estimated_cost"),
            "temperature_gap": plan.get("temperature_gap"),
        }


class ApparentTemperatureSensor(OptimizerBaseSensor):
    """Indoor apparent (feels-like) temperature adjusted for humidity.

    Uses the NWS heat index formula to show what temperature occupants
    actually perceive, accounting for indoor humidity levels.
    """

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "apparent_temperature", "Apparent Temperature")
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:thermometer-water"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("apparent_temperature")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        return {
            "raw_indoor_temp": self.coordinator.data.get("current_indoor_temp"),
            "indoor_humidity": self.coordinator.data.get("indoor_humidity"),
        }


class OccupiedRoomsSensor(OptimizerBaseSensor):
    """How many rooms are occupied (created with room-aware sensing only)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unrecorded_attributes = frozenset({"rooms"})

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "occupied_rooms", "Occupied Rooms")
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_icon = "mdi:home-account"

    @property
    def native_value(self) -> int | None:
        area_data = (self.coordinator.data or {}).get("area_occupancy")
        if area_data is None:
            return None
        return sum(1 for a in area_data if a.get("occupied"))

    @property
    def extra_state_attributes(self) -> dict:
        area_data = (self.coordinator.data or {}).get("area_occupancy") or []
        return {
            "total_rooms": len(area_data),
            "rooms": [
                {"name": a.get("area_name"), "occupied": a.get("occupied"), "weight": a.get("weight")}
                for a in area_data
            ],
        }


# ── Counterfactual Digital Twin Savings Sensors ────────────────────


# ── Performance Profiler sensors ─────────────────────────────────────


class ProfilerStatusSensor(OptimizerBaseSensor):
    _attr_entity_registry_enabled_default = False

    """Profiler status with confidence, active state, and observation count as attributes."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    # Exclude large chart_data from recorder to avoid database bloat
    _unrecorded_attributes = frozenset({"chart_data"})

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "profiler_status", "Profiler")
        self._attr_icon = "mdi:list-status"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("profiler_status")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        attrs = {}
        conf = self.coordinator.data.get("profiler_confidence")
        if conf is not None:
            attrs["confidence"] = conf
        attrs["active"] = self.coordinator.data.get("profiler_active", False)
        obs = self.coordinator.data.get("profiler_observations")
        if obs is not None:
            attrs["observations"] = obs
        # Per-mode breakdown for panel diagnostics
        mode_detail = self.coordinator.data.get("profiler_mode_detail")
        if mode_detail:
            attrs["mode_detail"] = mode_detail
        # Temperature profile chart data for frontend visualization.
        # Excluded from the recorder via _unrecorded_attributes to avoid
        # ~12KB per write to the database.
        chart_data = self.coordinator.data.get("profiler_chart_data")
        if chart_data:
            attrs["chart_data"] = chart_data
        # Override intelligence for panel diagnostics
        attrs["override_count_30d"] = self.coordinator.data.get("override_count_30d", 0)
        override_pattern = self.coordinator.data.get("override_pattern")
        if override_pattern:
            attrs["override_pattern"] = override_pattern
        return attrs


class LearningProgressSensor(OptimizerBaseSensor):
    """How far the model has come, as a percentage (its confidence).

    The stage and what each view still needs are attributes, so a dashboard
    can say what to expect.
    """

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "learning_progress", "Learning Progress")
        self._attr_native_unit_of_measurement = "%"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 0
        self._attr_icon = "mdi:school-outline"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("profiler_confidence")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "status": data.get("status"),
            "observations": data.get("profiler_observations"),
            "history_replayed": data.get("history_bootstrap_completed"),
            "history_result": data.get("history_bootstrap_result"),
            "usual_schedule_known": data.get("baseline_ready"),
            "twin_grade": data.get("twin_grade"),
            "twin_days": data.get("twin_days"),
            "meter_check_days_needed": data.get("energy_baseline_days_remaining"),
            "activation_tier": data.get("activation_tier"),
        }


class ApplianceThermalLoadSensor(OptimizerBaseSensor):
    """Net thermal load from auxiliary appliances in BTU/hr."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "appliance_thermal_load", "Appliance Thermal Load")
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_native_unit_of_measurement = "BTU/hr"
        self._attr_icon = "mdi:heat-wave"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("appliance_thermal_load_btu")


class ActiveAppliancesSensor(OptimizerBaseSensor):
    """Names of currently active auxiliary appliances."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "active_appliances", "Active Appliances")
        self._attr_icon = "mdi:washing-machine"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        diag = self.coordinator.data.get("appliance_diagnostics")
        if not diag:
            return None
        active = [a["name"] for a in diag.get("appliances", []) if a.get("active")]
        return ", ".join(active) if active else "None"

    @property
    def extra_state_attributes(self) -> dict | None:
        if self.coordinator.data is None:
            return None
        diag = self.coordinator.data.get("appliance_diagnostics")
        if not diag:
            return None
        return {
            "configured_count": diag.get("configured_count", 0),
            "active_count": diag.get("active_count", 0),
            "total_thermal_impact_btu": diag.get("total_thermal_impact_btu", 0),
            "appliances": diag.get("appliances", []),
        }


# ── Aux/emergency heat sensors ──────────────────────────────────────


class AuxHeatThresholdSensor(OptimizerBaseSensor):
    """Outdoor temperature below which backup heat is expected: the entered setting, else the learned one."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "aux_heat_threshold", "Aux Heat Threshold")
        self._attr_device_class = SensorDeviceClass.TEMPERATURE
        self._attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:thermometer-alert"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return (self.coordinator.data.get("aux_threshold_shown") or {}).get("aux_threshold")

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        return {
            "source": (self.coordinator.data.get("aux_threshold_shown") or {}).get("aux_threshold_source"),
            "learned_f": self.coordinator.data.get("aux_heat_threshold_f"),
            "is_learned": self.coordinator.data.get("aux_heat_threshold_learned", False),
            "event_count": self.coordinator.data.get("aux_heat_event_count", 0),
            "learned_hp_watts": self.coordinator.data.get("aux_heat_learned_hp_watts"),
        }


class AuxHeatKwhTodaySensor(_DailyResetMixin, OptimizerBaseSensor):
    """Incremental resistive kWh consumed today above heat pump baseline draw."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "aux_heat_kwh_today", "Aux Heat kWh Today")
        self._attr_device_class = SensorDeviceClass.ENERGY
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.TOTAL
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:lightning-bolt"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("aux_heat_kwh_today", 0.0)


class ThermostatOffsetSensor(_TemperatureDeltaMixin, OptimizerBaseSensor):
    """b: how far the thermostat's reading sits above the house average.

    An Ecobee blending its bedroom sensor at night, or a thermostat on a
    sunny wall, reads differently from the rooms. The value is what the
    integration expects at this time of day (its hourly profile); the
    attributes carry this cycle's reading and the profile. Simulated
    thermostats run on the house plus this offset (engine/indoor_signal.py).
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _unrecorded_attributes = frozenset({"by_hour"})

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "thermostat_offset", "Thermostat Offset")
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:thermometer-lines"

    @property
    def native_value(self) -> float | None:
        if self.coordinator.data is None:
            return None
        value = self.coordinator.data.get("thermostat_offset_expected")
        return None if value is None else round(self._delta(value), 2)

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        now = self.coordinator.data.get("thermostat_offset_now")
        profile = self.coordinator.data.get("thermostat_offset_profile") or []
        return {
            "reading_now": None if now is None else round(self._delta(now), 2),
            "by_hour": [None if v is None else round(self._delta(v), 2) for v in profile],
        }


# ── House thermal load breakdown sensors ─────────────────────────────


class TwinAccuracySensor(OptimizerBaseSensor):
    """How far the twin's replay runtime sits from the real runtime (percent)."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "twin_accuracy", "Twin Accuracy")
        self._attr_native_unit_of_measurement = "%"
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:home-search"

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.data or {}).get("twin_accuracy_pct")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "grade": data.get("twin_grade"),
            "daily_error_pct": data.get("twin_daily_error_pct"),
            "indoor_mae": data.get("twin_indoor_mae"),
            "days": data.get("twin_days"),
            "compressor_gain": data.get("twin_compressor_gain"),
            "aux_gain": data.get("twin_aux_gain"),
        }


class TwinReferenceSavings30dSensor(OptimizerBaseSensor):
    """Modeled kWh saved against holding the reference setpoints, 30 days."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "twin_reference_savings_30d", "Twin Savings vs Reference 30 Days")
        # No energy device class: Home Assistant only allows it with a total
        # state class, and a trailing window is a measurement, not a total.
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:home-thermometer-outline"

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.data or {}).get("twin_reference_kwh")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "cost": data.get("twin_reference_cost"),
            "co2_g": data.get("twin_reference_co2_g"),
            "pct": data.get("twin_reference_pct"),
            "band_pct": data.get("twin_reference_band_pct"),
            "reference_heat_f": data.get("twin_reference_heat_f"),
            "reference_cool_f": data.get("twin_reference_cool_f"),
            "days": data.get("twin_reference_days"),
            "grade": data.get("twin_grade"),
            "method": "modeled",
        }


class TwinPlanEffect30dSensor(OptimizerBaseSensor):
    """Modeled kWh the optimizer plan saves (positive) or costs, 30 days."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "twin_plan_effect_30d", "Twin Optimizer Effect 30 Days")
        # No energy device class: Home Assistant only allows it with a total
        # state class, and a trailing window is a measurement, not a total.
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:chart-timeline-variant"

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.data or {}).get("twin_effect_kwh")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "cost": data.get("twin_effect_cost"),
            "co2_g": data.get("twin_effect_co2_g"),
            "band_pct": data.get("twin_effect_band_pct"),
            "days": data.get("twin_effect_days"),
            "arm": data.get("twin_effect_arm"),
            "grade": data.get("twin_grade"),
            "method": "modeled",
        }


class CostOfADegreeSensor(OptimizerBaseSensor):
    """kWh one degree warmer (cooler in summer) costs today."""

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "cost_of_a_degree", "Cost of a Degree Today")
        # No energy device class: Home Assistant only allows it with a total
        # state class, and a trailing window is a measurement, not a total.
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:thermometer-plus"

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.data or {}).get("twin_degree_kwh")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "cost": data.get("twin_degree_cost"),
            "co2_g": data.get("twin_degree_co2_g"),
            "source": data.get("twin_degree_source"),
            "season": data.get("twin_degree_season"),
            # The same degree over a month of the recent weather
            "month_kwh": data.get("twin_degree_month_kwh"),
            "month_cost": data.get("twin_degree_month_cost"),
            "month_share": data.get("twin_degree_month_share"),
            # A degree of setback, the other way
            "setback_kwh": data.get("twin_setback_kwh"),
            "setback_cost": data.get("twin_setback_cost"),
            "setback_co2_g": data.get("twin_setback_co2_g"),
        }


class OptimizerSavingsTotalSensor(OptimizerBaseSensor):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    """What the optimizer has saved over every day it ran, by the twin (kWh).

    Each controlled day's usual-schedule run minus what happened,
    gain-corrected; money and CO2 as attributes. Unknown until the twin is
    trusted. Not an energy-class sensor: it is a saving, not consumption.
    """

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "optimizer_savings_total", "Optimizer Savings Total")
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.TOTAL
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:piggy-bank-outline"

    def _life(self) -> dict | None:
        return (self.coordinator.data or {}).get("twin_lifetime")

    @property
    def native_value(self) -> float | None:
        life = self._life()
        return None if life is None else life.get("kwh")

    @property
    def extra_state_attributes(self) -> dict:
        life = self._life() or {}
        data = self.coordinator.data or {}
        co2 = life.get("co2_g")
        return {
            "cost": life.get("cost"),
            "co2_kg": None if co2 is None else round(co2 / 1000.0, 2),
            "days": life.get("days"),
            "since": life.get("since"),
            # The meter check's verdict over the days it could judge
            "measured_kwh": data.get("measured_savings_kwh_lifetime"),
            "measured_days": data.get("measured_savings_days_lifetime"),
        }


class StatusSensor(OptimizerBaseSensor):
    """What the integration is doing: watching, learning, controlling, paused or overridden."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["watching", "learning", "controlling", "paused", "overridden"]

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "status", "Status")
        self._attr_icon = "mdi:thermostat-auto"

    @property
    def native_value(self) -> str | None:
        if self.coordinator.data is None:
            return None
        value = self.coordinator.data.get("status")
        return value if value in self._attr_options else None

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            # The plan's phase (pre-cooling, coasting, recovering...)
            "phase": data.get("phase"),
            "forecast_basis": data.get("forecast_basis"),
            "override": data.get("override_detected"),
        }


class MeterCheck30dSensor(OptimizerBaseSensor):
    """The meter check: metered kWh saved against the weather regression, last 30 days.

    A trailing window is a measurement, not a total, and a saving is not
    consumption: no energy device class, so it stays out of the Energy
    dashboard. The twin's own figure is Optimizer Savings (30 days).
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "meter_check_30d", "Meter Check 30 Days")
        self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
        self._attr_state_class = SensorStateClass.MEASUREMENT
        self._attr_suggested_display_precision = 1
        self._attr_icon = "mdi:scale-balance"

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.data or {}).get("measured_savings_kwh_30d")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "saved_pct": data.get("measured_savings_pct_30d"),
            "uncertainty_kwh": data.get("measured_savings_uncertainty_kwh"),
            "days": data.get("measured_savings_window_days"),
            "twin_kwh": data.get("twin_effect_kwh"),
            "baseline_source": data.get("energy_baseline_source"),
        }


class DegreeCostSensor(OptimizerBaseSensor):
    """What a degree more comfort costs today, in money (created with a rate only).

    Priced at the hours the extra running falls in. A degree of setback, the
    other way, is an attribute.
    """

    def __init__(self, coordinator, entry):
        super().__init__(coordinator, entry, "degree_cost", "Cost of One Degree")
        self._attr_device_class = SensorDeviceClass.MONETARY
        self._attr_native_unit_of_measurement = coordinator.hass.config.currency or "USD"
        self._attr_suggested_display_precision = 2
        self._attr_icon = "mdi:thermometer-plus"

    @property
    def native_value(self) -> float | None:
        return (self.coordinator.data or {}).get("twin_degree_cost")

    @property
    def extra_state_attributes(self) -> dict:
        data = self.coordinator.data or {}
        return {
            "kwh": data.get("twin_degree_kwh"),
            "co2_g": data.get("twin_degree_co2_g"),
            "season": data.get("twin_degree_season"),
            "source": data.get("twin_degree_source"),
            "setback_saves": data.get("twin_setback_cost"),
            "setback_kwh": data.get("twin_setback_kwh"),
            "setback_co2_g": data.get("twin_setback_co2_g"),
        }
