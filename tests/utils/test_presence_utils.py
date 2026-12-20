"""Tests for presence_utils.py."""

from __future__ import annotations

from unittest.mock import MagicMock

from custom_components.roommind.utils.presence_utils import is_presence_away


def _make_state(entity_id: str, state: str) -> MagicMock:
    s = MagicMock()
    s.entity_id = entity_id
    s.state = state
    return s


def test_presence_enabled_but_no_persons_returns_false():
    """When presence_enabled, persons empty, and no zone.home count exists, return False."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=None)
    settings = {"presence_enabled": True, "presence_persons": []}
    assert is_presence_away(hass, {}, settings) is False


def test_presence_falls_back_to_zone_home():
    """Empty persons list delegates to native HA zone.home person count."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("zone.home", "0"))
    settings = {"presence_enabled": True, "presence_persons": []}
    assert is_presence_away(hass, {}, settings) is True

    hass.states.get = MagicMock(return_value=_make_state("zone.home", "2"))
    assert is_presence_away(hass, {}, settings) is False

    hass.states.get = MagicMock(return_value=_make_state("zone.home", "unavailable"))
    assert is_presence_away(hass, {}, settings) is False


def test_room_persons_used_even_when_global_persons_empty():
    """Room-level persons work even if global presence_persons is empty."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("person.lisa", "not_home"))
    settings = {"presence_enabled": True, "presence_persons": []}
    assert is_presence_away(hass, {"presence_persons": ["person.lisa"]}, settings) is True


def test_binary_sensor_off_counts_as_away():
    """binary_sensor 'off' means not home → if all away, returns True."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("binary_sensor.motion", "off"))
    settings = {"presence_enabled": True, "presence_persons": ["binary_sensor.motion"]}
    assert is_presence_away(hass, {}, settings) is True


def test_binary_sensor_on_counts_as_home():
    """binary_sensor 'on' means home → returns False."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("binary_sensor.motion", "on"))
    settings = {"presence_enabled": True, "presence_persons": ["binary_sensor.motion"]}
    assert is_presence_away(hass, {}, settings) is False


def test_presence_disabled_returns_false():
    """When presence_enabled is False, always return False regardless of person states."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("person.kevin", "not_home"))
    settings = {"presence_enabled": False, "presence_persons": ["person.kevin"]}
    assert is_presence_away(hass, {}, settings) is False


def test_person_domain_home():
    """person.kevin with state 'home' means not away."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("person.kevin", "home"))
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin"]}
    assert is_presence_away(hass, {}, settings) is False


def test_person_domain_not_home():
    """person.kevin with state 'not_home' means away."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("person.kevin", "not_home"))
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin"]}
    assert is_presence_away(hass, {}, settings) is True


def test_device_tracker_home():
    """device_tracker.phone with state 'home' means not away."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("device_tracker.phone", "home"))
    settings = {"presence_enabled": True, "presence_persons": ["device_tracker.phone"]}
    assert is_presence_away(hass, {}, settings) is False


def test_device_tracker_away():
    """device_tracker.phone with state 'not_home' means away."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("device_tracker.phone", "not_home"))
    settings = {"presence_enabled": True, "presence_persons": ["device_tracker.phone"]}
    assert is_presence_away(hass, {}, settings) is True


def test_input_boolean_on_is_home():
    """input_boolean.guest with state 'on' means home (not away)."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("input_boolean.guest", "on"))
    settings = {"presence_enabled": True, "presence_persons": ["input_boolean.guest"]}
    assert is_presence_away(hass, {}, settings) is False


def test_input_boolean_off_is_away():
    """input_boolean.guest with state 'off' means away."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("input_boolean.guest", "off"))
    settings = {"presence_enabled": True, "presence_persons": ["input_boolean.guest"]}
    assert is_presence_away(hass, {}, settings) is True


def test_multiple_persons_one_home():
    """Two persons, one home one away. Someone is home so not away."""
    hass = MagicMock()
    states = {
        "person.kevin": _make_state("person.kevin", "home"),
        "person.lisa": _make_state("person.lisa", "not_home"),
    }
    hass.states.get = MagicMock(side_effect=states.get)
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin", "person.lisa"]}
    assert is_presence_away(hass, {}, settings) is False


def test_multiple_persons_all_away():
    """Two persons, both away. Everyone is away."""
    hass = MagicMock()
    states = {
        "person.kevin": _make_state("person.kevin", "not_home"),
        "person.lisa": _make_state("person.lisa", "not_home"),
    }
    hass.states.get = MagicMock(side_effect=states.get)
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin", "person.lisa"]}
    assert is_presence_away(hass, {}, settings) is True


def test_person_unavailable_treated_as_home():
    """Unavailable state is fail-safe treated as home (returns False)."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("person.kevin", "unavailable"))
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin"]}
    assert is_presence_away(hass, {}, settings) is False


def test_person_unknown_treated_as_home():
    """Unknown state is fail-safe treated as home (returns False)."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("person.kevin", "unknown"))
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin"]}
    assert is_presence_away(hass, {}, settings) is False


