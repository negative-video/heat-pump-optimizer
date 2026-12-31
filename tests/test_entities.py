"""The entity set: an everyday few, diagnostics behind them, nothing for what is not configured."""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from conftest import CC, load_module

from custom_components.heatpump_optimizer.coordinator_dashboard import DashboardMixin

sys.modules.setdefault("custom_components.heatpump_optimizer.coordinator", MagicMock())
sensor_mod = load_module("custom_components.heatpump_optimizer.sensor", os.path.join(CC, "sensor.py"))
binary_mod = load_module("custom_components.heatpump_optimizer.binary_sensor", os.path.join(CC, "binary_sensor.py"))
_loop = asyncio.new_event_loop()


def _entry():
    entry = MagicMock()
    entry.entry_id = "e"
    entry.title = "Heat Pump"
    return entry


def _coordinator(**config):
    c = MagicMock()
    c.data = {}
    c.hass.config.currency = "EUR"
    c.climate_entity_id = "climate.t"
    c.sensor_hub._indoor_temp_entities = config.get("rooms", [])
    c.sensor_hub._indoor_humidity_entities = config.get("humidity", [])
    c._rate_entity_id = config.get("rate_entity")
    c._flat_rate = config.get("flat_rate")
    c._power_entity_id = config.get("power")
    c._aux_heat_type = config.get("aux", "none")
    c.calendar_occupancy = config.get("calendar")
    c.area_manager = config.get("area")
    c.appliance_manager._configs = config.get("appliances", [])
    return c


def _setup(coordinator, climate_attrs=None):
    hass = MagicMock()
    hass.states.get.return_value = SimpleNamespace(attributes=climate_attrs or {})
    entry = _entry()
    entry.runtime_data = coordinator
    added = []
    _loop.run_until_complete(sensor_mod.async_setup_entry(hass, entry, added.extend))
    return {type(e).__name__ for e in added}, added


