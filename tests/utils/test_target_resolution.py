"""Tests for pure room target resolution orchestration."""

from __future__ import annotations

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import UnitOfTemperature
from homeassistant.core import State
from homeassistant.util import dt as dt_util

from custom_components.roommind.const import TargetTemps
from custom_components.roommind.utils.target_resolution import (
    prepare_control_target_plan,
    resolve_room_targets,
)


def _target_plan_hass(*, person_state: str = "home", temperature_unit: str = UnitOfTemperature.CELSIUS):
    hass = MagicMock()
    hass.config.units.temperature_unit = temperature_unit
    person = State("person.test", person_state)
    hass.states.get.side_effect = lambda entity_id: person if entity_id == person.entity_id else None
    hass.services.async_call = AsyncMock()
    return hass


def test_expired_override_and_vacation_return_cleanup_intents() -> None:
    """Expired state is reported as cleanup intent while targets fall back."""
    result = resolve_room_targets(
        now=1_000.0,
        room={
            "area_id": "living_room",
            "comfort_heat": 21.0,
            "comfort_cool": 24.0,
            "eco_heat": 17.0,
            "eco_cool": 27.0,
            "override_temp": 25.0,
            "override_until": 900.0,
        },
        settings={
            "vacation_temp": 15.0,
            "vacation_until": 950.0,
        },
        presence_away=False,
        schedule_entity_id=None,
    )

    assert result.targets == TargetTemps(heat=21.0, cool=24.0)
    assert result.clear_expired_override is True
    assert result.clear_expired_vacation is True


def test_presence_clears_override_suppresses_but_does_not_clear_override() -> None:
    """Presence-away can pause an active override without deleting it."""
    result = resolve_room_targets(
        now=1_000.0,
        room={
            "area_id": "living_room",
            "comfort_heat": 21.0,
            "comfort_cool": 24.0,
            "eco_heat": 17.0,
            "eco_cool": 27.0,
            "override_temp": 25.0,
            "override_until": 2_000.0,
        },
        settings={
            "presence_clears_override": True,
            "presence_away_action": "eco",
        },
        presence_away=True,
        schedule_entity_id="schedule.living_room",
        schedule_state="off",
    )

    assert result.targets == TargetTemps(heat=17.0, cool=27.0)
    assert result.clear_expired_override is False
    assert result.clear_expired_vacation is False


@pytest.mark.asyncio
async def test_control_target_plan_keeps_current_and_future_mold_night_targets_aligned() -> None:
    """Mold recovery and night ramp are composed identically for now and MPC."""
    hass = _target_plan_hass(person_state="not_home")
    now = datetime(2026, 7, 27, 23, 0, tzinfo=dt_util.DEFAULT_TIME_ZONE).timestamp()
    room = {
        "comfort_heat": 21.0,
        "comfort_cool": 24.0,
        "eco_heat": 17.0,
        "eco_cool": 27.0,
        "sleep_temp_ramp_c": 1.0,
        "quiet_hours": {"start": "22:00", "end": "07:00"},
    }
    settings = {
        "presence_enabled": True,
        "presence_persons": ["person.test"],
        "presence_away_action": "off",
    }

    plan = await prepare_control_target_plan(
        hass,
        room,
        settings,
        mold_prevention_active=True,
        mold_prevention_delta=2.0,
        now=now,
    )

    assert plan.targets == TargetTemps(heat=18.0, cool=28.0)
    assert plan.resolver(now) == plan.targets
    assert plan.force_off is False
    assert plan.presence_away is True
    assert plan.night_active is True


@pytest.mark.asyncio
async def test_control_target_plan_ignores_inactive_mold_delta() -> None:
    """A stale/non-active prevention delta must not leak into target policy."""
    hass = _target_plan_hass(person_state="not_home")
    room = {
        "eco_heat": 17.0,
        "eco_cool": 27.0,
    }
    settings = {
        "presence_enabled": True,
        "presence_persons": ["person.test"],
        "presence_away_action": "off",
    }

    plan = await prepare_control_target_plan(
        hass,
        room,
        settings,
        mold_prevention_active=False,
        mold_prevention_delta=2.0,
        now=1_000.0,
    )

    assert plan.targets == TargetTemps(heat=None, cool=None)
    assert plan.resolver(1_000.0) == plan.targets
    assert plan.force_off is True


