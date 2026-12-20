"""Schedule utilities for resolving future target temperatures."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from datetime import time as dt_time
from typing import TYPE_CHECKING, Any

from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant

from ..const import (
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    SCHEDULE_UNREADABLE_HOLD_HOURS,
    TargetTemps,
)
from .price_utils import PriceSignal, apply_price_shift

_LOGGER = logging.getLogger(__name__)


def find_active_block(schedule_blocks: dict, ts: float) -> dict[str, Any] | None:
    """Find the schedule block active at the given timestamp.

    Returns the block's ``data`` dict, or None if no block matches.
    Caller must check ``schedule_blocks is None`` before calling.
    """
    dt = datetime.fromtimestamp(ts, tz=dt_util.DEFAULT_TIME_ZONE)
    day_name = dt.strftime("%A").lower()
    current_time = dt.time()
    day_blocks = schedule_blocks.get(day_name, [])
    for block in day_blocks:
        from_raw = block.get("from", "00:00:00")
        to_raw = block.get("to", "00:00:00")
        from_time = from_raw if hasattr(from_raw, "hour") else dt_time.fromisoformat(str(from_raw))
        to_time = to_raw if hasattr(to_raw, "hour") else dt_time.fromisoformat(str(to_raw))
        if from_time <= current_time < to_time:
            return dict(block.get("data", {}))
    return None


def resolve_target_at_time(
    ts: float,
    schedule_blocks: dict | None,
    override_until: float | None,
    override_temp: float | None,
    vacation_until: float | None,
    vacation_temp: float | None,
    comfort_temp: float,
    eco_temp: float,
    presence_away: bool = False,
    block_temp_converter: Callable[[float], float] | None = None,
    presence_away_action: str = "eco",
    schedule_off_action: str = "eco",
) -> float | None:
    """Resolve the target temp at a specific timestamp.

    Returns None when the action is "off" (turn devices off).
    """
    # 1. Override
    if override_temp is not None and (override_until is None or ts < override_until):
        return float(override_temp)
    # 2. Vacation
    if vacation_until is not None and ts < vacation_until and vacation_temp is not None:
        return float(vacation_temp)
    # 2.5 Presence
    if presence_away:
        if presence_away_action == "off":
            return None
        return eco_temp
    # 3. Schedule blocks
    if schedule_blocks is None:
        return comfort_temp
    data = find_active_block(schedule_blocks, ts)
    if data is not None:
        block_temp = data.get("temperature")
        if block_temp is not None:
            try:
                val = float(block_temp)
                return block_temp_converter(val) if block_temp_converter else val
            except ValueError, TypeError:
                pass
        return comfort_temp
    # Not in any block → eco or off
    if schedule_off_action == "off":
        return None
    return eco_temp


def resolve_targets_from_schedule_data(
    data: dict[str, Any],
    comfort_heat: float,
    comfort_cool: float,
    block_temp_converter: Callable[[float], float] | None = None,
) -> TargetTemps:
    """Resolve split heat/cool targets from schedule block data or attributes."""
    heat_temp_raw = data.get("heat_temperature")
    cool_temp_raw = data.get("cool_temperature")
    if heat_temp_raw is not None or cool_temp_raw is not None:
        heat = comfort_heat
        cool = comfort_cool
        if heat_temp_raw is not None:
            try:
                val = float(heat_temp_raw)
                heat = block_temp_converter(val) if block_temp_converter else val
            except ValueError, TypeError:
                pass
        if cool_temp_raw is not None:
            try:
                val = float(cool_temp_raw)
                cool = block_temp_converter(val) if block_temp_converter else val
            except ValueError, TypeError:
                pass
        return TargetTemps(heat=heat, cool=cool)

    block_temp = data.get("temperature")
    if block_temp is not None:
        try:
            val = float(block_temp)
            temp = block_temp_converter(val) if block_temp_converter else val
            return TargetTemps(heat=temp, cool=temp)
        except ValueError, TypeError:
            pass

    return TargetTemps(heat=comfort_heat, cool=comfort_cool)


def resolve_targets_at_time(
    ts: float,
    schedule_blocks: dict | None,
    override_until: float | None,
    override_temp: float | None,
    vacation_until: float | None,
    vacation_temp: float | None,
    comfort_heat: float,
    comfort_cool: float,
    eco_heat: float,
    eco_cool: float,
    presence_away: bool = False,
    block_temp_converter: Callable[[float], float] | None = None,
    presence_away_action: str = "eco",
    schedule_off_action: str = "eco",
    presence_clears_override: bool = False,
) -> TargetTemps:
    """Resolve dual heat/cool target temps at a specific timestamp.

    Returns TargetTemps(heat, cool). None values mean "force off".
    """
    # 1. Override — single-point target (skipped when presence-away suppresses it)
    if override_temp is not None and (override_until is None or ts < override_until):
        if not (presence_away and presence_clears_override):
            t = float(override_temp)
            return TargetTemps(heat=t, cool=t)
    # 2. Vacation — heat setback, cooling stays at eco_cool
    if vacation_until is not None and ts < vacation_until and vacation_temp is not None:
        t = float(vacation_temp)
        return TargetTemps(heat=t, cool=max(t, eco_cool))
    # 2.5 Presence
    if presence_away:
        if presence_away_action == "off":
            return TargetTemps(heat=None, cool=None)
        return TargetTemps(heat=eco_heat, cool=eco_cool)
    # 3. Schedule blocks
    if schedule_blocks is None:
        return TargetTemps(heat=comfort_heat, cool=comfort_cool)
    data = find_active_block(schedule_blocks, ts)
    if data is not None:
        return resolve_targets_from_schedule_data(data, comfort_heat, comfort_cool, block_temp_converter)
    # Not in any block → eco or off
    if schedule_off_action == "off":
        return TargetTemps(heat=None, cool=None)
    return TargetTemps(heat=eco_heat, cool=eco_cool)


def resolve_schedule_index(
    hass: HomeAssistant,
    room: dict,
    *,
    schedules_key: str = "schedules",
    selector_key: str = "schedule_selector_entity",
) -> int:
    """Return the 0-based index of the active schedule, or -1 if none.

    This is the single source of truth for schedule selector resolution.
    Both the coordinator and schedule_utils helpers use it.

    Supports custom key names for reuse with different schedule types
    (e.g. cover schedules).
    """
    schedules = room.get(schedules_key, [])
    if not schedules:
        return -1

    selector_entity = room.get(selector_key, "")
    if not selector_entity:
        return 0

    state = hass.states.get(selector_entity)
    if state is None or state.state in ("unavailable", "unknown"):
        return 0

    if selector_entity.startswith("input_boolean."):
        return 1 if state.state == "on" else 0

    if selector_entity.startswith("input_number."):
        try:
            idx = int(float(state.state)) - 1  # 1-based → 0-based
        except ValueError, TypeError:
            return 0
        if 0 <= idx < len(schedules):
            return idx
        return -1

    # Fallback for unknown entity domains
    return 0


def get_active_schedule_entity(
    hass: HomeAssistant,
    room: dict,
) -> str | None:
    """Return the entity_id of the currently active schedule, or None."""
    schedules = room.get("schedules", [])
    idx = resolve_schedule_index(hass, room)
    if 0 <= idx < len(schedules):
        return schedules[idx].get("entity_id", "") or None
    return None


def _next_event(state: Any) -> float | None:
    raw = state.attributes.get("next_event") if state else None
    if isinstance(raw, str):
        raw = dt_util.parse_datetime(raw)
    if not isinstance(raw, datetime):
        return None
    return raw.timestamp()


def override_hold_until(hass: HomeAssistant, room: dict, now: float | None = None) -> float | None:
    """Return timestamp when a follow-the-dial override expires (next schedule transition)."""
    entity_id = get_active_schedule_entity(hass, room)
    if not entity_id:
        return None
    now = time.time() if now is None else now
    state = hass.states.get(entity_id)
    if state is not None and state.state not in ("unavailable", "unknown"):
        nxt = _next_event(state)
        if nxt is None and not state.attributes.get("next_event"):
            return None
        if nxt is not None and nxt > now:
            return nxt
    return now + SCHEDULE_UNREADABLE_HOLD_HOURS * 3600


async def read_schedule_blocks(
    hass: HomeAssistant,
    schedule_entity_id: str,
    cache: dict[str, dict] | None = None,
) -> dict | None:
    """Read weekly schedule blocks via schedule.get_schedule service.

    When ``cache`` is provided, store successful reads under the entity ID.
    Subsequent failures then fall back to the last good blocks. Without a
    cache, transient service failures cause the caller's target resolution
    to silently revert to comfort_temp (see #308).
    """
    if not schedule_entity_id or not schedule_entity_id.startswith("schedule."):
        return None

    blocks: dict | None = None
    error: Exception | None = None
    try:
        response = await hass.services.async_call(
            "schedule",
            "get_schedule",
            {"entity_id": schedule_entity_id},
            blocking=True,
            return_response=True,
        )
        if response and schedule_entity_id in response:
            result = response[schedule_entity_id]
            if isinstance(result, dict):
                blocks = dict(result)
    except Exception as err:  # noqa: BLE001
        error = err

    if blocks is not None:
        if cache is not None:
            cache[schedule_entity_id] = blocks
        return blocks

    cached = cache.get(schedule_entity_id) if cache is not None else None
    if cached is not None:
        _LOGGER.debug(
            "schedule.get_schedule unavailable for %s; using cached blocks (error=%r)",
            schedule_entity_id,
            error,
        )
        return cached

    _LOGGER.warning(
        "schedule.get_schedule unavailable for %s and no cached blocks; target falls back to comfort/eco (error=%r)",
        schedule_entity_id,
        error,
    )
    return None


def schedule_sets_target(
    ts: float,
    room: dict,
    settings: dict,
    *,
    presence_away: bool,
    room_vacant: bool,
) -> bool:
    """Return True when normal schedule/comfort/eco controls the room at ``ts``."""
    if presence_away or room_vacant:
        return False
    vacation_until = settings.get("vacation_until")
    if vacation_until is not None and settings.get("vacation_temp") is not None and ts < vacation_until:
        return False
    if room.get("override_temp") is None:
        return True
    override_until = room.get("override_until")
    return override_until is not None and ts >= override_until


def price_shifted(
    targets: TargetTemps,
    ts: float,
    room: dict,
    settings: dict,
    price_signal: PriceSignal | None,
    *,
    presence_away: bool,
    room_vacant: bool,
) -> tuple[TargetTemps, tuple[float, float]]:
    """Shift targets with electricity price and return (shifted, (delta_heat, delta_cool))."""
    shift = float(room.get("price_shift") or 0.0)
    if price_signal is None or shift <= 0 or room.get("is_outdoor"):
        return targets, (0.0, 0.0)
    if not schedule_sets_target(ts, room, settings, presence_away=presence_away, room_vacant=room_vacant):
        return targets, (0.0, 0.0)
    shifted = apply_price_shift(targets, price_signal.direction_at(ts), shift)

    def delta(new: float | None, old: float | None) -> float:
        return round(new - old, 3) if new is not None and old is not None else 0.0

    return shifted, (delta(shifted.heat, targets.heat), delta(shifted.cool, targets.cool))


def make_target_resolver(
    schedule_blocks: dict | None,
    room: dict,
    settings: dict,
    hass: HomeAssistant | None = None,
    presence_away: bool = False,
    mold_prevention_delta: float = 0.0,
    block_temp_converter: Callable[[float], float] | None = None,
    room_vacant: bool = False,
    price_signal: PriceSignal | None = None,
) -> Callable[[float], TargetTemps]:
    """Create a sync target resolver function (schedule blocks pre-fetched).

    Returns TargetTemps. None values mean "force off".
    """
    comfort_heat = room.get("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT))
    comfort_cool = room.get("comfort_cool", DEFAULT_COMFORT_COOL)
    eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
    eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)
    override_until = room.get("override_until")
    override_temp = room.get("override_temp")
    vacation_until = settings.get("vacation_until")
    vacation_temp = settings.get("vacation_temp")
    presence_away_action = settings.get("presence_away_action", "eco")
    schedule_off_action = settings.get("schedule_off_action", "eco")
    presence_clears_override = bool(settings.get("presence_clears_override", False))

    converter = block_temp_converter
    if converter is None and hass is not None:
        from .temp_utils import ha_temp_to_celsius

        _hass = hass
        converter = lambda v: ha_temp_to_celsius(_hass, v)  # noqa: E731

    def resolver(ts: float) -> TargetTemps:
        targets = resolve_targets_at_time(
            ts,
            schedule_blocks,
            override_until,
            override_temp,
            vacation_until,
            vacation_temp,
            comfort_heat,
            comfort_cool,
            eco_heat,
            eco_cool,
            presence_away=presence_away,
            block_temp_converter=converter,
            presence_away_action=presence_away_action,
            schedule_off_action=schedule_off_action,
            presence_clears_override=presence_clears_override,
        )
        targets, _ = price_shifted(
            targets,
            ts,
            room,
            settings,
            price_signal,
            presence_away=presence_away,
            room_vacant=room_vacant,
        )
        return apply_mold_prevention_to_targets(
            targets,
            room,
            mold_prevention_delta,
        )

    return resolver


def apply_mold_prevention_to_targets(
    targets: TargetTemps,
    room: dict,
    mold_prevention_delta: float,
) -> TargetTemps:
    """Raise heating targets; restore eco targets when control is off."""
    if mold_prevention_delta <= 0:
        return targets
    eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
    eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)
    base_heat = targets.heat if targets.heat is not None else eco_heat
    return TargetTemps(
        heat=base_heat + mold_prevention_delta,
        cool=targets.cool if targets.cool is not None else eco_cool,
    )
