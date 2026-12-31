"""Climate platform for RoomMind."""

from __future__ import annotations

import math
from typing import Any

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_COMFORT_TEMP, DOMAIN, OVERRIDE_CUSTOM, is_override_active
from .coordinator import EntityPlatform, RoomMindCoordinator, has_climate_control_devices
from .utils.device_info import room_device_info
from .utils.entity_translation import room_translation_placeholders


def create_room_climates(
    coordinator: RoomMindCoordinator,
    area_id: str,
) -> list[ClimateEntity]:
    """Create climate entities for a room."""
    return [RoomMindComfortClimate(coordinator, area_id), RoomMindOverrideClimate(coordinator, area_id)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RoomMind climate entities from a config entry."""
    coordinator: RoomMindCoordinator = hass.data[DOMAIN][entry.entry_id]
    store = hass.data[DOMAIN]["store"]
    rooms = store.get_rooms()
    controlled_area_ids = [area_id for area_id, room in rooms.items() if has_climate_control_devices(room)]
    coordinator.register_entity_platform(
        EntityPlatform.CLIMATE,
        async_add_entities,
        create_room_climates,
        controlled_area_ids,
    )
    entities: list[ClimateEntity] = []
    for area_id in controlled_area_ids:
        entities.extend(create_room_climates(coordinator, area_id))
    if entities:
        async_add_entities(entities)


_HAS_NATIVE_CLIMATE_TEMPS = hasattr(ClimateEntity, "native_target_temperature")


class _RoomMindClimate(CoordinatorEntity, ClimateEntity):
    """Shared room observations and serialized comfort-policy writes."""

    _attr_has_entity_name = True
    if _HAS_NATIVE_CLIMATE_TEMPS:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = 5.0
    _attr_max_temp = 35.0

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str, suffix: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_{suffix}"
        self._attr_translation_key = suffix
        self._attr_translation_placeholders = room_translation_placeholders(coordinator, area_id)
        self._attr_device_info = room_device_info(coordinator, area_id)
        self.entity_id = f"climate.{DOMAIN}_{area_id}_{suffix}"

    @property
    def _room(self) -> dict[str, Any]:
        store = self.coordinator.hass.data[DOMAIN]["store"]
        room: dict[str, Any] = store.get_room(self._area_id) or {}
        return room

    @property
    def _live(self) -> dict[str, Any]:
        live: dict[str, Any] = (self.coordinator.data or {}).get("rooms", {}).get(self._area_id, {})
        return live

    def _is_override_active(self) -> bool:
        """Return True if override is currently active."""
        return is_override_active(self._room)

    def _resolve_target_temperature(self) -> float | None:
        """Read the Effective Target Plan, never a device's overdrive setpoint."""
        value = self._live.get("target_temp")
        return float(value) if isinstance(value, int | float) else None

    def _resolve_current_temperature(self) -> float | None:
        """Return the room's current temperature from coordinator data."""
        room_data = self._live
        if "current_temp_raw" in room_data and room_data["current_temp_raw"] is None:
            return None
        val = room_data.get("current_temp")
        return float(val) if isinstance(val, (int, float)) else None

    if _HAS_NATIVE_CLIMATE_TEMPS:

        @property
        def native_target_temperature(self) -> float | None:
            """Read the Effective Target Plan, never a device's overdrive setpoint."""
            return self._resolve_target_temperature()

        @property
        def native_current_temperature(self) -> float | None:
            """Return the room's current temperature from coordinator data."""
            return self._resolve_current_temperature()

    else:

        @property
        def target_temperature(self) -> float | None:
            """Read the Effective Target Plan, never a device's overdrive setpoint."""
            return self._resolve_target_temperature()

        @property
        def current_temperature(self) -> float | None:
            """Return the room's current temperature from coordinator data."""
            return self._resolve_current_temperature()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set override temperature."""
        hvac_mode = kwargs.get("hvac_mode")
        if hvac_mode is not None and hvac_mode not in self.hvac_modes:
            raise ServiceValidationError(f"Unsupported room comfort mode: {hvac_mode}")
        temperature = kwargs.get("temperature")
        if temperature is None:
            return
        if not isinstance(temperature, int | float) or not math.isfinite(temperature) or not 5 <= temperature <= 35:
            raise ServiceValidationError("Room comfort temperature must be between 5 and 35 °C")
        await self._async_write_override(float(temperature))

    async def _async_write_override(self, temperature: float | None) -> None:
        """Persist one policy change; only the Control Cycle actuates devices."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_update_room(
            self._area_id,
            {
                "override_temp": temperature,
                "override_until": None,
                "override_type": OVERRIDE_CUSTOM if temperature is not None else None,
            },
        )
        await self.coordinator.async_request_refresh()


