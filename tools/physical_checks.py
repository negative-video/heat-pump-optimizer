"""Physical-bounds scenarios shared by the backtest, forecast_sanity.py, replay_check.py and the tests.

A model is simulated for 24 hours from 65 F indoors at several steady
outdoor temperatures, with the heat off and with the heat held at 63, on a
clear day, a cloudy day and through a night. The indoor temperature must
stay between the start and the outdoor temperature, give or take 3 F.

The clear and cloudy days have a real day in them: sun up for ten hours,
down for fourteen. They used to be 24 hours of continuous daylight, which
no house sees, and a house that measurably holds about 10 F above outdoors
in daylight then "failed" at 60 F by settling a little above 68.

A clear day may also end up to SUN_GAIN_F above outdoors: a house with no
heat running can sit 6 to 12 F above the day's mean in winter sun. This moves
only the 60 F clear limit (68 to 70); every other limit is as before.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

START_F = 65.0
MARGIN_F = 3.0
SUN_GAIN_F = 10.0  # how far above outdoors a clear day may take the house
OUTDOORS_F = (10.0, 30.0, 45.0, 60.0, 80.0, 95.0)
SUNRISE_HOUR, SUNSET_HOUR = 7, 17
# (label, cloud cover, sun elevation while the sun is up or None for no sun)
SKIES = (("clear", 0.1, 30.0), ("cloudy", 0.9, 30.0), ("night", None, None))


def scenario_failures(model) -> list[str]:
    """Every scenario in which ``model`` leaves physical bounds, as text."""
    from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
    from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator

    failures = []
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    end = t0 + timedelta(hours=24)
    for outdoor in OUTDOORS_F:
        for label, cloud, elevation in SKIES:
            forecast = [
                ForecastPoint(
                    time=t0 + timedelta(hours=h),
                    outdoor_temp=outdoor,
                    cloud_cover=cloud,
                    sun_elevation=elevation
                    if elevation is not None and SUNRISE_HOUR <= h % 24 < SUNSET_HOUR
                    else -10.0,
                )
                for h in range(25)
            ]
            for mode in ("off", "heat"):
                schedule = [ScheduleEntry(start_time=t0, end_time=end, target_temp=63.0, mode=mode)]
                temps = [p.indoor_temp for p in ThermalSimulator(model).simulate(START_F, forecast, schedule)]
                high = max(START_F, outdoor) + MARGIN_F
                if label == "clear" and outdoor < START_F:
                    high = max(high, outdoor + SUN_GAIN_F)
                low = min(START_F, outdoor) - MARGIN_F
                if mode == "heat":
                    low = min(low, 60.0)
                if max(temps) > high or min(temps) < low:
                    name = "heat63" if mode == "heat" else "off"
                    failures.append(
                        f"{outdoor:.0f}F {label} {name}: {min(temps):.1f}..{max(temps):.1f} (allowed {low:.0f}..{high:.0f})"
                    )
    return failures
