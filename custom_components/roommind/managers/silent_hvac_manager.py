"""Coordinate 24/7 silent HVAC control with beep-policy-capable climate devices."""

from __future__ import annotations

import inspect
import logging
import time
from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from ..const import make_roommind_context

_LOGGER = logging.getLogger(__name__)
_RETRY_SECONDS = 120.0
_BEEP_POLICY_ALWAYS_SILENT = "always_silent"
_BEEP_POLICY_ALWAYS_ON = "always_on"


class SilentHvacManager:
    """Sync RoomMind's 24/7 silent toggle with sibling device beep-policy selects."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._managed_selects: set[str] = set()
        self._retry_after: dict[str, float] = {}

    @staticmethod
    def _room_climate_entity_ids(room: Mapping[str, Any]) -> list[str]:
        """Return deduplicated climate entity IDs configured for a room."""
        seen: set[str] = set()
        ordered: list[str] = []
        for device in room.get("devices", []) or ():
            eid = device.get("entity_id") if isinstance(device, Mapping) else None
            if isinstance(eid, str) and eid and eid not in seen:
                seen.add(eid)
                ordered.append(eid)
        for key in ("acs", "thermostats"):
            for eid in room.get(key, []) or ():
                if isinstance(eid, str) and eid and eid not in seen:
                    seen.add(eid)
                    ordered.append(eid)
        return ordered

    def _find_beep_policy_select(self, climate_entity_id: str) -> str | None:
        """Locate the sibling ``select.*_beep_policy`` on the same HA device."""
        try:
            ent_reg = er.async_get(self.hass)
        except Exception:  # noqa: BLE001
            return None
        if ent_reg is None:
            return None
        climate_entry = ent_reg.async_get(climate_entity_id)
        if climate_entry is None or not getattr(climate_entry, "device_id", None):
            return None
        for entry in er.async_entries_for_device(ent_reg, climate_entry.device_id):
            if getattr(entry, "disabled_by", None) is not None:
                continue
            eid = getattr(entry, "entity_id", "")
            if not eid.startswith("select."):
                continue
            translation_key = getattr(entry, "translation_key", None)
            unique_id = getattr(entry, "unique_id", "") or ""
            if translation_key == "beep_policy" or unique_id.endswith("_beep_policy") or eid.endswith("_beep_policy"):
                return str(eid)
        return None

    async def _async_select_option(self, area_id: str, select_eid: str, option: str) -> None:
        """Call ``select.select_option`` on a sibling policy entity with cooldown."""
        now = time.monotonic()
        if now < self._retry_after.get(select_eid, 0.0):
            return
        self._retry_after[select_eid] = now + _RETRY_SECONDS
        try:
            result = self.hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": select_eid, "option": option},
                blocking=True,
                context=make_roommind_context(),
            )
            if inspect.isawaitable(result):
                await result
        except Exception:  # noqa: BLE001
            _LOGGER.warning(
                "Room '%s': failed setting '%s' to '%s'",
                area_id,
                select_eid,
                option,
                exc_info=True,
            )

    async def async_sync_room(
        self,
        area_id: str,
        room: Mapping[str, Any],
        *,
        room_silent: bool,
    ) -> bool:
        """Synchronize sibling beep policies and return effective 24/7 mute status."""
        ac_always_silent = False
        for climate_eid in self._room_climate_entity_ids(room):
            state = self.hass.states.get(climate_eid)
            if state is None:
                continue
            attrs = getattr(state, "attributes", None) or {}
            if attrs.get("beep_policy") == _BEEP_POLICY_ALWAYS_SILENT:
                ac_always_silent = True
            if not attrs.get("silent_control_supported"):
                continue

            select_eid = self._find_beep_policy_select(climate_eid)
            if not select_eid:
                continue
            sel_state = self.hass.states.get(select_eid)
            if sel_state is None:
                continue
            options = tuple((getattr(sel_state, "attributes", None) or {}).get("options") or ())

            if room_silent:
                self._managed_selects.add(select_eid)
                if sel_state.state != _BEEP_POLICY_ALWAYS_SILENT and _BEEP_POLICY_ALWAYS_SILENT in options:
                    await self._async_select_option(area_id, select_eid, _BEEP_POLICY_ALWAYS_SILENT)
            elif select_eid in self._managed_selects:
                if sel_state.state == _BEEP_POLICY_ALWAYS_SILENT and _BEEP_POLICY_ALWAYS_ON in options:
                    await self._async_select_option(area_id, select_eid, _BEEP_POLICY_ALWAYS_ON)
                self._managed_selects.discard(select_eid)
                self._retry_after.pop(select_eid, None)

        return bool(room_silent or ac_always_silent)
