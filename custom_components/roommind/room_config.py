"""Room configuration normalization and compatibility policy."""

from __future__ import annotations

import copy
from dataclasses import dataclass

import voluptuous as vol

from .const import (
    CLIMATE_MODES,
    DEFAULT_CO2_THRESHOLD,
    DEFAULT_COMFORT_COOL,
    DEFAULT_COMFORT_HEAT,
    DEFAULT_ECO_COOL,
    DEFAULT_ECO_HEAT,
    DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR,
    DEFAULT_HEAT_SOURCE_OUTDOOR_THRESHOLD,
    DEFAULT_HEAT_SOURCE_PRIMARY_DELTA,
    DEFAULT_OCCUPANCY_ECO_DELAY_MINUTES,
    DEFAULT_PM25_THRESHOLD,
    DEFAULT_VOC_THRESHOLD,
    MAX_CO2_THRESHOLD,
    MAX_PRICE_SHIFT_K,
    MIN_CO2_THRESHOLD,
    VENTILATION_DOMAINS,
)
from .utils.device_utils import (
    COIL_DRY_INHERIT,
    COIL_DRY_MODES,
    COIL_DRY_ON,
    COIL_DRY_OVERRIDES,
    DEFAULT_IDLE_SETBACK_OFFSET,
    MAX_IDLE_SETBACK_OFFSET,
    MIN_IDLE_SETBACK_OFFSET,
    devices_to_legacy,
    ensure_room_has_devices,
    get_room_heating_system_type,
    legacy_to_devices,
    migrate_heat_pump_devices,
)

ROOM_CONFIG_DEFAULTS: dict[str, object] = {
    "devices": [],
    "setback_offset": None,
    "thermostats": [],
    "acs": [],
    "temperature_sensor": "",
    "temperature_sensors": [],
    "airflow_devices": [],
    "room_volume_m3": None,
    "control_target": "air_temperature",
    "quiet_hours": None,
    "night_mode_enabled": True,
    "night_controls": [],
    "night_allow_rapid_recovery": True,
    "rapid_recovery_delta_c": 2.0,
    "rapid_recovery_enabled": True,
    "max_fan_level_night": 0.5,
    "sleep_temp_ramp_c": 0.0,
    "sleep_trigger_mode": "clock",
    "sleep_trigger_entity": "",
    "sleep_prewarm_minutes": 30,
    "sleep_prewake_minutes": 30,
    "sleep_coupled_offset_c": 0.0,
    "sleep_device": None,
    "adjacent_rooms": [],
    "humidity_sensor": "",
    "humidity_sensors": [],
    "occupancy_sensors": [],
    "climate_mode": "auto",
    "schedules": [],
    "schedule_selector_entity": "",
    "window_sensors": [],
    "window_open_delay": 0,
    "window_close_delay": 0,
    "comfort_temp": DEFAULT_COMFORT_HEAT,
    "eco_temp": DEFAULT_ECO_HEAT,
    "comfort_heat": DEFAULT_COMFORT_HEAT,
    "comfort_cool": DEFAULT_COMFORT_COOL,
    "eco_heat": DEFAULT_ECO_HEAT,
    "eco_cool": DEFAULT_ECO_COOL,
    "presence_persons": [],
    "display_name": "",
    "heating_system_type": "",
    "covers": [],
    "covers_auto_enabled": False,
    "covers_deploy_threshold": 1.5,
    "covers_min_position": 0,
    "covers_outdoor_min_temp": None,
    "covers_override_minutes": 60,
    "cover_schedules": [],
    "cover_schedule_selector_entity": "",
    "cover_orientations": {},
    "covers_night_close": False,
    "covers_night_close_elevation": 0,
    "covers_night_close_offset_minutes": 0,
    "covers_night_position": 0,
    "covers_snap_deploy": False,
    "cover_min_positions": {},
    "ignore_presence": False,
    "is_outdoor": False,
    "valve_protection_exclude": [],
    "heat_source_orchestration": False,
    "heat_source_primary_delta": DEFAULT_HEAT_SOURCE_PRIMARY_DELTA,
    "heat_source_outdoor_threshold": DEFAULT_HEAT_SOURCE_OUTDOOR_THRESHOLD,
    "heat_source_ac_min_outdoor": DEFAULT_HEAT_SOURCE_AC_MIN_OUTDOOR,
    "climate_control_enabled": True,
    "silent_hvac_control": False,
    "fan_speed_mode": "auto",
    "follow_thermostat_dial": False,
    "preheat_enabled": True,
    "occupancy_eco_enabled": False,
    "occupancy_eco_delay_minutes": DEFAULT_OCCUPANCY_ECO_DELAY_MINUTES,
    "occupancy_off_delay_minutes": None,
    "co2_sensor": "",
    "co2_threshold": DEFAULT_CO2_THRESHOLD,
    "voc_sensor": "",
    "voc_threshold": DEFAULT_VOC_THRESHOLD,
    "pm25_sensor": "",
    "pm25_sensors": [],
    "air_quality_pm25_threshold": DEFAULT_PM25_THRESHOLD,
    "ventilation_entity": "",
    "price_shift": 0.0,
}