@pytest.mark.asyncio
async def test_control_target_plan_preserves_expired_state_cleanup_intents() -> None:
    hass = _target_plan_hass()
    room = {
        "comfort_heat": 21.0,
        "comfort_cool": 24.0,
        "override_temp": 25.0,
        "override_until": 900.0,
    }
    settings = {
        "vacation_temp": 15.0,
        "vacation_until": 950.0,
    }

    plan = await prepare_control_target_plan(hass, room, settings, now=1_000.0)

    assert plan.targets == TargetTemps(heat=21.0, cool=24.0)
    assert plan.clear_expired_override is True
    assert plan.clear_expired_vacation is True


@pytest.mark.asyncio
async def test_control_target_plan_converts_current_and_future_schedule_targets() -> None:
    """Current state attributes and prefetched blocks use the same HA unit conversion."""
    hass = _target_plan_hass(temperature_unit=UnitOfTemperature.FAHRENHEIT)
    schedule_entity_id = "schedule.living_room"
    schedule_state = State(schedule_entity_id, "on", {"temperature": 68.0})
    hass.states.get.side_effect = lambda entity_id: schedule_state if entity_id == schedule_entity_id else None
    blocks = {
        day: [
            {
                "from": "00:00:00",
                "to": "23:59:59",
                "data": {"temperature": 68.0},
            }
        ]
        for day in ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    }
    hass.services.async_call = AsyncMock(return_value={schedule_entity_id: blocks})
    now = datetime(2026, 7, 27, 12, 0).timestamp()
    room = {
        "schedules": [{"entity_id": schedule_entity_id}],
        "comfort_heat": 70.0,
        "comfort_cool": 75.0,
    }

    plan = await prepare_control_target_plan(hass, room, {}, now=now)

    assert plan.targets.heat == pytest.approx(20.0)
    assert plan.targets.cool == pytest.approx(20.0)
    assert plan.resolver(now).heat == pytest.approx(plan.targets.heat)
    assert plan.resolver(now).cool == pytest.approx(plan.targets.cool)


def _night_room() -> dict:
    return {
        "area_id": "wo_shi",
        "comfort_heat": 24.0,
        "comfort_cool": 25.0,
        "eco_heat": 19.0,
        "eco_cool": 27.0,
        "occupancy_eco_enabled": True,
        "occupancy_eco_delay_minutes": 15,
        "occupancy_off_delay_minutes": 30,
        "occupancy_sensors": ["binary_sensor.es5"],
        "night_mode_enabled": True,
        "quiet_hours": {"start": "22:00", "end": "07:00"},
        "sleep_prewarm_minutes": 30,
        "sleep_prewake_minutes": 30,
    }


def _hass_with_states(states: dict[str, State]) -> MagicMock:
    hass = MagicMock()
    hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    hass.states.get.side_effect = states.get
    hass.services.async_call = AsyncMock()
    return hass


def _timed_binary_state(entity_id: str, value: str, changed_at: datetime) -> MagicMock:
    st = MagicMock()
    st.entity_id = entity_id
    st.state = value
    st.attributes = {}
    st.last_changed = changed_at
    return st


@pytest.mark.asyncio
@pytest.mark.parametrize("clock_hour,clock_min", [(21, 30), (22, 30)])
async def test_overtime_empty_room_stays_off_during_clock_prewarm_and_sleep(clock_hour: int, clock_min: int) -> None:
    """Room empty since morning must not auto-start at 21:30/22:00 from clock rules alone."""
    tz = dt_util.DEFAULT_TIME_ZONE
    left_at = datetime(2026, 12, 21, 7, 30, tzinfo=tz)
    now = datetime(2026, 12, 21, clock_hour, clock_min, tzinfo=tz).timestamp()
    hass = _hass_with_states({"binary_sensor.es5": _timed_binary_state("binary_sensor.es5", "off", left_at)})

    plan = await prepare_control_target_plan(hass, _night_room(), {}, now=now)

    assert plan.occupancy_vacant is True
    assert plan.targets == TargetTemps(heat=None, cool=None)
    assert plan.force_off is True


