"""Advisory-only weather policy signals derived from indoor state and forecasts."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any

from .mold_utils import dew_point


def _finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _is_wet_condition(entry: dict[str, Any]) -> bool:
    cond = str(entry.get("condition") or "").lower()
    precip = _finite_float(entry.get("precipitation")) or 0.0
    return precip > 0.0 or any(tok in cond for tok in ("rain", "snow", "sleet", "storm", "pour"))


def _parse_hour_label(raw_dt: Any) -> str | None:
    if isinstance(raw_dt, datetime):
        return raw_dt.strftime("%H:%M")
    if not isinstance(raw_dt, str) or not raw_dt:
        return None
    try:
        parsed = datetime.fromisoformat(raw_dt)
    except ValueError:
        return None
    return parsed.strftime("%H:%M")


def evaluate_weather_advisory(
    *,
    outdoor_temp_c: float | None,
    outdoor_humidity: float | None,
    hourly_forecast: list[dict[str, Any]] | None = None,
    daily_forecast: list[dict[str, Any]] | None = None,
    room_temp_c: float | None = None,
    room_humidity: float | None = None,
    outdoor_pm25: float | None = None,
    current_condition: str | None = None,
) -> dict[str, Any]:
    """Compute non-intrusive ventilation, cold-snap, and humidity advisories."""
    out_t = _finite_float(outdoor_temp_c)
    out_rh = _finite_float(outdoor_humidity)
    in_t = _finite_float(room_temp_c)
    in_rh = _finite_float(room_humidity)
    pm25 = _finite_float(outdoor_pm25)

    out_dp = round(dew_point(out_t, out_rh), 1) if out_t is not None and out_rh is not None and out_rh > 0 else None
    in_dp = round(dew_point(in_t, in_rh), 1) if in_t is not None and in_rh is not None and in_rh > 0 else None

    hourly = hourly_forecast or []
    window_24h = hourly[:24]
    temps_24h = [t for e in window_24h if (t := _finite_float(e.get("temperature"))) is not None]
    hums_24h = [h for e in window_24h if (h := _finite_float(e.get("humidity"))) is not None]
    next_24h_min = min(temps_24h) if temps_24h else None
    next_24h_max = max(temps_24h) if temps_24h else None
    max_hum_24h = max(hums_24h) if hums_24h else None
    min_hum_24h = min(hums_24h) if hums_24h else None

    if daily_forecast:
        for d in daily_forecast[:2]:
            dlow = _finite_float(d.get("templow"))
            if dlow is not None:
                next_24h_min = dlow if next_24h_min is None else min(next_24h_min, dlow)
            dhum = _finite_float(d.get("humidity"))
            if dhum is not None:
                min_hum_24h = dhum if min_hum_24h is None else min(min_hum_24h, dhum)
                max_hum_24h = dhum if max_hum_24h is None else max(max_hum_24h, dhum)

    cond_lower = str(current_condition or "").lower()
    wet_now = any(tok in cond_lower for tok in ("rain", "snow", "sleet", "storm", "pour"))
    cold_snap_risk = bool(
        (next_24h_min is not None and next_24h_min <= 2.0)
        or (out_t is not None and next_24h_min is not None and (out_t - next_24h_min) >= 6.0)
    )
    dry_air_risk = bool(
        (out_dp is not None and out_dp <= -2.0) or (min_hum_24h is not None and min_hum_24h < 35.0)
    )
    humidity_risk = bool(
        (out_rh is not None and out_rh >= 70.0)
        or (max_hum_24h is not None and max_hum_24h >= 75.0)
        or (out_dp is not None and in_dp is not None and out_dp >= in_dp)
    )

    if wet_now:
        vent_advice = "avoid"
        vent_reason = "precipitation"
    elif pm25 is not None and pm25 >= 100.0:
        vent_advice = "avoid"
        vent_reason = "high_pm25"
    elif out_dp is not None and in_dp is not None and out_dp >= in_dp - 0.5:
        vent_advice = "avoid"
        vent_reason = "outdoor_more_humid"
    elif pm25 is not None and pm25 >= 75.0:
        vent_advice = "caution"
        vent_reason = "moderate_pm25"
    elif out_rh is not None and out_rh >= 70.0:
        vent_advice = "caution"
        vent_reason = "high_outdoor_rh"
    elif out_dp is not None and in_dp is not None and out_dp < in_dp - 1.0:
        vent_advice = "good"
        vent_reason = "dry_air_available"
    else:
        vent_advice = "caution"
        vent_reason = "neutral"

    # Scan next 18 hours for the best non-wet, lowest-dew-point ventilation hour.
    best_vent_window: str | None = None
    best_score: float | None = None
    for entry in hourly[:18]:
        if _is_wet_condition(entry):
            continue
        et = _finite_float(entry.get("temperature"))
        eh = _finite_float(entry.get("humidity"))
        label = _parse_hour_label(entry.get("datetime"))
        if et is None or eh is None or eh <= 0 or label is None:
            continue
        edp = dew_point(et, eh)
        # Trade off dryness (dew point) against sensible heat loss (temperature)
        # so equally dry warm afternoons beat freezing nights.
        score = edp - 0.25 * et
        if best_score is None or score < best_score:
            best_score = score
            best_vent_window = label

    return {
        "outdoor_dew_point_c": out_dp,
        "indoor_dew_point_c": in_dp,
        "ventilation_advice": vent_advice,
        "ventilation_reason": vent_reason,
        "best_vent_hour": best_vent_window,
        "cold_snap_risk": cold_snap_risk,
        "dry_air_risk": dry_air_risk,
        "humidity_risk": humidity_risk,
        "next_24h_min_temp_c": round(next_24h_min, 1) if next_24h_min is not None else None,
        "next_24h_max_temp_c": round(next_24h_max, 1) if next_24h_max is not None else None,
    }
