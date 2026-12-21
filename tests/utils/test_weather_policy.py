"""Tests for advisory-only weather policy signals."""

from __future__ import annotations

from custom_components.roommind.utils.weather_policy import evaluate_weather_advisory


def test_dry_sunny_afternoon_identifies_good_vent_window_and_cold_snap():
    advisory = evaluate_weather_advisory(
        outdoor_temp_c=7.0,
        outdoor_humidity=43.0,
        room_temp_c=16.0,
        room_humidity=59.0,
        outdoor_pm25=40.0,
        current_condition="sunny",
        hourly_forecast=[
            {"datetime": "2026-12-21T13:00:00+08:00", "temperature": 7.0, "humidity": 43.0, "condition": "sunny"},
            {"datetime": "2026-12-21T23:00:00+08:00", "temperature": 1.0, "humidity": 65.0, "condition": "cloudy"},
        ],
    )
    assert advisory["ventilation_advice"] == "good"
    assert advisory["ventilation_reason"] == "dry_air_available"
    assert advisory["best_vent_hour"] == "13:00"
    assert advisory["cold_snap_risk"] is True
    assert advisory["dry_air_risk"] is True


def test_rainy_or_high_pm25_advises_avoiding_ventilation():
    rainy = evaluate_weather_advisory(
        outdoor_temp_c=10.0,
        outdoor_humidity=78.0,
        room_temp_c=18.0,
        room_humidity=55.0,
        current_condition="rainy",
    )
    assert rainy["ventilation_advice"] == "avoid"
    assert rainy["ventilation_reason"] == "precipitation"
    assert rainy["humidity_risk"] is True

    smog = evaluate_weather_advisory(
        outdoor_temp_c=6.0,
        outdoor_humidity=45.0,
        room_temp_c=18.0,
        room_humidity=55.0,
        outdoor_pm25=120.0,
        current_condition="cloudy",
    )
    assert smog["ventilation_advice"] == "avoid"
    assert smog["ventilation_reason"] == "high_pm25"


def test_best_vent_hour_accepts_datetime_objects():
    from datetime import UTC, datetime

    advisory = evaluate_weather_advisory(
        outdoor_temp_c=4.0,
        outdoor_humidity=58.0,
        room_temp_c=16.0,
        room_humidity=59.0,
        hourly_forecast=[
            {"datetime": datetime(2026, 12, 21, 14, 0, tzinfo=UTC), "temperature": 7.0, "humidity": 43.0},
        ],
    )
    assert advisory["best_vent_hour"] == "14:00"