class TestWhatIsCreated:
    def test_bare_install_gets_the_everyday_set_and_diagnostics(self):
        names, _ = _setup(_coordinator())
        for everyday in (
            "StatusSensor",
            "TargetSetpointSensor",
            "NextActionSensor",
            "IndoorTempSourceSensor",
            "HvacEnergyCumulativeSensor",
            "TwinPlanEffect30dSensor",
            "LearningProgressSensor",
        ):
            assert everyday in names
        for unconfigured in (
            "ApparentTemperatureSensor",
            "DegreeCostSensor",
            "NetHvacPowerSensor",
            "ThermostatOffsetSensor",
            "OccupancyForecastSensor",
            "OccupiedRoomsSensor",
            "ApplianceThermalLoadSensor",
            "StripEnergySensor",
        ):
            assert unconfigured not in names

    def test_configured_features_get_their_entities(self):
        names, _ = _setup(
            _coordinator(
                rooms=["sensor.a"],
                rate_entity="sensor.rate",
                power="sensor.power",
                aux="electric_strip",
                calendar=object(),
                area=object(),
                appliances=[object()],
            ),
            climate_attrs={"current_humidity": 41},
        )
        for name in (
            "ApparentTemperatureSensor",
            "DegreeCostSensor",
            "NetHvacPowerSensor",
            "ThermostatOffsetSensor",
            "OccupancyForecastSensor",
            "PreconditioningStatusSensor",
            "OccupiedRoomsSensor",
            "ApplianceThermalLoadSensor",
            "StripEnergySensor",
        ):
            assert name in names

    def test_every_name_is_translated(self):
        _, added = _setup(_coordinator(rooms=["a"], rate_entity="r", power="p", aux="unknown", calendar=1, area=1, appliances=[1]))
        strings = json.load(open(os.path.join(CC, "strings.json")))["entity"]["sensor"]
        for entity in added:
            assert entity._attr_translation_key in strings, entity._attr_translation_key
            assert getattr(entity, "_attr_name", None) is None

    def test_strings_and_translations_match(self):
        assert open(os.path.join(CC, "strings.json")).read() == open(os.path.join(CC, "translations", "en.json")).read()

    def test_model_facts_are_off_by_default(self):
        """What a new install sees is about the house. The model's own figures are there to turn on."""
        for cls in (
            sensor_mod.ScheduleSensor,
            sensor_mod.PredictedTempSensor,
            sensor_mod.EffectiveCoolingCapacitySensor,
            sensor_mod.EffectiveHeatingCapacitySensor,
            sensor_mod.ABTrialSensor,
            sensor_mod.TwinAccuracySensor,
        ):
            assert cls._attr_entity_registry_enabled_default is False

    def test_a_bare_install_stays_small(self):
        """A thermostat and a weather source: this many sensors, and fewer of them switched on.

        Raise a number only with a reason. A new figure usually belongs on an
        entity that is already there, as an attribute.
        """
        _, added = _setup(_coordinator())
        on = [e for e in added if getattr(e, "_attr_entity_registry_enabled_default", True)]
        assert len(added) <= 20
        assert len(on) <= 14

    def test_one_figure_one_entity(self):
        """Nothing is published twice: no entity for today beside the total, one degree figure, one unit."""
        everything = _coordinator(rooms=["a"], rate_entity="r", power="p", aux="unknown", calendar=1, area=1, appliances=[1])
        for coordinator, degree in ((everything, "degree_cost"), (_coordinator(), "cost_of_a_degree")):
            keys = [e._attr_translation_key for e in _setup(coordinator)[1]]
            assert len(keys) == len(set(keys))
            assert not [k for k in keys if k.endswith("_today")]
            assert [k for k in keys if k in ("degree_cost", "cost_of_a_degree")] == [degree]

    def test_backup_heat_has_one_name(self):
        """Entity names say backup heat, never aux or strip heat, which are the same thing."""
        strings = json.load(open(os.path.join(CC, "strings.json")))["entity"]
        names = [v["name"] for platform in strings.values() for v in platform.values()]
        assert not [n for n in names if re.search(r"\b(aux|auxiliary|strip)\b", n, re.I)]
        assert [n for n in names if n.startswith("Backup heat")]

    def test_energy_class_only_for_consumption(self):
        _, added = _setup(_coordinator(aux="electric_strip"))
        energy = {e._attr_translation_key for e in added if getattr(e, "_attr_device_class", None) == "energy"}
        assert energy == {
            "hvac_energy_cumulative",
            # The lifetime meter split in two, for the Energy dashboard.
            "compressor_energy_cumulative",
            "strip_energy_cumulative",
        }

    def test_obsolete_keys_cover_what_was_removed(self):
        for key in ("current_phase", "model_confidence", "weighted_indoor_temp", "measured_savings_30d", "savings_kwh_today"):
            assert key in sensor_mod.OBSOLETE_SENSOR_KEYS
        # Merged into another entity as attributes.
        for key in ("hvac_energy_today", "optimizer_savings_total", "aux_heat_threshold", "active_appliances"):
            assert key in sensor_mod.OBSOLETE_SENSOR_KEYS


    def _removed(self, **config):
        """Keys taken out of the registry at setup, on a registry that holds every key."""
        registry = MagicMock()
        registry.async_get_entity_id.side_effect = lambda domain, platform, unique_id: unique_id
        module = SimpleNamespace(async_get=lambda hass: registry)
        helpers = sys.modules["homeassistant.helpers"]
        with patch.dict(sys.modules, {"homeassistant.helpers.entity_registry": module}), patch.object(
            helpers, "entity_registry", module, create=True
        ):
            _setup(_coordinator(**config))
        return {c.args[0].split("_", 1)[1] for c in registry.async_remove.call_args_list}

    def test_a_feature_turned_off_takes_its_entities_along(self):
        gone = {"occupied_rooms", "occupancy_forecast", "preconditioning_status"}
        assert gone <= self._removed()
        assert not gone & self._removed(area=1, calendar=1)

    def test_nothing_still_provided_is_removed(self):
        everything = {"rooms": ["a"], "humidity": ["h"], "rate_entity": "r", "power": "p", "aux": "unknown"}
        for config in (everything, {**everything, "calendar": 1, "area": 1, "appliances": [1]}):
            _, added = _setup(_coordinator(**config))
            kept = {e._attr_unique_id.split("_", 1)[1] for e in added}
            assert not kept & self._removed(**config)


