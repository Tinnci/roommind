"""Estimate thermal coupling between adjacent rooms."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class RoomCouplingObservation:
    """Learned adjacent-room coupling strength."""

    room_id: str
    adjacent_room_id: str
    k: float
    confidence: float


class RoomCouplingManager:
    """Small EWMA estimator for room graph coupling coefficients."""

    def __init__(self) -> None:
        self._links: dict[tuple[str, str], RoomCouplingObservation] = {}

    def update(
        self,
        *,
        room_id: str,
        adjacent_room_id: str,
        room_temp: float,
        adjacent_temp: float,
        room_slope_c_per_h: float,
        outdoor_temp: float,
        outdoor_alpha: float,
        gate: float,
        idle: bool = True,
        window_open: bool = False,
        min_temp_delta: float = 1.0,
    ) -> RoomCouplingObservation:
        """Update k from one clean idle, closed-window room slope sample."""
        key = (room_id, adjacent_room_id)
        existing = self._links.get(key, RoomCouplingObservation(room_id, adjacent_room_id, 0.0, 0.0))
        if (
            not idle
            or window_open
            or gate <= 0.0
            or not all(
                math.isfinite(v)
                for v in (room_temp, adjacent_temp, room_slope_c_per_h, outdoor_temp, outdoor_alpha, gate)
            )
        ):
            return existing
        temp_delta = adjacent_temp - room_temp
        if abs(temp_delta) < min_temp_delta:
            return existing
        outdoor_term = outdoor_alpha * (outdoor_temp - room_temp)
        numerator = room_slope_c_per_h - outdoor_term
        sample = max(0.0, min(2.0, numerator / temp_delta))
        if sample == 0.0:
            return existing
        k = 0.8 * existing.k + 0.2 * sample if existing.confidence > 0 else sample
        confidence = min(1.0, existing.confidence + 0.05)
        observation = RoomCouplingObservation(room_id, adjacent_room_id, round(k, 4), round(confidence, 3))
        self._links[key] = observation
        return observation

    def remove_room(self, area_id: str) -> None:
        """Drop all learned coupling links referencing *area_id*."""
        for key in [k for k in self._links if k[0] == area_id or k[1] == area_id]:
            self._links.pop(key, None)

    def to_dict(self) -> dict[str, Any]:
        """Serialize learned coupling observations for thermal_data persistence."""
        return {
            f"{source}->{adjacent}": {"k": obs.k, "confidence": obs.confidence}
            for (source, adjacent), obs in self._links.items()
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> RoomCouplingManager:
        """Restore persisted coupling observations safely."""
        mgr = cls()
        if not isinstance(data, dict):
            return mgr
        for raw_key, raw_val in data.items():
            if not isinstance(raw_key, str) or "->" not in raw_key or not isinstance(raw_val, dict):
                continue
            source, adjacent = raw_key.split("->", 1)
            if not source or not adjacent:
                continue
            try:
                k = max(0.0, min(2.0, float(raw_val.get("k", 0.0))))
                confidence = max(0.0, min(1.0, float(raw_val.get("confidence", 0.0))))
            except TypeError, ValueError:
                continue
            if not (math.isfinite(k) and math.isfinite(confidence)):
                continue
            mgr._links[(source, adjacent)] = RoomCouplingObservation(
                source, adjacent, round(k, 4), round(confidence, 3)
            )
        return mgr

    def observations_for(self, room_id: str) -> list[RoomCouplingObservation]:
        """Return learned observations for one source room."""
        return [observation for (source, _), observation in self._links.items() if source == room_id]

    def coupling_terms_for(self, room_id: str, temperatures: dict[str, float], gate: float = 1.0) -> list[dict]:
        """Return RCModel coupling terms for a room."""
        terms = []
        for (source, adjacent), observation in self._links.items():
            if source == room_id and adjacent in temperatures and observation.confidence >= 0.7:
                terms.append(
                    {"area_id": adjacent, "temperature": temperatures[adjacent], "k": observation.k, "gate": gate}
                )
        return terms
