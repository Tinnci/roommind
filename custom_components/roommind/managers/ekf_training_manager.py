"""EKF training accumulation and batching for RoomMind."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..const import EKF_UPDATE_MIN_DT
from ..control.solar import SolarExposure

if TYPE_CHECKING:
    from ..control.thermal_model import RoomModelManager, TemperatureObservation

_LOGGER = logging.getLogger(__name__)

# Skip idle parameter learning immediately after heating/cooling stops so fast
# post-shutoff air-plume/wall-equilibration drops do not inflate U (alpha).
POST_ACTIVE_SETTLING_MINUTES = 15.0


class EkfTrainingManager:
    """Manages EKF training accumulation and batched updates per room."""

    def __init__(self, model_manager: RoomModelManager) -> None:
        self._model_manager = model_manager
        self._accumulated_dt: dict[str, float] = {}
        self._accumulated_mode: dict[str, str] = {}
        self._accumulated_pf: dict[str, float] = {}
        self._accumulated_q_vent: dict[str, float] = {}
        self._settling_remaining: dict[str, float] = {}
        self._interrupted: set[str] = set()
        self.last_temps: dict[str, float] = {}

    def set_model_manager(self, model_manager: RoomModelManager) -> None:
        """Update the model manager reference (used after full thermal reset)."""
        self._model_manager = model_manager

    def flush(
        self,
        area_id: str,
        current_temp: float,
        T_outdoor: float,
        can_heat: bool,
        can_cool: bool,
        q_solar: float,
        q_residual: float = 0.0,
        shading_factor: float = 1.0,
        q_occupancy: float = 0.0,
        q_vent: float = 0.0,
        current_observations: list[TemperatureObservation] | None = None,
    ) -> None:
        """Flush accumulated EKF update (on mode change or window open)."""
        accumulated = self._accumulated_dt.pop(area_id, 0.0)
        prev_mode = self._accumulated_mode.pop(area_id, None)
        pf = self._accumulated_pf.pop(area_id, 1.0)
        vent = self._accumulated_q_vent.pop(area_id, q_vent)
        if accumulated > 0 and prev_mode is not None:
            shaded_solar = SolarExposure(raw_solar=q_solar, shading_factor=shading_factor).shaded_solar
            self._update_model(
                area_id=area_id,
                current_temp=current_temp,
                current_observations=current_observations,
                T_outdoor=T_outdoor,
                mode=prev_mode,
                dt_minutes=accumulated,
                can_heat=can_heat,
                can_cool=can_cool,
                power_fraction=pf,
                q_solar=shaded_solar,
                q_residual=q_residual,
                q_occupancy=q_occupancy,
                q_vent=vent,
            )

    def process(
        self,
        area_id: str,
        current_temp: float,
        T_outdoor: float,
        ekf_mode: str | None,
        ekf_pf: float,
        window_open: bool,
        raw_open: bool,
        q_residual: float,
        shading_factor: float,
        q_solar: float,
        can_heat: bool,
        can_cool: bool,
        dt_minutes: float,
        q_occupancy: float = 0.0,
        q_vent: float = 0.0,
        current_observations: list[TemperatureObservation] | None = None,
    ) -> None:
        """Process an EKF training step for a room.

        Contains the full training decision tree: window open, raw open
        (within delay), unobservable mode, or normal accumulation.
        """
        if ekf_mode is None:
            # The current endpoint includes unknown HVAC work. It cannot close
            # a batch labeled with the previous mode, even when a window is open.
            self.clear(area_id)
            self._model_manager.observe_temperature(area_id, current_temp)
        elif area_id in self._interrupted:
            # Resume at a known endpoint; do not learn across the feedback gap.
            self._interrupted.discard(area_id)
            self._model_manager.observe_temperature(area_id, current_temp)
        elif window_open or raw_open:
            self.flush(
                area_id,
                current_temp,
                T_outdoor,
                can_heat,
                can_cool,
                q_solar,
                q_residual=q_residual,
                shading_factor=shading_factor,
                q_occupancy=q_occupancy,
                q_vent=q_vent,
                current_observations=current_observations,
            )
            self._accumulated_dt.pop(area_id, None)
            self._accumulated_mode.pop(area_id, None)
            self._accumulated_pf.pop(area_id, None)
            self._accumulated_q_vent.pop(area_id, None)
            # Always track temperature state to prevent stale _x[0]
            # when normal learning resumes.  Only learn k_window when
            # HVAC is observed idle and no residual heat remains.
            self._model_manager.update_window_open(
                area_id,
                current_temp,
                T_outdoor,
                dt_minutes,
                learn_k_window=(window_open and ekf_mode == "idle" and q_residual == 0.0),
            )
        else:
            prev_mode = self._accumulated_mode.get(area_id)
            if prev_mode is not None and prev_mode != ekf_mode:
                self.flush(
                    area_id,
                    current_temp,
                    T_outdoor,
                    can_heat,
                    can_cool,
                    q_solar,
                    q_residual=q_residual,
                    shading_factor=shading_factor,
                    q_occupancy=q_occupancy,
                    q_vent=q_vent,
                    current_observations=current_observations,
                )
                if prev_mode in ("heating", "cooling") and ekf_mode == "idle":
                    self._settling_remaining[area_id] = POST_ACTIVE_SETTLING_MINUTES
                elif ekf_mode in ("heating", "cooling"):
                    self._settling_remaining.pop(area_id, None)

            if ekf_mode == "idle" and area_id in self._settling_remaining:
                remaining = self._settling_remaining[area_id] - dt_minutes
                if remaining > 0.0:
                    self._settling_remaining[area_id] = remaining
                else:
                    self._settling_remaining.pop(area_id, None)
                self._model_manager.observe_temperature(area_id, current_temp)
                self.last_temps[area_id] = current_temp
                return

            old_dt = self._accumulated_dt.get(area_id, 0.0)
            new_dt = old_dt + dt_minutes
            if new_dt > 0:
                old_pf = self._accumulated_pf.get(area_id, 1.0)
                self._accumulated_pf[area_id] = (old_pf * old_dt + ekf_pf * dt_minutes) / new_dt
                old_vent = self._accumulated_q_vent.get(area_id, q_vent)
                self._accumulated_q_vent[area_id] = (old_vent * old_dt + q_vent * dt_minutes) / new_dt
            self._accumulated_dt[area_id] = new_dt
            self._accumulated_mode[area_id] = ekf_mode

            if self._accumulated_dt[area_id] >= EKF_UPDATE_MIN_DT:
                pf = self._accumulated_pf.pop(area_id, 1.0)
                vent = self._accumulated_q_vent.pop(area_id, q_vent)
                shaded_solar = SolarExposure(raw_solar=q_solar, shading_factor=shading_factor).shaded_solar
                self._update_model(
                    area_id=area_id,
                    current_temp=current_temp,
                    current_observations=current_observations,
                    T_outdoor=T_outdoor,
                    mode=ekf_mode,
                    dt_minutes=self._accumulated_dt[area_id],
                    can_heat=can_heat,
                    can_cool=can_cool,
                    power_fraction=pf,
                    q_solar=shaded_solar,
                    q_residual=q_residual,
                    q_occupancy=q_occupancy,
                    q_vent=vent,
                )
                self._accumulated_dt[area_id] = 0.0

        self.last_temps[area_id] = current_temp

    def _update_model(
        self,
        *,
        area_id: str,
        current_temp: float,
        current_observations: list[TemperatureObservation] | None,
        T_outdoor: float,
        mode: str,
        dt_minutes: float,
        can_heat: bool,
        can_cool: bool,
        power_fraction: float,
        q_solar: float,
        q_residual: float,
        q_occupancy: float,
        q_vent: float,
    ) -> None:
        """Update the room model through the scalar or multi-observation path."""
        if current_observations:
            self._model_manager.update_observations(
                area_id,
                current_observations,
                T_outdoor,
                mode,
                dt_minutes,
                can_heat=can_heat,
                can_cool=can_cool,
                power_fraction=power_fraction,
                q_solar=q_solar,
                q_residual=q_residual,
                q_occupancy=q_occupancy,
                q_vent=q_vent,
            )
            return

        self._model_manager.update(
            area_id,
            current_temp,
            T_outdoor,
            mode,
            dt_minutes,
            can_heat=can_heat,
            can_cool=can_cool,
            power_fraction=power_fraction,
            q_solar=q_solar,
            q_residual=q_residual,
            q_occupancy=q_occupancy,
            q_vent=q_vent,
        )

    def clear(self, area_id: str) -> None:
        """Discard an interrupted batch and require a fresh endpoint on resumption."""
        self._accumulated_dt.pop(area_id, None)
        self._accumulated_mode.pop(area_id, None)
        self._accumulated_pf.pop(area_id, None)
        self._accumulated_q_vent.pop(area_id, None)
        self._settling_remaining.pop(area_id, None)
        self._interrupted.add(area_id)

    def remove_room(self, area_id: str) -> None:
        """Clean up all state for a removed room."""
        self.clear(area_id)
        self._interrupted.discard(area_id)
        self.last_temps.pop(area_id, None)
