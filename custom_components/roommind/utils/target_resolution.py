"""Room target resolution orchestration.

This module owns the priority chain for room setpoints while keeping Home
Assistant side effects outside the resolution logic.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from ..const import (
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    SCHEDULE_STATE_ON,
    TargetTemps,
)
from .night_utils import (
    apply_sleep_ramp_to_targets,
    resolve_sleep_phase,
    resolve_sleep_window_start,
    wrap_target_resolver_for_sleep_ramp,
)
from .presence_utils import (
    is_presence_away,
    is_room_deep_vacant,
    is_room_vacant,
    is_room_vacant_since_before,
)
from .price_utils import PriceSignal
from .schedule_utils import (
    apply_mold_prevention_to_targets,
    get_active_schedule_entity,
    make_target_resolver,
    price_shifted,
    read_schedule_blocks,
    resolve_targets_at_time,
    resolve_targets_from_schedule_data,
)
from .temp_utils import ha_temp_to_celsius


@dataclass(frozen=True)
class TargetResolutionResult:
    """Resolved room targets plus cleanup intents for expired stored state."""

    targets: TargetTemps
    clear_expired_override: bool = False
    clear_expired_vacation: bool = False
    occupancy_vacant: bool = False
    price_level: str | None = None
    price_shift_heat: float = 0.0
    price_shift_cool: float = 0.0
    reason_code: str = "comfort"


@dataclass(frozen=True, slots=True)
class ControlTargetPlan:
    """Effective Target Plan with current and future targets from one policy chain."""

    targets: TargetTemps
    resolver: Callable[[float], TargetTemps]
    force_off: bool
    presence_away: bool
    night_active: bool
    resolved_at: float
    sleep_phase: str = "day"
    sleep_trigger_source: str = "none"
    effective_sleep_ramp_c: float = 0.0
    coupled_offset_active: bool = False
    clear_expired_override: bool = False
    clear_expired_vacation: bool = False
    occupancy_vacant: bool = False
    price_level: str | None = None
    price_shift_heat: float = 0.0
    price_shift_cool: float = 0.0
    reason_code: str = "comfort"


def _cap_vacant(room: dict[str, Any], targets: TargetTemps) -> TargetTemps:
    """Cap schedule/comfort targets at Eco when an occupancy-eco room is vacant."""
    eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
    eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)
    return TargetTemps(
        heat=min(targets.heat, eco_heat) if targets.heat is not None else None,
        cool=max(targets.cool, eco_cool) if targets.cool is not None else None,
    )


def _is_sleep_trigger_active(hass: HomeAssistant, entity_id: str | None) -> bool:
    if not entity_id:
        return False
    st = hass.states.get(entity_id)
    if st is None:
        return False
    return str(st.state).strip().lower() in {"on", "home", "sleeping", "true"}


async def prepare_control_target_plan(
    hass: HomeAssistant,
    room: dict[str, Any],
    settings: dict[str, Any],
    *,
    schedule_blocks_cache: dict[str, dict] | None = None,
    mold_prevention_active: bool = False,
    mold_prevention_delta: float = 0.0,
    mold_risk_level: str = "ok",
    mold_prevention_mode: str | None = None,
    now: float | None = None,
    tonight_override: str | None = None,
    sleep_device_heating: bool = False,
    price_signal: PriceSignal | None = None,
) -> ControlTargetPlan:
    """Resolve effective current and future targets through one policy chain.

    Capture Home Assistant state and schedule data before composing target
    policy. Immediate control and the MPC horizon then share mold, presence,
    unit-conversion, and night-ramp semantics.
    """
    schedule_entity_id = get_active_schedule_entity(hass, room)
    schedule_blocks = (
        await read_schedule_blocks(hass, schedule_entity_id, cache=schedule_blocks_cache)
        if schedule_entity_id
        else None
    )
    resolved_at = time.time() if now is None else now
    presence_away = not room.get("ignore_presence", False) and is_presence_away(hass, room, settings)
    resolved_local_time = datetime.fromtimestamp(resolved_at, tz=dt_util.DEFAULT_TIME_ZONE)
    trigger_entity_on = _is_sleep_trigger_active(hass, room.get("sleep_trigger_entity"))
    phase_status = resolve_sleep_phase(
        room,
        now=resolved_local_time,
        trigger_entity_on=trigger_entity_on,
        tonight_override=tonight_override,
    )
    raw_occupancy_vacant = is_room_vacant(hass, room, resolved_at)
    raw_occupancy_deep_vacant = is_room_deep_vacant(hass, room, resolved_at)
    # Clock-based sleep protection prevents mmWave dropouts for someone already
    # in bed, but must not auto-start an empty bedroom on overtime/travel nights.
    sleep_window_start = resolve_sleep_window_start(room, now=resolved_local_time)
    clock_sleep_blocked_by_vacancy = phase_status.trigger_source == "clock" and is_room_vacant_since_before(
        hass,
        room,
        reference_ts=sleep_window_start.timestamp() if sleep_window_start is not None else resolved_at,
        min_vacant_minutes=120.0,
    )
    sleep_protects_occupancy = bool(
        tonight_override in ("pre_warm", "sleep")
        or sleep_device_heating
        or (
            not clock_sleep_blocked_by_vacancy
            and (phase_status.night_active or phase_status.phase in ("pre_warm", "sleep"))
        )
    )
    occupancy_vacant = raw_occupancy_vacant and not sleep_protects_occupancy
    occupancy_deep_vacant = raw_occupancy_deep_vacant and not sleep_protects_occupancy
    state = hass.states.get(schedule_entity_id) if schedule_entity_id else None

    def converter(value: float) -> float:
        return ha_temp_to_celsius(hass, value)

    base = resolve_room_targets(
        now=resolved_at,
        room=room,
        settings=settings,
        presence_away=presence_away,
        schedule_entity_id=schedule_entity_id,
        schedule_state=state.state if state is not None else None,
        schedule_attributes=dict(state.attributes) if state is not None else None,
        schedule_blocks=schedule_blocks,
        block_temp_converter=converter,
        room_vacant=occupancy_vacant,
        room_deep_vacant=occupancy_deep_vacant,
    )

    effective_mold_mode = mold_prevention_mode or settings.get("mold_prevention_mode") or "always"
    base_is_off = base.targets.heat is None and base.targets.cool is None
    if not mold_prevention_active or effective_mold_mode == "off":
        effective_mold_delta = 0.0
    elif effective_mold_mode == "critical_only":
        effective_mold_delta = mold_prevention_delta if mold_risk_level == "critical" else 0.0
    elif effective_mold_mode == "occupied_only":
        effective_mold_delta = (
            mold_prevention_delta
            if (not presence_away and not occupancy_deep_vacant and not base_is_off)
            else 0.0
        )
    else:
        effective_mold_delta = mold_prevention_delta

    shifted_targets, (shift_heat, shift_cool) = price_shifted(
        base.targets,
        resolved_at,
        room,
        settings,
        price_signal,
        presence_away=presence_away,
        room_vacant=occupancy_vacant,
    )
    targets = apply_mold_prevention_to_targets(shifted_targets, room, effective_mold_delta)
    resolver = make_target_resolver(
        schedule_blocks,
        room,
        settings,
        presence_away=presence_away,
        mold_prevention_delta=effective_mold_delta,
        block_temp_converter=converter,
        room_vacant=occupancy_vacant,
        price_signal=price_signal,
    )

    night_active = phase_status.night_active
    sleep_ramp_c = max(0.0, float(room.get("sleep_temp_ramp_c") or 0.0))
    coupled_offset_c = max(0.0, float(room.get("sleep_coupled_offset_c") or 0.0))
    coupled_offset_active = bool(
        phase_status.phase == "sleep" and coupled_offset_c > 0 and sleep_device_heating
    )
    effective_sleep_ramp_c = (
        sleep_ramp_c + (coupled_offset_c if coupled_offset_active else 0.0)
        if phase_status.phase == "sleep"
        else 0.0
    )
    # Coupled sleep-device offsets (e.g., heated blanket) only reduce heating demand;
    # never push cooling targets upward.
    effective_cool_ramp_c = sleep_ramp_c if phase_status.phase == "sleep" else 0.0
    if phase_status.phase == "sleep" and (effective_sleep_ramp_c > 0 or effective_cool_ramp_c > 0):
        targets = apply_sleep_ramp_to_targets(targets, effective_sleep_ramp_c, cool_ramp_c=effective_cool_ramp_c)
        resolver = wrap_target_resolver_for_sleep_ramp(
            resolver, effective_sleep_ramp_c, cool_ramp_c=effective_cool_ramp_c
        )

    if effective_mold_delta > 0 and (base_is_off or targets.heat != shifted_targets.heat):
        reason_code = "mold_critical" if mold_risk_level == "critical" else "mold_prevention"
    elif clock_sleep_blocked_by_vacancy and occupancy_deep_vacant:
        reason_code = "sleep_empty_blocked"
    elif coupled_offset_active and targets.heat is not None:
        reason_code = "coupled_blanket"
    elif phase_status.phase == "sleep" and (effective_sleep_ramp_c > 0 or effective_cool_ramp_c > 0):
        reason_code = "sleep_ramp"
    else:
        reason_code = base.reason_code

    return ControlTargetPlan(
        targets=targets,
        resolver=resolver,
        force_off=targets.heat is None and targets.cool is None,
        presence_away=presence_away,
        night_active=night_active,
        resolved_at=resolved_at,
        sleep_phase=phase_status.phase,
        sleep_trigger_source=phase_status.trigger_source,
        effective_sleep_ramp_c=round(effective_sleep_ramp_c, 2),
        coupled_offset_active=coupled_offset_active,
        clear_expired_override=base.clear_expired_override,
        clear_expired_vacation=base.clear_expired_vacation,
        occupancy_vacant=occupancy_vacant,
        price_level=price_signal.level_at(resolved_at) if price_signal is not None else None,
        price_shift_heat=shift_heat,
        price_shift_cool=shift_cool,
        reason_code=reason_code,
    )


def resolve_room_targets(
    *,
    now: float,
    room: dict[str, Any],
    settings: dict[str, Any],
    presence_away: bool,
    schedule_entity_id: str | None,
    schedule_state: str | None = None,
    schedule_attributes: dict[str, Any] | None = None,
    schedule_blocks: dict[str, Any] | None = None,
    block_temp_converter: Callable[[float], float] | None = None,
    room_vacant: bool = False,
    room_deep_vacant: bool = False,
) -> TargetResolutionResult:
    """Resolve room heat/cool targets and report expired-state cleanup intents."""
    comfort_heat = room.get("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT))
    comfort_cool = room.get("comfort_cool", DEFAULT_COMFORT_COOL)
    eco_heat = room.get("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
    eco_cool = room.get("eco_cool", DEFAULT_ECO_COOL)

    override_temp = room.get("override_temp")
    override_until = room.get("override_until")
    clear_expired_override = override_temp is not None and override_until is not None and now >= override_until
    if clear_expired_override:
        override_temp = None
        override_until = None

    vacation_until = settings.get("vacation_until")
    clear_expired_vacation = vacation_until is not None and now >= vacation_until
    if clear_expired_vacation:
        vacation_until = None

    def resolve_with_blocks(blocks: dict[str, Any] | None) -> TargetTemps:
        return resolve_targets_at_time(
            now,
            blocks,
            override_until,
            override_temp,
            vacation_until,
            settings.get("vacation_temp"),
            comfort_heat,
            comfort_cool,
            eco_heat,
            eco_cool,
            presence_away=presence_away,
            block_temp_converter=block_temp_converter,
            presence_away_action=settings.get("presence_away_action", "eco"),
            schedule_off_action=settings.get("schedule_off_action", "eco"),
            presence_clears_override=bool(settings.get("presence_clears_override", False)),
        )

    override_active = override_temp is not None and (override_until is None or now < override_until)
    override_suppressed = presence_away and bool(settings.get("presence_clears_override", False))
    vacation_active = vacation_until is not None and now < vacation_until and settings.get("vacation_temp") is not None
    if (override_active and not override_suppressed) or vacation_active or presence_away:
        targets = resolve_with_blocks(None)
        if override_active and not override_suppressed:
            reason = "override"
        elif vacation_active:
            reason = "vacation"
        else:
            reason = "presence_away"
        return TargetResolutionResult(targets, clear_expired_override, clear_expired_vacation, reason_code=reason)

    if not schedule_entity_id:
        targets = resolve_with_blocks(None)
        reason = "comfort"
        if room_deep_vacant:
            targets = TargetTemps(heat=None, cool=None)
            reason = "occupancy_deep_vacant"
        elif room_vacant:
            targets = _cap_vacant(room, targets)
            reason = "occupancy_vacant"
        return TargetResolutionResult(
            targets,
            clear_expired_override,
            clear_expired_vacation,
            occupancy_vacant=room_vacant or room_deep_vacant,
            reason_code=reason,
        )

    state_unavailable = schedule_state is None or schedule_state in ("unavailable", "unknown")
    if state_unavailable:
        targets = resolve_with_blocks(schedule_blocks) if schedule_blocks is not None else resolve_with_blocks(None)
        reason = "schedule_fallback"
        if room_deep_vacant:
            targets = TargetTemps(heat=None, cool=None)
            reason = "occupancy_deep_vacant"
        elif room_vacant:
            targets = _cap_vacant(room, targets)
            reason = "occupancy_vacant"
        return TargetResolutionResult(
            targets,
            clear_expired_override,
            clear_expired_vacation,
            occupancy_vacant=room_vacant or room_deep_vacant,
            reason_code=reason,
        )

    if schedule_state == SCHEDULE_STATE_ON:
        if schedule_blocks is not None:
            targets = resolve_with_blocks(schedule_blocks)
        else:
            targets = resolve_targets_from_schedule_data(
                schedule_attributes or {},
                comfort_heat,
                comfort_cool,
                block_temp_converter,
            )
        reason = "schedule"
        if room_deep_vacant:
            targets = TargetTemps(heat=None, cool=None)
            reason = "occupancy_deep_vacant"
        elif room_vacant:
            targets = _cap_vacant(room, targets)
            reason = "occupancy_vacant"
        return TargetResolutionResult(
            targets,
            clear_expired_override,
            clear_expired_vacation,
            occupancy_vacant=room_vacant or room_deep_vacant,
            reason_code=reason,
        )

    if settings.get("schedule_off_action", "eco") == "off":
        targets = TargetTemps(heat=None, cool=None)
        reason = "schedule_off"
    else:
        targets = TargetTemps(heat=eco_heat, cool=eco_cool)
        reason = "schedule_eco"
    return TargetResolutionResult(targets, clear_expired_override, clear_expired_vacation, reason_code=reason)