class TestBackupHeatThreshold:
    """The temperature backup heat is expected below rides on Backup heat expected."""

    def _attrs(self, options, learned=30.6):
        class House(DashboardMixin):
            def _twin_thermostat(self):
                return options

        c = _coordinator()
        shown = House()._aux_threshold_shown({"aux_heat_threshold_f": learned, "aux_heat_threshold_learned": True})
        c.data = {"aux_heat_threshold_f": learned, "aux_heat_threshold_learned": True, "aux_threshold_shown": shown}
        return binary_mod.StripHeatExpectedSensor(c, _entry()).extra_state_attributes

    def test_the_entered_setting_comes_first(self):
        attrs = self._attrs({"aux_max_outdoor_f": 28.0})
        assert attrs["below_f"] == 28.0
        assert attrs["below_source"] == "thermostat"
        assert attrs["below_learned_f"] == 30.6

    def test_learned_when_none_is_entered(self):
        attrs = self._attrs({})
        assert attrs["below_f"] == 30.6
        assert attrs["below_source"] == "learned"


class TestMergedFigures:
    """What used to be an entity of its own is still published, on the entity it belongs to."""

    def test_today_rides_on_the_total(self):
        c = _coordinator()
        c.data = {"actual_kwh_cumulative": 500.0, "actual_kwh_today": 12.5, "strip_kwh_cumulative": 17.0, "aux_heat_kwh_today": 1.5}
        assert sensor_mod.HvacEnergyCumulativeSensor(c, _entry()).extra_state_attributes["today_kwh"] == 12.5
        assert sensor_mod.StripEnergySensor(c, _entry()).extra_state_attributes["today_kwh"] == 1.5

    def test_savings_carry_the_total_and_the_reference(self):
        c = _coordinator()
        c.data = {"twin_effect_kwh": 4.3, "twin_lifetime": {"kwh": 30.0, "cost": 5.1, "days": 28}, "twin_reference_kwh": 104.7, "twin_reference_pct": 17}
        attrs = sensor_mod.TwinPlanEffect30dSensor(c, _entry()).extra_state_attributes
        assert (attrs["total_kwh"], attrs["total_days"], attrs["reference_kwh"], attrs["reference_pct"]) == (30.0, 28, 104.7, 17)

    def test_forecast_error_carries_the_error_now(self):
        c = _coordinator()
        c.data = {"model_accuracy_mae": 0.34, "prediction_error": -0.5}
        assert sensor_mod.ModelAccuracySensor(c, _entry()).extra_state_attributes["error_now"] == -0.5

    def test_appliance_heat_names_what_is_on(self):
        c = _coordinator()
        c.data = {"appliance_thermal_load_btu": 830.0, "appliance_diagnostics": {"configured_count": 2, "appliances": [{"name": "Fish Tank", "active": True}, {"name": "Oven", "active": False}]}}
        assert sensor_mod.ApplianceThermalLoadSensor(c, _entry()).extra_state_attributes["active"] == ["Fish Tank"]

    def test_meter_check_carries_its_baseline(self):
        c = _coordinator()
        c.data = {"energy_baseline_source": "measured", "energy_baseline_days": 40, "energy_baseline_kwh_per_hdd": 1.38}
        attrs = sensor_mod.MeterCheck30dSensor(c, _entry()).extra_state_attributes
        assert (attrs["baseline_source"], attrs["baseline_days"], attrs["kwh_per_heating_degree_day"]) == ("measured", 40, 1.38)


class TestStatusAndProgress:
    def test_status_is_an_enum(self):
        c = _coordinator()
        c.data = {"status": "watching", "phase": "idle"}
        sensor = sensor_mod.StatusSensor(c, _entry())
        assert sensor._attr_device_class == "enum"
        assert sensor.native_value == "watching"
        c.data = {"status": "nonsense"}
        assert sensor.native_value is None

    def test_learning_progress_is_a_percentage(self):
        c = _coordinator()
        c.data = {"profiler_confidence": 64.0, "status": "learning", "twin_days": 3}
        sensor = sensor_mod.LearningProgressSensor(c, _entry())
        assert sensor.native_value == 64.0
        assert sensor._attr_native_unit_of_measurement == "%"
        assert sensor.extra_state_attributes["twin_days"] == 3


