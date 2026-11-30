"""Best-effort control of configured fan and climate airflow devices."""

from __future__ import annotations

import inspect
import logging
import time
from dataclasses import dataclass
from typing import Any

from homeassistant.components.climate import ClimateEntityFeature
from homeassistant.core import HomeAssistant

from ..const import ROOMMIND_CONTEXT_ID, make_roommind_context
from .airflow_command_plan import (
    OUTCOME_BLOCKED_BY_MODE,
    AirflowCommandPlan,
    plan_climate_airflow,
    plan_fan_airflow,
    supports_feature,
)
from .airflow_levels import fan_mode_level, fan_preset_mode_level, resolve_fan_mode_for_policy
from .environmental_factor_manager import AIRFLOW_ROLE_VENTILATION

_LOGGER = logging.getLogger(__name__)

OUTCOME_FAILED = "failed"
COMMAND_LEVEL_TOLERANCE = 0.15
MANUAL_FAN_HOLDOUT_SECONDS = 3600.0


@dataclass(frozen=True, slots=True)
class AirflowRuntimeContext:
    """Transient control state kept separate from persisted room config."""

    night_active: bool = False
    presence_away: bool = False
    rapid_recovery_active: bool = False


_DEFAULT_RUNTIME_CONTEXT = AirflowRuntimeContext()


