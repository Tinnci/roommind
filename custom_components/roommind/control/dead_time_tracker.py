"""FOPDT dead-time step-response episode tracker for adaptive ACs."""

from __future__ import annotations

import math
from typing import Any

from ..const import MODE_HEATING
from .ac_overdrive import ACOverdriveManager
from .thermal_model import estimate_dead_time_minutes


class DeadTimeEpisodeTracker:
    """Harvest validated idle-to-active FOPDT dead-time episodes using 2-minute samples."""

    _SAMPLE_INTERVAL_S = 120.0
    _MAX_EPISODE_S = 45.0 * 60.0
    _MAX_PRE_HISTORY = 8
    _PRE_SLOPE_MIN_DT_S = 240.0
    _PRE_SLOPE_MAX_DT_S = 1200.0
    _MIN_PROGRESS_C = 1.0
    _SLOPE_THRESHOLD_C_PER_MIN = 0.06

    def __init__(self) -> None:
        self._episodes: dict[str, dict[str, Any]] = {}
        self._last_active: dict[str, str | None] = {}
        self._pre_history: dict[str, list[tuple[float, float]]] = {}
        self._entity_area: dict[str, str] = {}

    def observe(
        self,
        *,
        area_id: str,
        entity_id: str,
        room_temp_c: float,
        active_mode: str | None,
        window_open: bool,
        now_ts: float,
        overdrive_manager: ACOverdriveManager,
    ) -> None:
        """Advance episode state for one adaptive AC and record clean completed lags."""
        if not math.isfinite(room_temp_c):
            return
        self._entity_area[entity_id] = area_id
        history = self._pre_history.setdefault(entity_id, [])
        seen_before = entity_id in self._last_active
        prev_active = self._last_active.get(entity_id)

        if active_mode is None:
            self._episodes.pop(entity_id, None)
            if not history or now_ts - history[-1][0] >= self._SAMPLE_INTERVAL_S:
                history.append((now_ts, room_temp_c))
                if len(history) > self._MAX_PRE_HISTORY:
                    del history[: -self._MAX_PRE_HISTORY]
            self._last_active[entity_id] = None
            return

        ep = self._episodes.get(entity_id)
        if ep is None:
            if seen_before and prev_active is None and not window_open:
                pre_slope_c_per_min = 0.0
                for prev_ts, prev_temp in reversed(history):
                    dt_s = now_ts - prev_ts
                    if self._PRE_SLOPE_MIN_DT_S <= dt_s <= self._PRE_SLOPE_MAX_DT_S:
                        pre_slope_c_per_min = (room_temp_c - prev_temp) / (dt_s / 60.0)
                        break
                self._episodes[entity_id] = {
                    "area_id": area_id,
                    "heating": active_mode == MODE_HEATING,
                    "start_ts": now_ts,
                    "start_temp": room_temp_c,
                    "pre_slope_c_per_min": pre_slope_c_per_min,
                    "samples": [(now_ts, room_temp_c)],
                    "window_open": False,
                    "mode_changed": False,
                    "recorded": False,
                }
            self._last_active[entity_id] = active_mode
            return

        if window_open:
            ep["window_open"] = True
        if ep["heating"] != (active_mode == MODE_HEATING):
            ep["mode_changed"] = True
        if not ep["recorded"]:
            if now_ts - ep["start_ts"] > self._MAX_EPISODE_S:
                ep["recorded"] = True
            else:
                samples: list[tuple[float, float]] = ep["samples"]
                if now_ts - samples[-1][0] >= self._SAMPLE_INTERVAL_S:
                    samples.append((now_ts, room_temp_c))
                progress_c = (room_temp_c - ep["start_temp"]) if ep["heating"] else (ep["start_temp"] - room_temp_c)
                if progress_c >= self._MIN_PROGRESS_C and not ep["window_open"] and not ep["mode_changed"]:
                    measured_lag = estimate_dead_time_minutes(
                        samples,
                        command_ts=ep["start_ts"],
                        heating=ep["heating"],
                        slope_threshold_c_per_min=self._SLOPE_THRESHOLD_C_PER_MIN,
                    )
                    overdrive_manager.record_dead_time_episode(
                        entity_id,
                        heating=ep["heating"],
                        measured_lag_min=measured_lag,
                        progress_c=progress_c,
                        pre_slope_c_per_min=ep["pre_slope_c_per_min"],
                        window_open=ep["window_open"],
                        mode_changed=ep["mode_changed"],
                    )
                    ep["recorded"] = True
        self._last_active[entity_id] = active_mode

    def remove_room(self, area_id: str) -> None:
        """Remove all episode, active-mode, and baseline buffers for *area_id*."""
        for eid in [k for k, aid in self._entity_area.items() if aid == area_id]:
            self._entity_area.pop(eid, None)
            self._episodes.pop(eid, None)
            self._last_active.pop(eid, None)
            self._pre_history.pop(eid, None)