@pytest.mark.asyncio
async def test_normal_sleep_dropout_and_late_night_quiet_sleeper_stay_protected() -> None:
    """Brief dropout at bedtime and long stillness after entering bed remain protected."""
    tz = dt_util.DEFAULT_TIME_ZONE
    room = _night_room()

    # Case 1: dropped off 20 min before 22:30 (22:10 >= 21:30 window start)
    st_brief = _timed_binary_state("binary_sensor.es5", "off", datetime(2026, 12, 21, 22, 10, tzinfo=tz))
    plan_brief = await prepare_control_target_plan(
        _hass_with_states({"binary_sensor.es5": st_brief}),
        room,
        {},
        now=datetime(2026, 12, 21, 22, 30, tzinfo=tz).timestamp(),
    )
    assert plan_brief.occupancy_vacant is False
    assert plan_brief.targets == TargetTemps(heat=24.0, cool=25.0)

    # Case 2: next morning 01:00, quiet since 22:05 (175 min off, but after 21:30 pre-warm start)
    st_deep = _timed_binary_state("binary_sensor.es5", "off", datetime(2026, 12, 21, 22, 5, tzinfo=tz))
    plan_deep = await prepare_control_target_plan(
        _hass_with_states({"binary_sensor.es5": st_deep}),
        room,
        {},
        now=datetime(2026, 12, 22, 1, 0, tzinfo=tz).timestamp(),
    )
    assert plan_deep.occupancy_vacant is False
    assert plan_deep.targets == TargetTemps(heat=24.0, cool=25.0)


@pytest.mark.asyncio
async def test_explicit_override_blanket_or_entity_still_protects_empty_room() -> None:
    """Manual tonight_override, heating blanket, or explicit sleep trigger still pre-warm."""
    tz = dt_util.DEFAULT_TIME_ZONE
    left_at = datetime(2026, 12, 21, 7, 30, tzinfo=tz)
    now = datetime(2026, 12, 21, 21, 30, tzinfo=tz).timestamp()
    room = _night_room()
    hass = _hass_with_states({"binary_sensor.es5": _timed_binary_state("binary_sensor.es5", "off", left_at)})

    plan_override = await prepare_control_target_plan(hass, room, {}, now=now, tonight_override="pre_warm")
    assert plan_override.occupancy_vacant is False
    assert plan_override.targets == TargetTemps(heat=24.0, cool=25.0)

    plan_blanket = await prepare_control_target_plan(hass, room, {}, now=now, sleep_device_heating=True)
    assert plan_blanket.occupancy_vacant is False
    assert plan_blanket.targets == TargetTemps(heat=24.0, cool=25.0)

    room_entity = {**room, "sleep_trigger_mode": "either", "sleep_trigger_entity": "input_boolean.sleep"}
    hass_entity = _hass_with_states(
        {
            "binary_sensor.es5": _timed_binary_state("binary_sensor.es5", "off", left_at),
            "input_boolean.sleep": _timed_binary_state("input_boolean.sleep", "on", left_at),
        }
    )
    plan_entity = await prepare_control_target_plan(hass_entity, room_entity, {}, now=now)
    assert plan_entity.occupancy_vacant is False
    assert plan_entity.targets == TargetTemps(heat=24.0, cool=25.0)


@pytest.mark.asyncio
async def test_mold_prevention_mode_scoping_and_reason_codes() -> None:
    """critical_only blocks warning restarts on schedule_off; critical still overrides."""
    tz = dt_util.DEFAULT_TIME_ZONE
    now = datetime(2026, 12, 21, 7, 10, tzinfo=tz).timestamp()
    sched = State("schedule.wo_shi", "off")
    hass = _hass_with_states({"schedule.wo_shi": sched})
    room = {
        "area_id": "wo_shi",
        "eco_heat": 19.0,
        "eco_cool": 27.0,
        "schedules": [{"entity_id": "schedule.wo_shi"}],
    }
    settings = {"schedule_off_action": "off", "mold_prevention_mode": "critical_only"}

    plan_warn = await prepare_control_target_plan(
        hass,
        room,
        settings,
        mold_prevention_active=True,
        mold_prevention_delta=2.0,
        mold_risk_level="warning",
        now=now,
    )
    assert plan_warn.force_off is True
    assert plan_warn.reason_code == "schedule_off"

    plan_crit = await prepare_control_target_plan(
        hass,
        room,
        settings,
        mold_prevention_active=True,
        mold_prevention_delta=2.0,
        mold_risk_level="critical",
        now=now,
    )
    assert plan_crit.force_off is False
    assert plan_crit.targets.heat == 21.0
    assert plan_crit.reason_code == "mold_critical"

    # occupied_only must also stay off when the schedule is off
    plan_occ = await prepare_control_target_plan(
        hass,
        room,
        {"schedule_off_action": "off", "mold_prevention_mode": "occupied_only"},
        mold_prevention_active=True,
        mold_prevention_delta=2.0,
        mold_risk_level="critical",
        now=now,
    )
    assert plan_occ.force_off is True
    assert plan_occ.reason_code == "schedule_off"