class RoomMindComfortClimate(_RoomMindClimate):
    """Room comfort endpoint with explicit schedule and hold presets.

    AUTO describes RoomMind's regulation policy. Physical power controls remain
    on device entities; suspending RoomMind uses the existing control switch.
    """

    _attr_icon = "mdi:home-thermometer"
    _attr_hvac_modes = [HVACMode.AUTO]
    _attr_hvac_mode = HVACMode.AUTO
    _attr_preset_modes = ["schedule", "hold"]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.PRESET_MODE

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "comfort")

    @property
    def available(self) -> bool:
        """Offer comfort control only while this indoor room can be managed."""
        room = self._room
        domain_data = self.coordinator.hass.data.get(DOMAIN)
        store = domain_data.get("store") if isinstance(domain_data, dict) else None
        settings = store.get_settings() if store is not None else {}
        return bool(
            super().available
            and self._live
            and not room.get("is_outdoor", False)
            and (room.get("devices") or room.get("thermostats") or room.get("acs"))
            and room.get("climate_control_enabled", True)
            and settings.get("climate_control_active", True)
        )

    @property
    def hvac_action(self) -> HVACAction | None:
        """Device acceptance or a confirmed setpoint does not prove heat flow."""
        live = self._live
        if live.get("observation_status") != "observed":
            return None
        mode = live.get("observed_mode")
        if not isinstance(mode, str):
            return None
        return {
            "heating": HVACAction.HEATING,
            "cooling": HVACAction.COOLING,
            "idle": HVACAction.IDLE,
            "fan_only": HVACAction.FAN,
            "dry": HVACAction.DRYING,
        }.get(mode)

    @property
    def preset_mode(self) -> str:
        return "hold" if self._is_override_active() else "schedule"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Expose comfort policy and evidence without relabeling device settings."""
        live = self._live
        room = self._room
        settings = self.coordinator.hass.data[DOMAIN]["store"].get_settings()
        raw_thermal_load = live.get("thermal_load_status")
        thermal_load: dict[str, Any] = raw_thermal_load if isinstance(raw_thermal_load, dict) else {}
        raw_sleep_status = live.get("sleep_device_status")
        sleep_status: dict[str, Any] = raw_sleep_status if isinstance(raw_sleep_status, dict) else {}
        get_sleep_override = getattr(self.coordinator, "get_tonight_sleep_override", None)
        sleep_phase = (
            (get_sleep_override(self._area_id) if callable(get_sleep_override) else None)
            or live.get("sleep_phase")
            or sleep_status.get("phase")
        )
        return {
            "heat_target": live.get("heat_target"),
            "cool_target": live.get("cool_target"),
            "target_temperature_unit": UnitOfTemperature.CELSIUS,
            "control_target": live.get("effective_control_target"),
            "perceived_temperature": live.get("perceived_temp")
            if self._resolve_current_temperature() is not None
            else None,
            "climate_mode": room.get("climate_mode", "auto"),
            "climate_control_enabled": bool(
                room.get("climate_control_enabled", True) and settings.get("climate_control_active", True)
            ),
            "override_active": is_override_active(room),
            "override_temperature": room.get("override_temp"),
            "override_until": room.get("override_until"),
            "override_suppressed": live.get("override_suppressed", False),
            "observation_status": live.get("observation_status", "unknown"),
            "dispatch_status": live.get("dispatch_status", "unknown"),
            "thermal_load_stage": thermal_load.get("stage"),
            "thermal_load_source": thermal_load.get("source"),
            "thermal_load_confidence": thermal_load.get("confidence"),
            "estimated_hvac_action": self._resolve_estimated_hvac_action(live, room, thermal_load),
            "sleep_phase": sleep_phase,
        }

    def _resolve_estimated_hvac_action(
        self,
        live: dict[str, Any],
        room: dict[str, Any],
        thermal_load: dict[str, Any],
    ) -> str | None:
        """Infer honest soft-observed heating/cooling when hard feedback is absent."""
        if live.get("observation_status") == "observed":
            return None
        stage = thermal_load.get("stage")
        load_fraction = thermal_load.get("load_fraction")
        plume_delta = thermal_load.get("plume_delta_c")
        active_load = bool(
            stage not in (None, "idle", "unknown")
            and isinstance(load_fraction, int | float)
            and float(load_fraction) > 0.05
        )
        plume_active = isinstance(plume_delta, int | float) and abs(float(plume_delta)) >= 1.5

        active_ac_modes: set[str] = set()
        hass = getattr(self.coordinator, "hass", None)
        if hass is not None:
            for eid in (
                *room.get("acs", ()),
                *(d.get("entity_id") for d in room.get("devices", ()) if isinstance(d, dict)),
            ):
                if not eid:
                    continue
                st = hass.states.get(eid)
                if st is not None and st.state in ("heat", "cool"):
                    active_ac_modes.add(str(st.state))

        if not (active_load or (plume_active and active_ac_modes)):
            return None
        live_mode = str(live.get("mode") or "")
        if live_mode == "heating" or "heat" in active_ac_modes:
            return "heating"
        if live_mode == "cooling" or "cool" in active_ac_modes:
            return "cooling"
        return None

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode == "schedule":
            await self._async_write_override(None)
        elif preset_mode == "hold":
            if self._is_override_active():
                return
            target = self._resolve_target_temperature()
            if target is None:
                raise ServiceValidationError("Wait for a room comfort target before selecting Hold")
            await self._async_write_override(target)
        else:
            raise ServiceValidationError(f"Unsupported room comfort preset: {preset_mode}")

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode != HVACMode.AUTO:
            raise ServiceValidationError("Room comfort uses automatic regulation; use device controls for power")


class RoomMindOverrideClimate(_RoomMindClimate):
    """Compatibility endpoint: OFF still means cancel the temporary override."""

    _attr_icon = "mdi:thermometer-alert"
    _attr_entity_registry_enabled_default = False
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.AUTO]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE | ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator, area_id, "override")

    @property
    def hvac_mode(self) -> HVACMode:
        return HVACMode.AUTO if self._is_override_active() else HVACMode.OFF

    def _resolve_override_target_temperature(self) -> float:
        if self._is_override_active():
            value = self._room.get("override_temp")
            if isinstance(value, int | float):
                return float(value)
        target = self._resolve_target_temperature()
        return target if target is not None else DEFAULT_COMFORT_TEMP

    if _HAS_NATIVE_CLIMATE_TEMPS:

        @property
        def native_target_temperature(self) -> float:
            return self._resolve_override_target_temperature()

    else:

        @property
        def target_temperature(self) -> float:
            return self._resolve_override_target_temperature()

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        return {"control_scope": "temporary_override", "off_behavior": "resume_schedule"}

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set HVAC mode: OFF clears override, AUTO activates."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        if hvac_mode == HVACMode.OFF:
            await store.async_update_room(
                self._area_id,
                {
                    "override_temp": None,
                    "override_until": None,
                    "override_type": None,
                },
            )
        elif hvac_mode == HVACMode.AUTO:
            if not self._is_override_active():
                await store.async_update_room(
                    self._area_id,
                    {
                        "override_temp": self._resolve_override_target_temperature(),
                        "override_until": None,
                        "override_type": OVERRIDE_CUSTOM,
                    },
                )
        await self.coordinator.async_request_refresh()
