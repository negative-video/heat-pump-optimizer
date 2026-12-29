"""Pretend devices for the test house (tests_ha/run_house.py)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers.discovery import async_load_platform
from homeassistant.helpers.dispatcher import async_dispatcher_send

from .model import TZ, Row, outdoor_at, simulate

DOMAIN = "pretend_house"
SIGNAL = "pretend_house_scene"


class House:
    """What the pretend devices read. ``scene`` is ``winter`` or ``warm``."""

    def __init__(self, anchor: datetime) -> None:
        self.anchor = anchor
        self.scene = "winter"
        # Setpoints somebody wrote to the thermostat, over its program.
        self.written: dict[str, float] = {}
        self._rows: list[Row] = []

    def row(self) -> Row:
        now = datetime.now(TZ)
        if not self._rows or self._rows[-1].when <= now:
            self._rows = simulate(self.anchor, datetime.fromtimestamp(now.timestamp() + 6 * 3600, TZ))
        index = int((now.timestamp() - self.anchor.timestamp()) // 300)
        return self._rows[index]

    @property
    def warm(self) -> bool:
        return self.scene == "warm"

    def outdoor(self, when: datetime) -> float:
        return 57.0 if self.warm else outdoor_at(when.astimezone(TZ), self.anchor)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    text = await hass.async_add_executor_job(Path(hass.config.path("pretend_house.json")).read_text)
    house = hass.data[DOMAIN] = House(datetime.fromisoformat(json.loads(text)["anchor"]).astimezone(TZ))
    await hass.async_add_executor_job(house.row)

    for phone in ("alex_phone", "sam_phone"):
        hass.states.async_set(f"device_tracker.{phone}", "home", {"source_type": "router"})
    for platform in ("climate", "sensor", "weather", "calendar"):
        hass.async_create_task(async_load_platform(hass, platform, DOMAIN, {}, config))

    async def set_scene(call: ServiceCall) -> None:
        house.scene = call.data["scene"]
        async_dispatcher_send(hass, SIGNAL)

    hass.services.async_register(DOMAIN, "set_scene", set_scene)
    return True