def validate_device_idle_action(device: dict) -> dict:
    """Enforce type-specific device idle-action constraints."""
    if device.get("type") == "ac" and device.get("idle_action") == "low":
        raise vol.Invalid("idle_action='low' is only supported for TRVs (type='trv')")
    if device.get("type") == "trv" and device.get("coil_dry") == COIL_DRY_ON:
        raise vol.Invalid("coil_dry='on' is only supported for ACs (type='ac')")
    return device


def validate_setback_offset(value: object) -> float:
    """Accept a finite Celsius delta within the supported idle range."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise vol.Invalid("setback_offset must be a number")
    try:
        offset = float(value)
    except ValueError as err:
        raise vol.Invalid("setback_offset must be a number") from err
    if not MIN_IDLE_SETBACK_OFFSET <= offset <= MAX_IDLE_SETBACK_OFFSET:
        raise vol.Invalid("setback_offset must be between 1.0 and 5.0 °C")
    return offset


def resolve_setback_offset(room: dict, settings: dict) -> float:
    """Resolve a room override, inherited global value, or the legacy default."""
    for value in (room.get("setback_offset"), settings.get("setback_offset")):
        if value is not None:
            try:
                return validate_setback_offset(value)
            except vol.Invalid:
                # Older or manually edited storage must not produce unsafe targets.
                continue
    return DEFAULT_IDLE_SETBACK_OFFSET


ROOM_CONFIG_SCHEMA: dict[vol.Marker, object] = {
    vol.Optional("setback_offset"): vol.Any(None, validate_setback_offset),
    vol.Optional("thermostats"): [str],
    vol.Optional("acs"): [str],
    vol.Optional("devices"): [
        vol.All(
            {
                vol.Required("entity_id"): str,
                vol.Required("type"): vol.In(["trv", "ac"]),
                vol.Optional("role", default="auto"): vol.In(["primary", "secondary", "auto"]),
                vol.Optional("heating_system_type", default=""): vol.In(["", "radiator", "underfloor"]),
                vol.Optional("idle_action", default="off"): vol.In(["off", "fan_only", "setback", "low"]),
                vol.Optional("idle_fan_mode", default="low"): str,
                vol.Optional("setpoint_mode", default="proportional"): vol.In(["proportional", "direct", "adaptive"]),
                vol.Optional("max_setpoint_offset_c"): vol.Any(
                    None, vol.All(vol.Coerce(float), vol.Range(min=0, max=10))
                ),
                vol.Optional("dead_time_minutes"): vol.Any(
                    None, vol.All(vol.Coerce(float), vol.Range(min=0, max=30))
                ),
                vol.Optional("coil_dry", default=COIL_DRY_INHERIT): vol.In(COIL_DRY_OVERRIDES),
                vol.Optional("coil_dry_minutes", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=60)),
                vol.Optional("coil_dry_mode", default=""): vol.In(["", *COIL_DRY_MODES]),
                vol.Optional("coil_dry_fan_mode", default=""): str,
            },
            validate_device_idle_action,
        )
    ],
    vol.Optional("temperature_sensor"): str,
    vol.Optional("temperature_sensors"): [str],
    vol.Optional("airflow_devices"): [
        {
            vol.Required("entity_id"): str,
            vol.Required("role"): vol.In(["circulation", "ventilation", "hvac_fan"]),
            vol.Optional("controllable", default=False): bool,
            vol.Optional("control_enabled", default=False): bool,
            vol.Optional("preferred_direction", default=""): str,
            vol.Optional("preferred_oscillating", default=None): vol.Any(bool, None),
            vol.Optional("preferred_preset_mode", default=""): str,
            vol.Optional("preferred_preset_mode_thermal", default=""): str,
            vol.Optional("preferred_preset_mode_idle", default=""): str,
            vol.Optional("preferred_preset_mode_night", default=""): str,
            vol.Optional("preferred_preset_mode_away", default=""): str,
            vol.Optional("preferred_swing_mode", default=""): str,
            vol.Optional("preferred_swing_horizontal_mode", default=""): str,
            vol.Optional("effect_weight", default=1.0): vol.All(vol.Coerce(float), vol.Range(min=0, max=2)),
            vol.Optional("airflow_m3h", default=None): vol.Any(
                None,
                vol.All(vol.Coerce(float), vol.Range(min=0)),
            ),
            vol.Optional("power_sensor_entity", default=""): str,
            vol.Optional("assumed_state_ttl", default=None): vol.Any(
                None,
                vol.All(vol.Coerce(int), vol.Range(min=0, max=3600)),
            ),
            vol.Optional("assumed_state_ttl_s", default=120): vol.All(
                vol.Coerce(int),
                vol.Range(min=0, max=3600),
            ),
            vol.Optional("compressor_stage_observer", default="auto"): vol.In(
                ["auto", "power_sensor", "thermal_slope", "disabled"]
            ),
            vol.Optional("fan_capacity_curve", default=[]): [
                {
                    vol.Required("level"): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
                    vol.Required("capacity_factor"): vol.All(vol.Coerce(float), vol.Range(min=0, max=3)),
                }
            ],
            vol.Optional("fan_power_curve", default=[]): [
                {
                    vol.Required("level"): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
                    vol.Required("power_w"): vol.All(vol.Coerce(float), vol.Range(min=0, max=2000)),
                }
            ],
        }
    ],
    vol.Optional("humidity_sensor"): str,
    vol.Optional("humidity_sensors"): [str],
    vol.Optional("occupancy_sensors"): [str],
    vol.Optional("climate_mode"): vol.In(CLIMATE_MODES),
    vol.Optional("schedules"): [{vol.Required("entity_id"): str}],
    vol.Optional("schedule_selector_entity"): str,
    vol.Optional("window_sensors"): [str],
    vol.Optional("window_open_delay"): vol.Coerce(int),
    vol.Optional("window_close_delay"): vol.Coerce(int),
    vol.Optional("comfort_temp"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=35.0)),
    vol.Optional("eco_temp"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=35.0)),
    vol.Optional("comfort_heat"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=35.0)),
    vol.Optional("comfort_cool"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=35.0)),
    vol.Optional("eco_heat"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=35.0)),
    vol.Optional("eco_cool"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=35.0)),
    vol.Optional("presence_persons"): [str],
    vol.Optional("display_name"): str,
    vol.Optional("heating_system_type"): vol.In(["", "radiator", "underfloor"]),
    vol.Optional("covers"): [str],
    vol.Optional("covers_auto_enabled"): bool,
    vol.Optional("covers_deploy_threshold"): vol.All(vol.Coerce(float), vol.Range(min=0)),
    vol.Optional("covers_min_position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=99)),
    vol.Optional("covers_outdoor_min_temp"): vol.Any(
        None,
        vol.All(vol.Coerce(float), vol.Range(min=0, max=35)),
    ),
    vol.Optional("covers_override_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=480)),
    vol.Optional("cover_schedules"): [
        {
            vol.Required("entity_id"): str,
            vol.Optional("mode", default="force"): vol.In(["force", "gate"]),
        }
    ],
    vol.Optional("cover_schedule_selector_entity"): str,
    vol.Optional("cover_orientations"): {str: vol.All(vol.Coerce(int), vol.Range(min=0, max=359))},
    vol.Optional("covers_night_close"): bool,
    vol.Optional("covers_night_close_elevation"): vol.All(vol.Coerce(float), vol.Range(min=-18, max=10)),
    vol.Optional("covers_night_close_offset_minutes"): vol.All(
        vol.Coerce(int),
        vol.Range(min=-120, max=120),
    ),
    vol.Optional("covers_night_position"): vol.All(vol.Coerce(int), vol.Range(min=0, max=100)),
    vol.Optional("covers_snap_deploy"): bool,
    vol.Optional("cover_min_positions"): {str: vol.All(vol.Coerce(int), vol.Range(min=0, max=99))},
    vol.Optional("ignore_presence"): bool,
    vol.Optional("is_outdoor"): bool,
    vol.Optional("valve_protection_exclude"): [str],
    vol.Optional("heat_source_orchestration"): bool,
    vol.Optional("heat_source_primary_delta"): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=5.0)),
    vol.Optional("heat_source_outdoor_threshold"): vol.All(vol.Coerce(float), vol.Range(min=-20, max=25)),
    vol.Optional("heat_source_ac_min_outdoor"): vol.All(vol.Coerce(float), vol.Range(min=-30, max=5)),
    vol.Optional("climate_control_enabled"): bool,
    vol.Optional("silent_hvac_control"): bool,
    vol.Optional("fan_speed_mode"): str,
    vol.Optional("follow_thermostat_dial"): bool,
    vol.Optional("preheat_enabled"): bool,
    vol.Optional("occupancy_eco_enabled"): bool,
    vol.Optional("occupancy_eco_delay_minutes"): vol.All(vol.Coerce(int), vol.Range(min=1, max=240)),
    vol.Optional("occupancy_off_delay_minutes"): vol.Any(None, vol.All(vol.Coerce(int), vol.Range(min=0, max=720))),
    vol.Optional("co2_sensor"): str,
    vol.Optional("co2_threshold"): vol.All(
        vol.Coerce(int), vol.Range(min=MIN_CO2_THRESHOLD, max=MAX_CO2_THRESHOLD)
    ),
    vol.Optional("voc_sensor"): str,
    vol.Optional("voc_threshold"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0.001, max=1e6))),
    vol.Optional("pm25_sensor"): str,
    vol.Optional("pm25_sensors"): [str],
    vol.Optional("air_quality_pm25_threshold"): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=500.0)),
    vol.Optional("ventilation_entity"): vol.Any(
        "", vol.All(str, vol.Match(rf"^({'|'.join(VENTILATION_DOMAINS)})\.[a-z0-9_]+$"))
    ),
    vol.Optional("price_shift"): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=MAX_PRICE_SHIFT_K)),
    vol.Optional("room_volume_m3"): vol.Any(None, vol.All(vol.Coerce(float), vol.Range(min=0))),
    vol.Optional("control_target"): vol.In(["air_temperature", "perceived_temperature"]),
    vol.Optional("quiet_hours"): vol.Any(
        None,
        {
            vol.Required("start"): str,
            vol.Required("end"): str,
        },
    ),
    vol.Optional("night_mode_enabled"): bool,
    vol.Optional("night_controls"): [
        {
            vol.Required("entity_id"): str,
            vol.Optional("role", default="other"): vol.In(["indicator_light", "display", "beeper", "sound", "other"]),
            vol.Optional("enabled", default=True): bool,
            vol.Optional("night_value", default=None): vol.Any(None, str, int, float, bool),
            vol.Optional("day_value", default=None): vol.Any(None, str, int, float, bool),
            vol.Optional("restore_after_night", default=True): bool,
        }
    ],
    vol.Optional("night_allow_rapid_recovery"): bool,
    vol.Optional("rapid_recovery_delta_c"): vol.All(vol.Coerce(float), vol.Range(min=0.5, max=10)),
    vol.Optional("rapid_recovery_enabled"): bool,
    vol.Optional("max_fan_level_night"): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
    vol.Optional("sleep_temp_ramp_c"): vol.All(vol.Coerce(float), vol.Range(min=0, max=5)),
    vol.Optional("sleep_trigger_mode"): vol.In(["clock", "entity", "either"]),
    vol.Optional("sleep_trigger_entity"): str,
    vol.Optional("sleep_prewarm_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=120)),
    vol.Optional("sleep_prewake_minutes"): vol.All(vol.Coerce(int), vol.Range(min=0, max=120)),
    vol.Optional("sleep_coupled_offset_c"): vol.All(vol.Coerce(float), vol.Range(min=0, max=4)),
    vol.Optional("sleep_device"): vol.Any(
        None,
        {
            vol.Optional("name", default=""): str,
            vol.Optional("power_entity", default=""): str,
            vol.Optional("heat_level_entity", default=""): str,
            vol.Optional("gears_entity", default=""): str,
            vol.Optional("sleep_switch_entity", default=""): str,
            vol.Optional("zone_a_sleep_entity", default=""): str,
            vol.Optional("zone_b_sleep_entity", default=""): str,
            vol.Optional("zone_a_countdown_entity", default=""): str,
            vol.Optional("zone_b_countdown_entity", default=""): str,
            vol.Optional("remote_switch_entity", default=""): str,
            vol.Optional("mite_removal_entity", default=""): str,
            vol.Optional("anti_scald_entity", default=""): str,
            vol.Optional("fault_entity", default=""): str,
            vol.Optional("prewarm_gear_a", default=4): vol.All(vol.Coerce(int), vol.Range(min=0, max=6)),
            vol.Optional("prewarm_gear_b", default=4): vol.All(vol.Coerce(int), vol.Range(min=0, max=6)),
            vol.Optional("sleep_gear_a", default=2): vol.All(vol.Coerce(int), vol.Range(min=0, max=6)),
            vol.Optional("sleep_gear_b", default=2): vol.All(vol.Coerce(int), vol.Range(min=0, max=6)),
            vol.Optional("sync_native_curve", default=False): bool,
        },
    ),
    vol.Optional("adjacent_rooms"): [
        {
            vol.Required("area_id"): str,
            vol.Optional("link_sensor_entity", default=""): str,
            vol.Optional("door_sensor_entity", default=""): str,
            vol.Optional("coupling_weight", default=0.0): vol.All(
                vol.Coerce(float),
                vol.Range(min=0, max=2),
            ),
            vol.Optional("allow_borrowed_conditioning", default=True): bool,
            vol.Optional("enabled", default=True): bool,
        }
    ],
}
ROOM_CONFIG_FIELDS = tuple(marker.schema for marker in ROOM_CONFIG_SCHEMA)

if set(ROOM_CONFIG_FIELDS) != set(ROOM_CONFIG_DEFAULTS):
    raise RuntimeError("Room config defaults and schema fields must match")


@dataclass(frozen=True, slots=True)
class RoomMigrationResult:
    """Persisted compatibility changes applied to one room."""

    device_model_added: bool = False
    heat_pump_migrated: bool = False
    airflow_ttl_migrated: bool = False

    @property
    def changed(self) -> bool:
        """Return whether persistence is required."""
        return self.device_model_added or self.heat_pump_migrated or self.airflow_ttl_migrated


def _normalize_airflow_device_ttl(room: dict) -> bool:
    """Move the legacy airflow TTL alias into the canonical seconds field."""
    changed = False
    for device in room.get("airflow_devices", []) or []:
        if not isinstance(device, dict) or "assumed_state_ttl" not in device:
            continue
        legacy_ttl = device.pop("assumed_state_ttl")
        if "assumed_state_ttl_s" not in device and legacy_ttl is not None:
            device["assumed_state_ttl_s"] = legacy_ttl
        changed = True
    return changed


def migrate_persisted_room(room: dict) -> RoomMigrationResult:
    """Apply persistence-worthy device migrations to a stored room."""
    device_model_added = "devices" not in room
    if device_model_added:
        ensure_room_has_devices(room)

    heat_pump_migrated = migrate_heat_pump_devices(room.get("devices", []))
    if heat_pump_migrated:
        thermostats, acs = devices_to_legacy(room["devices"])
        room["thermostats"] = thermostats
        room["acs"] = acs
    airflow_ttl_migrated = _normalize_airflow_device_ttl(room)

    return RoomMigrationResult(
        device_model_added=device_model_added,
        heat_pump_migrated=heat_pump_migrated,
        airflow_ttl_migrated=airflow_ttl_migrated,
    )


def normalize_room_config(room: dict) -> dict:
    """Apply read-time defaults and compatibility normalization in place."""
    room.setdefault("comfort_heat", room.get("comfort_temp", DEFAULT_COMFORT_HEAT))
    room.setdefault("eco_heat", room.get("eco_temp", DEFAULT_ECO_HEAT))
    room.setdefault("comfort_temp", room["comfort_heat"])
    room.setdefault("eco_temp", room["eco_heat"])
    for key, default in ROOM_CONFIG_DEFAULTS.items():
        if key not in room:
            room[key] = copy.deepcopy(default)

    for adjacent in room.get("adjacent_rooms", []) or []:
        if isinstance(adjacent, dict):
            adjacent.setdefault("allow_borrowed_conditioning", True)

    normalize_room_sensor_sources(room)
    _normalize_airflow_device_ttl(room)
    migrate_heat_pump_devices(room.get("devices", []))
    ensure_room_has_devices(room)
    return room


def _normalize_pm25_sources(room: dict) -> None:
    """Keep pm25_sensor and pm25_sensors synchronized."""
    sensors: list[str] = []
    for item in room.get("pm25_sensors", []) or []:
        eid = item.get("entity_id") if isinstance(item, dict) else item
        if isinstance(eid, str) and eid and eid not in sensors:
            sensors.append(eid)
    primary = room.get("pm25_sensor") or ""
    if primary and primary not in sensors:
        sensors.insert(0, primary)
    room["pm25_sensors"] = sensors
    room["pm25_sensor"] = sensors[0] if sensors else ""


def normalize_room_sensor_sources(room: dict) -> None:
    """Keep primary temperature and humidity sources first and unique."""
    _normalize_sensor_sources(room, primary_key="temperature_sensor", sources_key="temperature_sensors")
    _normalize_sensor_sources(room, primary_key="humidity_sensor", sources_key="humidity_sensors")
    _normalize_pm25_sources(room)


def upsert_room_config(area_id: str, existing: dict | None, changes: dict) -> dict:
    """Create or merge a room while preserving all compatibility invariants."""
    if existing is None:
        return _create_room_config(area_id, changes)
    return _merge_room_config(existing, changes)


def _normalize_sensor_sources(room: dict, *, primary_key: str, sources_key: str) -> None:
    primary = room.get(primary_key) or ""
    if not primary:
        room[sources_key] = []
        return

    raw_sensors = room.get(sources_key, []) or []
    if isinstance(raw_sensors, str):
        raw_sensors = [raw_sensors]
    sensor_ids = [primary]
    for item in raw_sensors:
        entity_id = item.get("entity_id") if isinstance(item, dict) else item
        if entity_id and entity_id not in sensor_ids:
            sensor_ids.append(entity_id)
    room[sources_key] = sensor_ids


def _sync_devices(room: dict, changes: dict) -> None:
    if "devices" in changes:
        thermostats, acs = devices_to_legacy(room["devices"])
        room["thermostats"] = thermostats
        room["acs"] = acs
        room["heating_system_type"] = get_room_heating_system_type(room["devices"])
    elif "thermostats" in changes or "acs" in changes:
        room["devices"] = legacy_to_devices(
            room.get("thermostats", []),
            room.get("acs", []),
            room.get("heating_system_type", ""),
        )


def _merge_room_config(existing: dict, changes: dict) -> dict:
    for key, value in changes.items():
        if key != "area_id":
            existing[key] = value

    if "comfort_heat" in changes:
        existing["comfort_temp"] = changes["comfort_heat"]
    if "eco_heat" in changes:
        existing["eco_temp"] = changes["eco_heat"]
    if "comfort_temp" in changes and "comfort_heat" not in changes:
        existing["comfort_heat"] = changes["comfort_temp"]
    if "eco_temp" in changes and "eco_heat" not in changes:
        existing["eco_heat"] = changes["eco_temp"]

    _sync_devices(existing, changes)
    _normalize_airflow_device_ttl(existing)
    if "temperature_sensor" in changes or "temperature_sensors" in changes:
        _normalize_sensor_sources(
            existing,
            primary_key="temperature_sensor",
            sources_key="temperature_sensors",
        )
    if "humidity_sensor" in changes or "humidity_sensors" in changes:
        _normalize_sensor_sources(
            existing,
            primary_key="humidity_sensor",
            sources_key="humidity_sensors",
        )
    if "pm25_sensor" in changes or "pm25_sensors" in changes:
        _normalize_pm25_sources(existing)
    return existing


def _create_room_config(area_id: str, config: dict) -> dict:
    comfort_heat = config.get("comfort_heat", config.get("comfort_temp", DEFAULT_COMFORT_HEAT))
    eco_heat = config.get("eco_heat", config.get("eco_temp", DEFAULT_ECO_HEAT))
    room: dict = {"area_id": area_id, **copy.deepcopy(ROOM_CONFIG_DEFAULTS)}
    for key in ROOM_CONFIG_DEFAULTS:
        if key in config:
            room[key] = config[key]
    room["comfort_temp"] = comfort_heat
    room["comfort_heat"] = comfort_heat
    room["eco_temp"] = eco_heat
    room["eco_heat"] = eco_heat

    if "devices" in config and config["devices"]:
        thermostats, acs = devices_to_legacy(room["devices"])
        room["thermostats"] = thermostats
        room["acs"] = acs
        room["heating_system_type"] = get_room_heating_system_type(room["devices"])
    elif "thermostats" in config or "acs" in config:
        room["thermostats"] = config.get("thermostats", [])
        room["acs"] = config.get("acs", [])
        room["devices"] = legacy_to_devices(
            room["thermostats"],
            room["acs"],
            room.get("heating_system_type", ""),
        )

    normalize_room_sensor_sources(room)
    _normalize_airflow_device_ttl(room)
    return room
