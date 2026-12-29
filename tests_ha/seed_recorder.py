"""Write twelve days of the pretend house into a stopped Home Assistant's recorder.

Uses the installed Home Assistant's own table definitions, so the rows are the
ones that version reads.
"""

from __future__ import annotations

import json
from pathlib import Path

from homeassistant.components.recorder.db_schema import StateAttributes, States, StatesMeta
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


def _temperature(name: str) -> dict:
    return {
        "state_class": "measurement",
        "unit_of_measurement": "°F",
        "device_class": "temperature",
        "friendly_name": name,
    }


def seed(database: Path, rows: list, rooms: dict[str, float], cool_sp: float) -> int:
    """Add the rows' states. Returns how many states were written."""
    series: dict[str, list[tuple[float, str, str]]] = {}

    def note(entity_id: str, ts: float, state: str, attributes: dict) -> None:
        attrs = json.dumps(attributes, separators=(",", ":"))
        kept = series.setdefault(entity_id, [])
        if not kept or kept[-1][1:] != (state, attrs):
            kept.append((ts, state, attrs))

    for row in rows:
        ts = row.when.timestamp()
        note(
            "climate.pretend_thermostat",
            ts,
            "heat_cool",
            {
                "hvac_modes": ["off", "heat", "cool", "heat_cool"],
                "min_temp": 45,
                "max_temp": 95,
                "target_temp_step": 1.0,
                "current_temperature": round(row.thermostat),
                "temperature": None,
                "target_temp_high": cool_sp,
                "target_temp_low": row.heat_sp,
                "current_humidity": 36,
                "hvac_action": row.action,
                "friendly_name": "Pretend Thermostat",
                "supported_features": 2,
            },
        )
        for room, offset in rooms.items():
            note(f"sensor.{room}_temperature", ts, str(round(row.house + offset, 1)), _temperature(room))
        note("sensor.patio_temperature", ts, str(row.outdoor), _temperature("Patio temperature"))
        note("sensor.attic_temperature", ts, str(round(row.outdoor + 7.0, 1)), _temperature("Attic temperature"))
        note("sensor.supply_duct_temperature", ts, str(row.duct), _temperature("Supply duct temperature"))
        note(
            "sensor.patio_humidity",
            ts,
            str(row.outdoor_humidity),
            {"state_class": "measurement", "unit_of_measurement": "%", "device_class": "humidity"},
        )

    written = 0
    with Session(create_engine(f"sqlite:///{database}")) as session:
        known = dict(session.execute(select(StatesMeta.entity_id, StatesMeta.metadata_id)).all())
        attribute_ids: dict[str, int] = {}
        for entity_id, states in series.items():
            if entity_id not in known:
                meta = StatesMeta(entity_id=entity_id)
                session.add(meta)
                session.flush()
                known[entity_id] = meta.metadata_id
            for ts, state, attrs in states:
                if attrs not in attribute_ids:
                    row = StateAttributes(
                        shared_attrs=attrs, hash=StateAttributes.hash_shared_attrs_bytes(attrs.encode())
                    )
                    session.add(row)
                    session.flush()
                    attribute_ids[attrs] = row.attributes_id
                session.add(
                    States(
                        metadata_id=known[entity_id],
                        attributes_id=attribute_ids[attrs],
                        state=state,
                        last_updated_ts=ts,
                        origin_idx=0,
                    )
                )
                written += 1
        session.commit()
    return written
