"""A work calendar with one office day, tomorrow."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.calendar import CalendarEntity, CalendarEvent

from .model import TZ


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    async_add_entities([PretendCalendar()])


class PretendCalendar(CalendarEntity):
    _attr_name = "Pretend Work"
    _attr_unique_id = "pretend_work"

    @property
    def event(self) -> CalendarEvent:
        day = (datetime.now(TZ) + timedelta(days=1)).replace(minute=0, second=0, microsecond=0)
        return CalendarEvent(start=day.replace(hour=8), end=day.replace(hour=17), summary="Office")

    async def async_get_events(self, hass, start_date, end_date) -> list[CalendarEvent]:
        event = self.event
        return [event] if event.start < end_date and event.end > start_date else []