def test_person_entity_missing_treated_as_home():
    """When hass.states.get returns None, fail-safe treats as home."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=None)
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin"]}
    assert is_presence_away(hass, {}, settings) is False


def test_room_persons_override_global():
    """Per-room presence_persons take precedence over global."""
    hass = MagicMock()
    states = {
        "person.kevin": _make_state("person.kevin", "home"),
        "person.lisa": _make_state("person.lisa", "not_home"),
    }
    hass.states.get = MagicMock(side_effect=states.get)
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin"]}
    room = {"presence_persons": ["person.lisa"]}
    # Room overrides global. Only lisa checked, she is away.
    assert is_presence_away(hass, room, settings) is True


def test_room_persons_empty_falls_back_to_global():
    """Empty room presence_persons falls back to global."""
    hass = MagicMock()
    hass.states.get = MagicMock(return_value=_make_state("person.kevin", "not_home"))
    settings = {"presence_enabled": True, "presence_persons": ["person.kevin"]}
    room = {"presence_persons": []}
    assert is_presence_away(hass, room, settings) is True


def test_presence_enabled_missing_defaults_false():
    """When presence_enabled key is missing from settings, defaults to False."""
    hass = MagicMock()
    settings = {"presence_persons": ["person.kevin"]}
    assert is_presence_away(hass, {}, settings) is False


def _make_timed_state(entity_id: str, state: str, ts: float) -> MagicMock:
    s = _make_state(entity_id, state)
    s.last_changed.timestamp.return_value = ts
    return s


def test_is_room_vacant_ignores_degraded_sensor_when_healthy_sensor_exists():
    """One unknown sensor must not permanently disable occupancy eco."""
    from custom_components.roommind.utils.presence_utils import is_room_vacant

    now = 10_000.0
    states = {
        "binary_sensor.es5": _make_timed_state("binary_sensor.es5", "off", now - 1000),
        "binary_sensor.cam": _make_timed_state("binary_sensor.cam", "unknown", now - 5000),
    }
    hass = MagicMock()
    hass.states.get = MagicMock(side_effect=states.get)
    room = {
        "area_id": "wo_shi",
        "occupancy_eco_enabled": True,
        "occupancy_eco_delay_minutes": 15,
        "occupancy_sensors": ["binary_sensor.es5", "binary_sensor.cam"],
    }
    assert is_room_vacant(hass, room, now) is True


def test_is_room_vacant_all_degraded_fails_safe_occupied():
    """When every occupancy sensor is unavailable/unknown, fail safe as occupied."""
    from custom_components.roommind.utils.presence_utils import is_room_vacant

    now = 10_000.0
    states = {
        "binary_sensor.es5": _make_timed_state("binary_sensor.es5", "unavailable", now - 5000),
        "binary_sensor.cam": _make_timed_state("binary_sensor.cam", "unknown", now - 5000),
    }
    hass = MagicMock()
    hass.states.get = MagicMock(side_effect=states.get)
    room = {
        "area_id": "wo_shi",
        "occupancy_eco_enabled": True,
        "occupancy_eco_delay_minutes": 15,
        "occupancy_sensors": ["binary_sensor.es5", "binary_sensor.cam"],
    }
    assert is_room_vacant(hass, room, now) is False


def test_is_room_vacant_healthy_on_beats_degraded():
    """A healthy 'on' sensor always keeps the room occupied."""
    from custom_components.roommind.utils.presence_utils import is_room_vacant

    now = 10_000.0
    states = {
        "binary_sensor.es5": _make_timed_state("binary_sensor.es5", "on", now - 10),
        "binary_sensor.cam": _make_timed_state("binary_sensor.cam", "unknown", now - 5000),
    }
    hass = MagicMock()
    hass.states.get = MagicMock(side_effect=states.get)
    room = {
        "area_id": "wo_shi",
        "occupancy_eco_enabled": True,
        "occupancy_eco_delay_minutes": 15,
        "occupancy_sensors": ["binary_sensor.es5", "binary_sensor.cam"],
    }
    assert is_room_vacant(hass, room, now) is False


def test_is_room_deep_vacant_respects_off_delay():
    """Deep-idle off activates only once occupancy_off_delay_minutes has elapsed."""
    from custom_components.roommind.utils.presence_utils import is_room_deep_vacant

    now = 10_000.0
    states = {
        "binary_sensor.es5": _make_timed_state("binary_sensor.es5", "off", now - 2000),
    }
    hass = MagicMock()
    hass.states.get = MagicMock(side_effect=states.get)
    room = {
        "area_id": "wo_shi",
        "occupancy_eco_enabled": True,
        "occupancy_off_delay_minutes": 45,
        "occupancy_sensors": ["binary_sensor.es5"],
    }
    assert is_room_deep_vacant(hass, room, now) is False
    assert is_room_deep_vacant(hass, room, now + 800) is True
    room["occupancy_off_delay_minutes"] = None
    assert is_room_deep_vacant(hass, room, now + 800) is False


def test_sleep_ramp_heat_only_does_not_raise_cool_target():
    """Coupled heated-blanket offset lowers heat target without pushing cool target up."""
    from custom_components.roommind.const import TargetTemps
    from custom_components.roommind.utils.night_utils import apply_sleep_ramp_to_targets

    targets = TargetTemps(heat=22.0, cool=25.0)
    adjusted = apply_sleep_ramp_to_targets(targets, 3.0, cool_ramp_c=0.0)
    assert adjusted.heat == 19.0
    assert adjusted.cool == 25.0