class AirflowControlManager:
    """Apply MPC-selected airflow levels through HA fan/climate services."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._last_commands: dict[tuple[str, str], tuple[tuple[str, Any], ...]] = {}
        self._roommind_fan_only: set[str] = set()
        self._assumed_commands: dict[str, dict[str, Any]] = {}
        self._manual_holdout_until: dict[str, float] = {}
        self._last_commanded_fan_on: dict[str, bool] = {}

    def clear_manual_holdout(self, entity_id: str | None = None) -> None:
        """Clear manual fan override holdouts for one entity or all entities."""
        if entity_id is None:
            self._manual_holdout_until.clear()
        else:
            self._manual_holdout_until.pop(entity_id, None)

    def _check_manual_fan_holdout(self, area_id: str, entity_id: str) -> bool:
        """Detect external fan turn-off and honor temporary manual holdout."""
        now = time.monotonic()
        if now < self._manual_holdout_until.get(entity_id, 0.0):
            return True
        if self._last_commanded_fan_on.get(entity_id) is not True:
            return False
        state = self.hass.states.get(entity_id)
        if state is None or str(state.state) != "off":
            return False
        ctx_parent = getattr(getattr(state, "context", None), "parent_id", None)
        if ctx_parent == ROOMMIND_CONTEXT_ID:
            return False
        self._manual_holdout_until[entity_id] = now + MANUAL_FAN_HOLDOUT_SECONDS
        self._last_commanded_fan_on[entity_id] = False
        for key in [k for k in self._last_commands if k[0] == entity_id]:
            self._last_commands.pop(key, None)
        _LOGGER.info(
            "Room '%s': external fan turn-off detected on '%s'; holding airflow automation for %ds",
            area_id,
            entity_id,
            int(MANUAL_FAN_HOLDOUT_SECONDS),
        )
        return True

    async def async_apply(
        self,
        area_id: str,
        room: dict,
        *,
        mode: str,
        level: float | None = None,
        mix_level: float | None = None,
        vent_level: float | None = None,
        context: AirflowRuntimeContext = _DEFAULT_RUNTIME_CONTEXT,
    ) -> list[dict[str, Any]]:
        """Apply normalized role-specific airflow levels to configured devices."""
        legacy_target = _clamp_level(level) if level is not None else None
        mix_target = _clamp_level(mix_level if mix_level is not None else (legacy_target or 0.0))
        vent_target = _clamp_level(vent_level if vent_level is not None else (legacy_target or 0.0))
        night_active = context.night_active
        away_active = context.presence_away
        night_cap = room.get("max_fan_level_night")
        fan_speed_mode = str(room.get("fan_speed_mode") or "auto").strip()
        capped_by_night = False
        if night_active and night_cap is not None:
            capped_mix = min(mix_target, _clamp_level(float(night_cap)))
            capped_by_night = capped_mix < mix_target
            mix_target = capped_mix
        statuses: list[dict[str, Any]] = []
        handled_eids: set[str] = set()
        for config in room.get("airflow_devices", []) or []:
            entity_id = config.get("entity_id", "")
            if not entity_id:
                continue
            handled_eids.add(entity_id)
            role = config.get("role", "")
            target = vent_target if role == AIRFLOW_ROLE_VENTILATION else mix_target
            domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
            status = self._base_status(entity_id, domain, role, target)
            status["night_mode_active"] = night_active
            status["night_capped"] = capped_by_night and role != AIRFLOW_ROLE_VENTILATION
            if not config.get("controllable", False) or not config.get("control_enabled", False):
                status.update({"outcome": OUTCOME_BLOCKED_BY_MODE, "skip_reason": "control_disabled"})
                statuses.append(status)
                continue
            policy = fan_speed_mode if role != AIRFLOW_ROLE_VENTILATION and fan_speed_mode.lower() != "auto" else None
            effective_night_cap = (
                _clamp_level(float(night_cap))
                if night_active and night_cap is not None and role != AIRFLOW_ROLE_VENTILATION
                else None
            )
            try:
                if domain == "fan":
                    if self._check_manual_fan_holdout(area_id, entity_id):
                        status.update({"outcome": OUTCOME_BLOCKED_BY_MODE, "skip_reason": "manual_override_holdout"})
                        statuses.append(status)
                        continue
                    fan_result = await self._apply_fan(
                        area_id,
                        entity_id,
                        config,
                        target,
                        fan_speed_policy=policy,
                        night_cap=effective_night_cap,
                    )
                    last_svc = str(fan_result.get("last_service") or "").split(".")[-1]
                    if last_svc in ("turn_on", "set_percentage", "set_preset_mode"):
                        self._last_commanded_fan_on[entity_id] = target > 0.0
                    elif last_svc == "turn_off":
                        self._last_commanded_fan_on[entity_id] = False
                    status.update(fan_result)
                elif domain == "climate":
                    status.update(
                        await self._apply_climate(
                            area_id,
                            entity_id,
                            config,
                            target,
                            mode,
                            night_active,
                            away_active,
                            fan_speed_policy=policy,
                            night_cap=effective_night_cap,
                        )
                    )
                else:
                    status.update({"outcome": OUTCOME_BLOCKED_BY_MODE, "skip_reason": "unsupported_domain"})
            except Exception:  # noqa: BLE001
                _LOGGER.warning("Room '%s': airflow command failed for '%s'", area_id, entity_id, exc_info=True)
                status.update({"outcome": OUTCOME_FAILED, "skip_reason": "service_error"})
            status["roommind_fan_only"] = entity_id in self._roommind_fan_only
            status.update(self._assumed_status(entity_id, config))
            statuses.append(status)

        await self._apply_room_climate_fan_policy(
            area_id,
            room,
            handled_eids=handled_eids,
            fan_speed_mode=fan_speed_mode,
            night_active=night_active,
            night_cap=_clamp_level(float(night_cap)) if night_cap is not None else None,
        )
        return statuses

    async def _apply_room_climate_fan_policy(
        self,
        area_id: str,
        room: dict,
        *,
        handled_eids: set[str],
        fan_speed_mode: str,
        night_active: bool,
        night_cap: float | None,
    ) -> None:
        explicit_policy = fan_speed_mode.lower() != "auto"
        apply_night_cap = night_active and night_cap is not None
        if not explicit_policy and not apply_night_cap:
            return
        for device in room.get("devices", []) or []:
            eid = device.get("entity_id", "") if isinstance(device, dict) else ""
            if not eid or eid in handled_eids or not eid.startswith("climate."):
                continue
            state = self.hass.states.get(eid)
            if state is None or str(state.state) in ("off", "unavailable", "unknown"):
                continue
            attrs = state.attributes or {}
            fan_modes = [str(item) for item in attrs.get("fan_modes") or []]
            if not fan_modes or not supports_feature(attrs, ClimateEntityFeature.FAN_MODE):
                continue
            current_hvac = str(state.state)
            current_fan = attrs.get("fan_mode")
            cap = night_cap if apply_night_cap else None
            if not explicit_policy:
                if (
                    current_hvac == "dry"
                    or current_fan is None
                    or cap is None
                    or fan_mode_level(str(current_fan), fan_modes) <= cap + 0.05
                ):
                    continue
                desired = resolve_fan_mode_for_policy("auto", fan_modes, night_cap=cap)
            else:
                if current_hvac == "dry" and fan_speed_mode.lower() not in [m.lower() for m in fan_modes]:
                    continue
                desired = resolve_fan_mode_for_policy(fan_speed_mode, fan_modes, night_cap=cap)
            if desired and current_fan != desired:
                try:
                    await self._call(
                        area_id,
                        "climate",
                        "set_fan_mode",
                        {"entity_id": eid, "fan_mode": desired},
                    )
                except Exception:  # noqa: BLE001
                    _LOGGER.warning("Room '%s': climate fan policy failed for '%s'", area_id, eid, exc_info=True)

    async def _apply_fan(
        self,
        area_id: str,
        entity_id: str,
        config: dict,
        level: float,
        *,
        fan_speed_policy: str | None = None,
        night_cap: float | None = None,
    ) -> dict[str, Any]:
        state = self.hass.states.get(entity_id)
        attrs = state.attributes if state else {}
        plan = plan_fan_airflow(
            entity_id=entity_id,
            config=config,
            attrs=attrs,
            level=level,
            fan_speed_policy=fan_speed_policy,
            night_cap=night_cap,
        )
        return await self._execute_plan(area_id, entity_id, plan)

    async def _apply_climate(
        self,
        area_id: str,
        entity_id: str,
        config: dict,
        level: float,
        mode: str,
        night_active: bool = False,
        away_active: bool = False,
        *,
        fan_speed_policy: str | None = None,
        night_cap: float | None = None,
    ) -> dict[str, Any]:
        state = self.hass.states.get(entity_id)
        attrs = state.attributes if state else {}
        current_hvac_mode = str(state.state) if state else ""
        plan = plan_climate_airflow(
            entity_id=entity_id,
            config=config,
            attrs=attrs,
            current_hvac_mode=current_hvac_mode,
            level=level,
            mode=mode,
            roommind_fan_only_owned=entity_id in self._roommind_fan_only,
            night_active=night_active,
            away_active=away_active,
            fan_speed_policy=fan_speed_policy,
            night_cap=night_cap,
        )
        return await self._execute_plan(area_id, entity_id, plan)

    async def _execute_plan(self, area_id: str, entity_id: str, plan: AirflowCommandPlan) -> dict[str, Any]:
        last_service = None
        for command in plan.commands:
            if await self._call(area_id, command.domain, command.service, command.data):
                last_service = command.service_name

        if plan.fan_only_ownership == "add":
            self._roommind_fan_only.add(entity_id)
        elif plan.fan_only_ownership == "discard":
            self._roommind_fan_only.discard(entity_id)

        if plan.assumed_level is not None:
            self._record_assumed_command(entity_id, plan.assumed_level)

        status: dict[str, Any] = {
            "outcome": plan.outcome,
            "last_service": last_service,
            "skipped_services": plan.skipped_services,
        }
        if plan.skip_reason:
            status["skip_reason"] = plan.skip_reason
        return status

    async def _call(self, area_id: str, domain: str, service: str, data: dict) -> bool:
        entity_id = data.get("entity_id", "")
        if entity_id and getattr(self.hass, "is_running", True) is False and self.hass.states.get(entity_id) is None:
            _LOGGER.debug(
                "Room '%s': deferring airflow %s.%s on '%s' until startup completes",
                area_id,
                domain,
                service,
                entity_id,
            )
            return False
        if entity_id:
            ent_state = self.hass.states.get(entity_id)
            if ent_state is not None and str(ent_state.state) in ("unavailable", "unknown"):
                _LOGGER.debug(
                    "Room '%s': skipping airflow %s.%s on unavailable entity '%s'",
                    area_id,
                    domain,
                    service,
                    entity_id,
                )
                return False
        cache_key = (entity_id, service)
        signature = tuple(sorted(data.items()))
        if self._last_commands.get(cache_key) == signature:
            return False

        result = self.hass.services.async_call(
            domain,
            service,
            data,
            blocking=True,
            context=make_roommind_context(),
        )
        if inspect.isawaitable(result):
            await result
        self._last_commands[cache_key] = signature
        _LOGGER.debug("Room '%s': airflow %s.%s %s", area_id, domain, service, data)
        return True

    def _base_status(self, entity_id: str, domain: str, role: str, level: float) -> dict[str, Any]:
        state = self.hass.states.get(entity_id)
        observed_q = None
        if state is not None:
            attrs = state.attributes
            if domain == "fan":
                observed_q = _fan_observed_q(str(state.state), attrs)
            elif domain == "climate":
                observed_q = _climate_observed_q(str(state.state), attrs)
        return {
            "entity_id": entity_id,
            "domain": domain,
            "role": role,
            "planned_level": level,
            "observed_q": observed_q,
            "outcome": OUTCOME_BLOCKED_BY_MODE,
            "skip_reason": "",
            "last_service": None,
            "roommind_fan_only": entity_id in self._roommind_fan_only,
            "skipped_services": [],
        }

    def _record_assumed_command(self, entity_id: str, level: float) -> None:
        level = _clamp_level(level)
        existing = self._assumed_commands.get(entity_id)
        if existing and existing.get("level") == level:
            return
        self._assumed_commands[entity_id] = {
            "level": level,
            "at": time.time(),
            "awaiting_first_status": True,
        }

    def _assumed_status(self, entity_id: str, config: dict) -> dict[str, Any]:
        command = self._assumed_commands.get(entity_id)
        if not command:
            return {"assumed_state_confidence": "observed", "commanded_level": None, "commanded_at": None}
        ttl_raw = config.get("assumed_state_ttl_s", 120)
        ttl = max(0.0, float(120 if ttl_raw is None else ttl_raw))
        age = time.time() - float(command["at"])
        if age > ttl:
            confidence = "stale"
        else:
            state = self.hass.states.get(entity_id)
            observed = None
            if state is not None:
                domain = entity_id.split(".", 1)[0] if "." in entity_id else ""
                observed = _fan_observed_q(str(state.state), state.attributes) if domain == "fan" else None
                if domain == "climate":
                    observed = _climate_observed_q(str(state.state), state.attributes)
            confidence = _command_confidence(command, observed)
        return {
            "assumed_state_confidence": confidence,
            "commanded_level": command["level"],
            "commanded_at": command["at"],
        }


def _clamp_level(level: float) -> float:
    return max(0.0, min(1.0, float(level)))


def _command_confidence(command: dict[str, Any], observed: float | None) -> str:
    awaiting_first_status = bool(command.pop("awaiting_first_status", False))
    if observed is None:
        return "assumed"
    if abs(observed - float(command["level"])) <= COMMAND_LEVEL_TOLERANCE:
        return "observed"
    if awaiting_first_status:
        return "assumed"
    return "conflicting"


def _fan_observed_q(state: str, attrs: dict[str, Any]) -> float:
    if state == "off":
        return 0.0
    percentage = attrs.get("percentage")
    preset_mode = attrs.get("preset_mode")
    preset_modes = [str(item) for item in attrs.get("preset_modes") or []]
    if percentage is not None:
        try:
            q = _clamp_level(float(percentage) / 100.0)
        except TypeError, ValueError:
            return 1.0
        if q > 0.0 or not preset_mode:
            return q
        return fan_preset_mode_level(preset_mode, preset_modes)
    if preset_mode:
        return fan_preset_mode_level(preset_mode, preset_modes)
    return 1.0


def _climate_observed_q(state: str, attrs: dict[str, Any]) -> float:
    if state == "off":
        return 0.0
    fan_modes = [str(item) for item in attrs.get("fan_modes") or []]
    fan_mode = attrs.get("fan_mode")
    if fan_mode:
        return fan_mode_level(str(fan_mode), fan_modes)
    return 1.0 if state == "fan_only" else 0.0
