"""Presence detection utilities for RoomMind."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from homeassistant.core import State

from ..const import DEFAULT_OCCUPANCY_ECO_DELAY_MINUTES

_LOGGER = logging.getLogger(__name__)

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant


def is_presence_away(hass: HomeAssistant, room: dict, settings: dict) -> bool:
    """Return True if presence detection says all relevant persons are away.

    Per-room persons take precedence over global persons. When neither list
    is configured, falls back to Home Assistant's native ``zone.home`` person
    count (0 = away). Fail-safe: unavailable/unknown entities count as "home".
    """
    if not settings.get("presence_enabled", False):
        return False
    global_persons = settings.get("presence_persons", [])
    room_persons = room.get("presence_persons", [])
    persons = room_persons if room_persons else global_persons

    if not persons:
        zone_home = hass.states.get("zone.home")
        if zone_home is not None and isinstance(zone_home.state, str):
            raw_count = zone_home.state.strip()
            if raw_count.isdigit():
                return int(raw_count) == 0
        return False

    for pid in persons:
        state = hass.states.get(pid)
        if state is None or state.state in ("unavailable", "unknown"):
            return False  # fail-safe: treat as home
        if _is_entity_home(state):
            return False
    return True


def _is_entity_home(state: State) -> bool:
    """Check if a presence entity indicates someone is home.

    person.*/device_tracker.* use "home"/"not_home"; binary_sensor/input_boolean use "on"/"off".
    """
    if state.entity_id.startswith(("person.", "device_tracker.")):
        return bool(state.state == "home")
    return bool(state.state == "on")


_DEGRADED_STATES = ("unavailable", "unknown")


def _healthy_sensors_last_changed(hass: HomeAssistant, room: dict) -> float | None:
    """Return the latest ``last_changed`` timestamp when all healthy sensors are off.

    Degraded (missing/unknown/unavailable) sensors are ignored when at least one
    healthy sensor is available so a single stuck entity cannot permanently disable
    occupancy energy saving. If all sensors are degraded or any healthy sensor is
    not ``"off"``, return ``None`` (fail safe as occupied).
    """
    sensors = room.get("occupancy_sensors", [])
    if not room.get("occupancy_eco_enabled", False) or not sensors:
        return None
    healthy_count = 0
    degraded: list[str] = []
    last_change = 0.0
    for eid in sensors:
        state = hass.states.get(eid)
        if state is None or state.state in _DEGRADED_STATES:
            degraded.append(eid)
            continue
        if state.state != "off":
            return None
        healthy_count += 1
        last_change = max(last_change, state.last_changed.timestamp())
    if degraded:
        _LOGGER.debug(
            "RoomMind %s: ignoring degraded occupancy sensor(s) %s (healthy=%d)",
            room.get("area_id", "unknown"),
            degraded,
            healthy_count,
        )
    if healthy_count == 0:
        return None
    return last_change


def _all_healthy_sensors_off_for(hass: HomeAssistant, room: dict, now: float, delay_minutes: float) -> bool:
    """Return True once every healthy occupancy sensor has been off for delay_minutes."""
    if delay_minutes <= 0:
        return False
    last_change = _healthy_sensors_last_changed(hass, room)
    if last_change is None:
        return False
    return now - last_change >= delay_minutes * 60


def is_room_vacant_since_before(
    hass: HomeAssistant,
    room: dict,
    *,
    reference_ts: float,
    min_vacant_minutes: float = 120.0,
) -> bool:
    """Return True if all healthy sensors were already off >= min_vacant_minutes before reference_ts."""
    if min_vacant_minutes <= 0:
        return False
    last_change = _healthy_sensors_last_changed(hass, room)
    if last_change is None:
        return False
    return reference_ts - last_change >= min_vacant_minutes * 60


def is_room_vacant(hass: HomeAssistant, room: dict, now: float) -> bool:
    """Return True once every healthy occupancy sensor has been off for the eco delay."""
    delay_raw = room.get(
        "occupancy_eco_delay_minutes", room.get("occupancy_eco_delay", DEFAULT_OCCUPANCY_ECO_DELAY_MINUTES)
    )
    delay_minutes = float(DEFAULT_OCCUPANCY_ECO_DELAY_MINUTES if delay_raw is None else delay_raw)
    return _all_healthy_sensors_off_for(hass, room, now, delay_minutes)


def is_room_deep_vacant(hass: HomeAssistant, room: dict, now: float) -> bool:
    """Return True once every healthy occupancy sensor has been off for the deep-idle off delay."""
    off_delay_raw = room.get("occupancy_off_delay_minutes")
    if off_delay_raw is None:
        return False
    off_delay_minutes = float(off_delay_raw)
    if off_delay_minutes <= 0:
        return False
    return _all_healthy_sensors_off_for(hass, room, now, off_delay_minutes)
