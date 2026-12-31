"""Tests for Follow-the-Thermostat / AC Remote setpoint tracking."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from homeassistant.const import ATTR_DOMAIN, ATTR_SERVICE, EVENT_CALL_SERVICE

from custom_components.roommind.const import (
    DEVICE_SETPOINT_MODE_REPORT_SECONDS,
    DEVICE_SETPOINT_SETTLE_SECONDS,
    ROOMMIND_CONTEXT_ID,
)
from custom_components.roommind.managers.device_setpoint_tracker import (
    DeviceSetpointTracker,
    _as_float,
    _mode_switched_to,
)


def test_tracker_ignores_roommind_echo_and_detects_external_change() -> None:
    """RoomMind's own sent setpoints are ignored while manual changes trigger adoption."""
    now = [100.0]
    tracker = DeviceSetpointTracker(lambda: now[0])

    # Baseline observation at 21.0
    assert tracker.observe("climate.ac", "heat", {"temperature": 21.0}, 0.25, 0.5) == {}

    # RoomMind commands 23.0 -> device echoes 23.0 -> no external override
    now[0] += 5.0
    tracker.note_command("climate.ac", "set_temperature", {"temperature": 23.0})
    assert tracker.observe("climate.ac", "heat", {"temperature": 23.0}, 0.25, 0.5) == {}

    # External remote changes setpoint from 23.0 -> 20.5 -> detected!
    now[0] += 30.0
    changes = tracker.observe("climate.ac", "heat", {"temperature": 20.5}, 0.25, 0.5)
    assert changes == {"temperature": (23.0, 20.5)}


def test_helpers_handle_invalid_floats_and_mode_switches() -> None:
    assert _as_float("bad") is None
    assert _as_float(None) is None
    assert _as_float("22.5") == 22.5
    assert _mode_switched_to("turn_off", {}, "heat") == "off"
    assert _mode_switched_to("turn_off", {}, "off") is None
    assert _mode_switched_to("turn_on", {}, "off") == "*on"
    assert _mode_switched_to("turn_on", {}, "cool") is None
    assert _mode_switched_to("set_hvac_mode", {"hvac_mode": "cool"}, "heat") == "cool"
    assert _mode_switched_to("set_hvac_mode", {"hvac_mode": "heat"}, "heat") is None


def test_tracker_mode_switch_settling_forget_and_prune() -> None:
    now = [100.0]
    tracker = DeviceSetpointTracker(lambda: now[0])
    assert tracker.observe("climate.ac", "off", {"temperature": 20.0}, 0.25, 0.5) == {}

    # RoomMind switches off -> heat; restored setpoint before and briefly after mode shows is suppressed
    tracker.note_command("climate.ac", "set_hvac_mode", {"hvac_mode": "heat"}, switch_to="heat")
    now[0] += 2.0
    assert tracker.observe("climate.ac", "off", {"temperature": 24.0}, 0.25, 0.5) == {}
    now[0] += 2.0
    assert tracker.observe("climate.ac", "heat", {"temperature": 25.0}, 0.25, 0.5) == {}
    # Repeated send while unshown should not reset or break settling
    now[0] += DEVICE_SETPOINT_MODE_REPORT_SECONDS + 1.0
    assert tracker.observe("climate.ac", "heat", {"temperature": 22.0}, 0.25, 0.5) == {"temperature": (25.0, 22.0)}

    # After settle window, ignore non-numeric attrs and detect changes normally
    now[0] += DEVICE_SETPOINT_SETTLE_SECONDS + 1.0
    assert tracker.observe("climate.ac", "heat", {"temperature": None}, 0.25, 0.5) == {}
    tracker.forget_readings("climate.ac")
    assert tracker.observe("climate.ac", "heat", {"temperature": 19.0}, 0.25, 0.5) == {}

    tracker.note_command("climate.other", "set_temperature", {"temperature": 21.0})
    tracker.prune({"climate.ac"})
    assert "climate.other" not in tracker._switch
    assert ("climate.other", "temperature") not in tracker._sent


def test_tracker_async_track_filters_context_and_records_commands() -> None:
    now = [100.0]
    tracker = DeviceSetpointTracker(lambda: now[0])
    captured: dict = {}
    unsub_mock = MagicMock()

    def fake_listen(event_type, handler, *, event_filter=None):
        assert event_type == EVENT_CALL_SERVICE
        captured["handler"] = handler
        captured["filter"] = event_filter
        return unsub_mock

    hass = MagicMock()
    hass.bus.async_listen.side_effect = fake_listen
    hass.states.get.return_value = SimpleNamespace(state="off")

    assert tracker.async_track(hass) is unsub_mock
    assert captured["filter"]({ATTR_DOMAIN: "climate"}) is True
    assert captured["filter"]({ATTR_DOMAIN: "light"}) is False

    # Non-RoomMind context ignored
    captured["handler"](
        SimpleNamespace(
            context=SimpleNamespace(parent_id="other"),
            data={ATTR_SERVICE: "set_temperature", "service_data": {"entity_id": "climate.ac", "temperature": 22.0}},
        )
    )
    assert ("climate.ac", "temperature") not in tracker._sent

    # RoomMind turn_on + set_temperature recorded
    captured["handler"](
        SimpleNamespace(
            context=SimpleNamespace(parent_id=ROOMMIND_CONTEXT_ID),
            data={ATTR_SERVICE: "turn_on", "service_data": {"entity_id": ["climate.ac"]}},
        )
    )
    captured["handler"](
        SimpleNamespace(
            context=SimpleNamespace(parent_id=ROOMMIND_CONTEXT_ID),
            data={ATTR_SERVICE: "set_temperature", "service_data": {"entity_id": "climate.ac", "temperature": 22.5}},
        )
    )
    assert tracker._switch["climate.ac"].mode == "*on"
    assert tracker._sent[("climate.ac", "temperature")] == [(100.0, 22.5)]
