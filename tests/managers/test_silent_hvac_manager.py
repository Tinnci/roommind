"""Tests for SilentHvacManager mutual sync and NightModeManager 24/7 beeper mute."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.roommind.const import ROOMMIND_CONTEXT_ID
from custom_components.roommind.managers.night_mode_manager import NightModeManager
from custom_components.roommind.managers.silent_hvac_manager import SilentHvacManager


def _make_state(entity_id: str, state: str, **attrs):
    return SimpleNamespace(entity_id=entity_id, state=state, attributes=attrs)


def _make_hass(states: dict[str, object], registry_entries: list[object]):
    ent_by_id = {entry.entity_id: entry for entry in registry_entries}
    ent_reg = MagicMock()
    ent_reg.async_get.side_effect = ent_by_id.get

    hass = MagicMock()
    hass.states = MagicMock()
    hass.states.get.side_effect = states.get
    hass.services = MagicMock()
    hass.services.async_call = AsyncMock()
    return hass, ent_reg, registry_entries


@pytest.mark.asyncio
async def test_silent_hvac_syncs_sibling_beep_policy_and_restores_when_managed():
    """Enabling silent HVAC selects always_silent; turning it off restores managed selects."""
    climate_entry = SimpleNamespace(
        entity_id="climate.bedroom_ac",
        device_id="dev-1",
        disabled_by=None,
        translation_key=None,
        unique_id="tid1_climate",
    )
    select_entry = SimpleNamespace(
        entity_id="select.bedroom_ac_beep_policy",
        device_id="dev-1",
        disabled_by=None,
        translation_key="beep_policy",
        unique_id="tid1_beep_policy",
    )
    states = {
        "climate.bedroom_ac": _make_state(
            "climate.bedroom_ac",
            "off",
            silent_control_supported=True,
            beep_policy="always_on",
        ),
        "select.bedroom_ac_beep_policy": _make_state(
            "select.bedroom_ac_beep_policy",
            "always_on",
            options=["always_on", "silent_automations", "always_silent"],
        ),
    }
    hass, ent_reg, entries = _make_hass(states, [climate_entry, select_entry])
    manager = SilentHvacManager(hass)
    room = {"acs": ["climate.bedroom_ac"]}

    with (
        patch("custom_components.roommind.managers.silent_hvac_manager.er.async_get", return_value=ent_reg),
        patch(
            "custom_components.roommind.managers.silent_hvac_manager.er.async_entries_for_device",
            side_effect=lambda _r, dev_id: [e for e in entries if e.device_id == dev_id],
        ),
        patch("custom_components.roommind.managers.silent_hvac_manager.time.monotonic", side_effect=[100.0, 250.0]),
    ):
        effective = await manager.async_sync_room("bedroom", room, room_silent=True)
        assert effective is True
        hass.services.async_call.assert_awaited_once()
        args, kwargs = hass.services.async_call.await_args
        assert args[:3] == (
            "select",
            "select_option",
            {"entity_id": "select.bedroom_ac_beep_policy", "option": "always_silent"},
        )
        assert kwargs["context"].parent_id == ROOMMIND_CONTEXT_ID

        # Simulate select reflecting always_silent, then RoomMind toggle turning OFF
        states["select.bedroom_ac_beep_policy"] = _make_state(
            "select.bedroom_ac_beep_policy",
            "always_silent",
            options=["always_on", "silent_automations", "always_silent"],
        )
        states["climate.bedroom_ac"] = _make_state(
            "climate.bedroom_ac",
            "off",
            silent_control_supported=True,
            beep_policy="always_silent",
        )
        effective_after = await manager.async_sync_room("bedroom", room, room_silent=False)
        assert effective_after is True  # AC still reports always_silent for this cycle
        assert hass.services.async_call.await_count == 2
        args2, _ = hass.services.async_call.await_args
        assert args2[:3] == (
            "select",
            "select_option",
            {"entity_id": "select.bedroom_ac_beep_policy", "option": "always_on"},
        )


@pytest.mark.asyncio
async def test_silent_hvac_leaves_manually_configured_always_silent_untouched():
    """If user set AC beep_policy=always_silent manually, room_silent=False preserves it."""
    climate_entry = SimpleNamespace(
        entity_id="climate.bedroom_ac",
        device_id="dev-1",
        disabled_by=None,
        translation_key=None,
        unique_id="tid1_climate",
    )
    select_entry = SimpleNamespace(
        entity_id="select.bedroom_ac_beep_policy",
        device_id="dev-1",
        disabled_by=None,
        translation_key="beep_policy",
        unique_id="tid1_beep_policy",
    )
    states = {
        "climate.bedroom_ac": _make_state(
            "climate.bedroom_ac",
            "cool",
            silent_control_supported=True,
            beep_policy="always_silent",
        ),
        "select.bedroom_ac_beep_policy": _make_state(
            "select.bedroom_ac_beep_policy",
            "always_silent",
            options=["always_on", "silent_automations", "always_silent"],
        ),
    }
    hass, ent_reg, entries = _make_hass(states, [climate_entry, select_entry])
    manager = SilentHvacManager(hass)

    with (
        patch("custom_components.roommind.managers.silent_hvac_manager.er.async_get", return_value=ent_reg),
        patch(
            "custom_components.roommind.managers.silent_hvac_manager.er.async_entries_for_device",
            side_effect=lambda _r, dev_id: [e for e in entries if e.device_id == dev_id],
        ),
    ):
        effective = await manager.async_sync_room("bedroom", {"acs": ["climate.bedroom_ac"]}, room_silent=False)

    assert effective is True
    hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_night_mode_manager_keeps_beeper_muted_24x7_without_sunrise_restore():
    """With silent_hvac=True, beeper stays off at daytime/sunrise while display restores."""
    states = {
        "switch.ac_beep": _make_state("switch.ac_beep", "on"),
        "switch.ac_display": _make_state("switch.ac_display", "on"),
    }
    hass, _reg, _entries = _make_hass(states, [])
    mgr = NightModeManager(hass)
    room = {
        "night_controls": [
            {"entity_id": "switch.ac_display", "role": "indicator_light", "restore_after_night": True},
            {"entity_id": "switch.ac_beep", "role": "beeper", "restore_after_night": True},
        ]
    }

    # Nighttime (even before AC side catches up): both turn off; only display saves restore value
    statuses_night = await mgr.async_apply("bedroom", room, active=True, silent_hvac=True)
    assert [s["entity_id"] for s in statuses_night] == ["switch.ac_beep", "switch.ac_display"]
    assert hass.services.async_call.await_count == 2

    # Sunrise / daytime: display turns ON, beeper stays muted (no turn_on on switch.ac_beep!)
    hass.services.async_call.reset_mock()
    states["switch.ac_beep"] = _make_state("switch.ac_beep", "off")
    states["switch.ac_display"] = _make_state("switch.ac_display", "off")
    statuses_day = await mgr.async_apply("bedroom", room, active=False, silent_hvac=True)
    by_eid = {s["entity_id"]: s for s in statuses_day}
    assert by_eid["switch.ac_display"]["target_value"] == "on"
    assert by_eid["switch.ac_beep"]["target_value"] == "off"
    assert by_eid["switch.ac_beep"]["outcome"] == "observed"
    hass.services.async_call.assert_awaited_once()
    call_args, _ = hass.services.async_call.await_args
    assert call_args[:3] == ("switch", "turn_on", {"entity_id": "switch.ac_display"})

    # Generic non-TCL beeper turned back ON physically during daytime -> RoomMind re-mutes it
    hass.services.async_call.reset_mock()
    states["switch.ac_beep"] = _make_state("switch.ac_beep", "on")
    states["switch.ac_display"] = _make_state("switch.ac_display", "on")
    statuses_remute = await mgr.async_apply("bedroom", room, active=False, silent_hvac=True)
    by_eid = {s["entity_id"]: s for s in statuses_remute}
    assert by_eid["switch.ac_beep"]["target_value"] == "off"
    hass.services.async_call.assert_awaited_once()
    call_args, _ = hass.services.async_call.await_args
    assert call_args[:3] == ("switch", "turn_off", {"entity_id": "switch.ac_beep"})


def test_cleanup_orphaned_entities_preserves_roommind_silent_hvac():
    """Global switch.roommind_silent_hvac must not be deleted by startup orphan cleanup."""
    from custom_components.roommind.const import DOMAIN
    from custom_components.roommind.coordinator import RoomMindCoordinator

    coord = object.__new__(RoomMindCoordinator)
    store = MagicMock()
    store.get_rooms.return_value = {}
    coord.hass = MagicMock()
    coord.hass.data = {DOMAIN: {"store": store}}

    silent_entry = SimpleNamespace(unique_id=f"{DOMAIN}_silent_hvac", entity_id="switch.roommind_silent_hvac")
    registry = MagicMock()
    registry.entities = {silent_entry.entity_id: silent_entry}

    with patch("homeassistant.helpers.entity_registry.async_get", return_value=registry):
        coord.cleanup_orphaned_entities()

    registry.async_remove.assert_not_called()