class TestSavingsEntities:
    def test_meter_check_is_a_measurement_without_energy_class(self):
        c = _coordinator()
        c.data = {"measured_savings_kwh_30d": 12.5, "twin_effect_kwh": 14.0}
        sensor = sensor_mod.MeterCheck30dSensor(c, _entry())
        assert sensor.native_value == 12.5
        assert sensor._attr_state_class == "measurement"
        assert getattr(sensor, "_attr_device_class", None) is None
        assert sensor.extra_state_attributes["twin_kwh"] == 14.0

    def test_degree_cost_is_money_with_the_setback_alongside(self):
        c = _coordinator()
        c.data = {"twin_degree_cost": 0.21, "twin_setback_cost": 0.18, "twin_degree_co2_g": 310}
        sensor = sensor_mod.DegreeCostSensor(c, _entry())
        assert sensor.native_value == 0.21
        assert sensor._attr_native_unit_of_measurement == "EUR"
        assert sensor.extra_state_attributes["setback_saves"] == 0.18

    def test_indoor_temperature_is_the_house_on_the_thermostat_scale(self):
        c = _coordinator()
        c.data = {"indoor_temp_info": {"model_temperature": 64.6, "value": 63.9, "house_temperature": 64.0}}
        sensor = sensor_mod.IndoorTempSourceSensor(c, _entry())
        assert sensor.native_value == 64.6
        assert sensor.extra_state_attributes["house_temperature"] == 64.0

    def test_heating_rate_follows_the_unit(self):
        c = _coordinator()
        c.data = {"effective_heating_capacity": 1.8}
        sensor = sensor_mod.EffectiveHeatingCapacitySensor(c, _entry())
        sensor.hass = SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit="°C")))
        assert sensor.native_unit_of_measurement == "°C/h"
        assert sensor.native_value == pytest.approx(1.0)


def test_ab_trial_states_are_translated():
    strings = json.load(open(os.path.join(CC, "strings.json")))["entity"]["sensor"]
    assert set(strings["ab_trial"]["state"]) == set(sensor_mod.ABTrialSensor._attr_options)
    assert set(strings["status"]["state"]) == set(sensor_mod.StatusSensor._attr_options)


def test_control_toggle_is_applied_live():
    """Saving only the monitor-only option (the Control switch) does not reload."""
    source = open(os.path.join(CC, "__init__.py")).read()
    body = source[source.index("async def _async_options_updated(") :]
    assert "await coordinator.async_set_control(" in body
    assert body.index("async_set_control(") < body.index("async_reload(")
    assert re.search(r"coordinator\._options_snapshot = dict\(entry\.options\)", source)


def test_status_property_order():
    source = open(os.path.join(CC, "coordinator.py")).read()
    body = source[source.index("def status(self) -> str:") :]
    body = body[: body.index("@property")]
    order = [body.index(f'return "{s}"') for s in ("watching", "paused", "overridden", "controlling", "learning")]
    assert order == sorted(order)


def test_set_control_turns_monitor_only_off_and_plans():
    from types import MethodType

    c = SimpleNamespace(_monitor_only=True, _paused=True)
    c._run_strategic_optimization = AsyncMock()
    c.async_update_listeners = MagicMock()
    source = open(os.path.join(CC, "coordinator.py")).read()
    assert "async def async_set_control(self, on: bool)" in source
    # Exercise the real method on a stand-in object
    ns: dict = {}
    method_src = source[source.index("    async def async_set_control(") : source.index("    def pause(self)")]
    exec("import logging\n_LOGGER = logging.getLogger('t')\nclass _C:\n" + method_src, ns)
    c.async_set_control = MethodType(ns["_C"].async_set_control, c)
    _loop.run_until_complete(c.async_set_control(True))
    assert c._monitor_only is False and c._paused is False
    c._run_strategic_optimization.assert_awaited_once()
