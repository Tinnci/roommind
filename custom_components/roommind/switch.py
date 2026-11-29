"""Switch platform for RoomMind."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, VACATION_SENTINEL_UNTIL
from .coordinator import EntityPlatform, RoomMindCoordinator, has_climate_control_devices
from .utils.device_info import hub_device_info, room_device_info
from .utils.entity_translation import room_translation_placeholders


def create_room_cover_switches(
    coordinator: RoomMindCoordinator,
    area_id: str,
) -> list[SwitchEntity]:
    """Create switch entities for a room."""
    return [RoomMindCoverAutoSwitch(coordinator, area_id)]


def create_room_climate_control_switches(
    coordinator: RoomMindCoordinator,
    area_id: str,
) -> list[SwitchEntity]:
    """Create climate-control switch entities for a room."""
    return [RoomMindClimateControlSwitch(coordinator, area_id)]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up RoomMind switch entities from a config entry."""
    coordinator: RoomMindCoordinator = hass.data[DOMAIN][entry.entry_id]
    store = hass.data[DOMAIN]["store"]
    # Global hub switches (always created)
    entities: list[SwitchEntity] = [
        RoomMindVacationSwitch(coordinator),
        RoomMindGlobalClimateControlSwitch(coordinator),
        RoomMindSilentHvacSwitch(coordinator),
    ]

    rooms = store.get_rooms()
    controlled_area_ids = [area_id for area_id, room in rooms.items() if has_climate_control_devices(room)]
    coordinator.register_entity_platform(
        EntityPlatform.CLIMATE_CONTROL_SWITCH,
        async_add_entities,
        create_room_climate_control_switches,
        controlled_area_ids,
    )
    coordinator.register_entity_platform(
        EntityPlatform.COVER_SWITCH,
        async_add_entities,
        create_room_cover_switches,
        [area_id for area_id, room in rooms.items() if room.get("covers")],
    )
    for area_id in controlled_area_ids:
        entities.extend(create_room_climate_control_switches(coordinator, area_id))
    for area_id, room in rooms.items():
        if room.get("covers"):
            entities.extend(create_room_cover_switches(coordinator, area_id))

    async_add_entities(entities)


class RoomMindCoverAutoSwitch(CoordinatorEntity, SwitchEntity):
    """Switch to toggle automatic cover control per room."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_cover_auto"
        self._attr_translation_key = "cover_auto"
        self._attr_translation_placeholders = room_translation_placeholders(coordinator, area_id)
        self._attr_device_info = room_device_info(coordinator, area_id)
        self._attr_icon = "mdi:blinds-horizontal"
        self.entity_id = f"switch.{DOMAIN}_{area_id}_cover_auto"

    @property
    def is_on(self) -> bool:
        """Return True if automatic cover control is enabled."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        room = store.get_room(self._area_id)
        return bool(room.get("covers_auto_enabled", False)) if room else False

    async def _async_finish_toggle(self) -> None:
        """Persist immediate HA state before scheduling coordinator refresh."""
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable automatic cover control."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_update_room(self._area_id, {"covers_auto_enabled": True})
        await self._async_finish_toggle()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable automatic cover control."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_update_room(self._area_id, {"covers_auto_enabled": False})
        await self._async_finish_toggle()


class RoomMindClimateControlSwitch(CoordinatorEntity, SwitchEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: RoomMindCoordinator, area_id: str) -> None:
        super().__init__(coordinator)
        self._area_id = area_id
        self._attr_unique_id = f"{DOMAIN}_{area_id}_climate_control"
        self._attr_translation_key = "climate_control"
        self._attr_translation_placeholders = room_translation_placeholders(coordinator, area_id)
        self._attr_device_info = room_device_info(coordinator, area_id)
        self._attr_icon = "mdi:thermostat"
        self.entity_id = f"switch.{DOMAIN}_{area_id}_climate_control"

    @property
    def is_on(self) -> bool:
        store = self.coordinator.hass.data[DOMAIN]["store"]
        room = store.get_room(self._area_id)
        return bool(room.get("climate_control_enabled", True)) if room else True

    async def async_turn_on(self, **kwargs: Any) -> None:
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_update_room(self._area_id, {"climate_control_enabled": True})
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_update_room(self._area_id, {"climate_control_enabled": False})
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RoomMindVacationSwitch(CoordinatorEntity, SwitchEntity):
    """Switch to toggle vacation mode globally."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_vacation"
        self._attr_translation_key = "vacation_mode"
        self._attr_device_info = hub_device_info()
        self._attr_icon = "mdi:beach"
        self.entity_id = f"switch.{DOMAIN}_vacation"

    @property
    def is_on(self) -> bool:
        """Return True if vacation mode is active."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        settings = store.get_settings()
        vacation_until = settings.get("vacation_until")
        return bool(vacation_until is not None and time.time() < vacation_until)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Activate vacation mode with stored temp, no end date."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        settings = store.get_settings()
        temp = settings.get("vacation_temp", 15.0)
        await store.async_save_settings(
            {
                "vacation_temp": temp,
                "vacation_until": VACATION_SENTINEL_UNTIL,
            }
        )
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Deactivate vacation mode."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_save_settings({"vacation_until": None})
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RoomMindGlobalClimateControlSwitch(CoordinatorEntity, SwitchEntity):
    """Master switch to enable or suspend RoomMind climate control globally."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_climate_control"
        self._attr_translation_key = "global_climate_control"
        self._attr_device_info = hub_device_info()
        self._attr_icon = "mdi:home-thermometer"
        self.entity_id = f"switch.{DOMAIN}_climate_control"

    @property
    def is_on(self) -> bool:
        """Return True if whole-home RoomMind climate control is active."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        settings = store.get_settings()
        return bool(settings.get("climate_control_active", True))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable whole-home RoomMind climate control."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_save_settings({"climate_control_active": True})
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Suspend whole-home RoomMind climate control."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_save_settings({"climate_control_active": False})
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class RoomMindSilentHvacSwitch(CoordinatorEntity, SwitchEntity):
    """Master switch to keep HVAC acoustic beeps muted 24/7 during RoomMind control."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: RoomMindCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{DOMAIN}_silent_hvac"
        self._attr_translation_key = "silent_hvac"
        self._attr_device_info = hub_device_info()
        self._attr_icon = "mdi:volume-off"
        self.entity_id = f"switch.{DOMAIN}_silent_hvac"

    @property
    def is_on(self) -> bool:
        """Return True when whole-home 24/7 silent HVAC mode is active."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        settings = store.get_settings()
        return bool(settings.get("silent_hvac_control", False))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable 24/7 silent HVAC control globally."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_save_settings({"silent_hvac_control": True})
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable 24/7 silent HVAC control globally."""
        store = self.coordinator.hass.data[DOMAIN]["store"]
        await store.async_save_settings({"silent_hvac_control": False})
        if getattr(self, "hass", None) is not None and getattr(self, "entity_id", None):
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
