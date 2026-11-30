"""Tests for RoomMind voice/display enhancements: fan holdout, sleep occupancy guard, attributes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.roommind.climate import RoomMindComfortClimate
from custom_components.roommind.const import DOMAIN, ROOMMIND_CONTEXT_ID
from custom_components.roommind.managers.airflow_control_manager import AirflowControlManager
from custom_components.roommind.utils.target_resolution import prepare_control_target_plan


@pytest.mark.asyncio
async def test_airflow_manager_honors_manual_fan_turn_off_holdout():
    hass = MagicMock()
    hass.is_running = True
    hass.services.async_call = AsyncMock()

    fan_state = SimpleNamespace(
        state="on",
        attributes={"percentage": 30, "preset_modes": ["直吹风", "自然风"]},
        context=SimpleNamespace(parent_id=ROOMMIND_CONTEXT_ID),
    )
    hass.states.get = MagicMock(return_value=fan_state)

    mgr = AirflowControlManager(hass)
    room = {
        "airflow_devices": [
            {
                "entity_id": "fan.bedroom_circulator",
                "role": "circulation",
                "controllable": True,
                "control_enabled": True,
            }
        ]
    }
    first = await mgr.async_apply("wo_shi", room, mode="heating", mix_level=0.7)
    assert first[0]["last_service"] == "fan.turn_on"
    assert mgr._last_commanded_fan_on["fan.bedroom_circulator"] is True

    # Simulate external user turn-off (non-RoomMind context)
    hass.states.get = MagicMock(
        return_value=SimpleNamespace(
            state="off",
            attributes={"percentage": 0},
            context=SimpleNamespace(parent_id="voice-or-ui-user"),
        )
    )
    hass.services.async_call.reset_mock()
    second = await mgr.async_apply("wo_shi", room, mode="heating", mix_level=0.8)
    assert second[0]["skip_reason"] == "manual_override_holdout"
    hass.services.async_call.assert_not_called()

    mgr.clear_manual_holdout("fan.bedroom_circulator")
    third = await mgr.async_apply("wo_shi", room, mode="heating", mix_level=0.8)
    assert third[0]["skip_reason"] != "manual_override_holdout"


@pytest.mark.asyncio
async def test_sleep_protects_occupancy_vacant_setback():
    now_dt = datetime(2026, 11, 29, 23, 30, tzinfo=UTC)
    now_ts = now_dt.timestamp()
    hass = MagicMock()
    old_change = now_dt - timedelta(hours=2)
    occ_state = SimpleNamespace(state="off", last_changed=old_change)
    hass.states.get = MagicMock(return_value=occ_state)

    room = {
        "area_id": "wo_shi",
        "climate_mode": "heat_only",
        "comfort_heat": 23.0,
        "eco_heat": 17.0,
        "occupancy_sensors": ["binary_sensor.vp6_presence"],
        "occupancy_eco_enabled": True,
        "occupancy_eco_delay_minutes": 30,
        "night_mode_enabled": True,
        "quiet_hours": {"start": "23:00", "end": "07:00"},
    }
    settings = {"presence_enabled": False}

    plan_with_sleep = await prepare_control_target_plan(
        hass,
        room=room,
        settings=settings,
        now=now_ts,
        tonight_override="sleep",
        sleep_device_heating=True,
    )
    assert plan_with_sleep.occupancy_vacant is False
    assert plan_with_sleep.targets.heat == 23.0

    # Daytime with no sleep override allows vacant eco setback
    day_ts = datetime(2026, 11, 30, 14, 0, tzinfo=UTC).timestamp()
    plan_day = await prepare_control_target_plan(
        hass,
        room={**room, "night_mode_enabled": False},
        settings=settings,
        now=day_ts,
        tonight_override=None,
        sleep_device_heating=False,
    )
    assert plan_day.occupancy_vacant is True
    assert plan_day.targets.heat == 17.0


def test_comfort_entity_exposes_honest_estimated_hvac_action_and_sleep_phase():
    coordinator = MagicMock()
    coordinator.last_update_success = True
    coordinator.get_tonight_sleep_override = MagicMock(return_value="pre_warm")
    coordinator.hass.states.get = MagicMock(
        return_value=SimpleNamespace(state="heat", attributes={})
    )
    store = MagicMock()
    store.get_room.return_value = {
        "climate_mode": "heat_only",
        "climate_control_enabled": True,
        "devices": [{"entity_id": "climate.tcl_ac", "type": "ac"}],
    }
    store.get_settings.return_value = {"climate_control_active": True}
    coordinator.hass.data = {DOMAIN: {"store": store}}
    coordinator.data = {
        "rooms": {
            "wo_shi": {
                "mode": "heating",
                "current_temp": 23.1,
                "current_temp_raw": 23.1,
                "target_temp": 23.0,
                "heat_target": 23.0,
                "cool_target": 25.0,
                "observed_mode": None,
                "observation_status": "unknown",
                "dispatch_status": "sent",
                "thermal_load_status": {
                    "stage": "medium",
                    "load_fraction": 0.45,
                    "plume_delta_c": 6.0,
                    "source": "plume_heat_balance",
                    "confidence": "medium",
                },
            }
        }
    }
    entity = RoomMindComfortClimate(coordinator, "wo_shi")
    attrs = entity.extra_state_attributes
    assert entity.hvac_action is None
    assert attrs["observation_status"] == "unknown"
    assert attrs["estimated_hvac_action"] == "heating"
    assert attrs["thermal_load_stage"] == "medium"
    assert attrs["climate_mode"] == "heat_only"
    assert attrs["climate_control_enabled"] is True
    assert attrs["sleep_phase"] == "pre_warm"
