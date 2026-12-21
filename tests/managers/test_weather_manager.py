"""Tests for WeatherManager."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import UnitOfTemperature

from custom_components.roommind.managers.weather_manager import WeatherManager


def _make_hass(fahrenheit: bool = False) -> MagicMock:
    hass = MagicMock()
    hass.config.units.temperature_unit = UnitOfTemperature.FAHRENHEIT if fahrenheit else UnitOfTemperature.CELSIUS
    hass.states.get = MagicMock(return_value=None)
    return hass


def _make_available_state(attributes: dict | None = None) -> MagicMock:
    state = MagicMock()
    state.state = "cloudy"
    state.attributes = attributes or {}
    return state


@pytest.mark.asyncio
async def test_no_weather_entity_returns_empty():
    """When no weather_entity is configured, forecast is empty."""
    mgr = WeatherManager(_make_hass())
    result = await mgr.async_read_forecast({})
    assert result == []
    assert mgr.forecast == []


@pytest.mark.asyncio
async def test_forecast_entry_without_temperature():
    """Forecast entry without 'temperature' key is passed through unchanged."""
    hass = _make_hass()
    hass.states.get = MagicMock(return_value=_make_available_state())
    hass.services.async_call = AsyncMock(
        return_value={
            "weather.home": {
                "forecast": [
                    {"temperature": 10.0, "cloud_coverage": 50},
                    {"cloud_coverage": 80},  # no temperature key
                ]
            }
        }
    )

    mgr = WeatherManager(hass)
    result = await mgr.async_read_forecast({"weather_entity": "weather.home"})

    assert len(result) == 2
    assert result[0]["temperature"] == 10.0
    # Second entry has no temperature, should be passed through as-is
    assert "temperature" not in result[1]
    assert result[1]["cloud_coverage"] == 80


@pytest.mark.asyncio
async def test_forecast_ttl_caches_and_fetches_daily_once():
    """With min_interval_seconds>0, repeated calls reuse cached hourly + daily forecasts."""
    hass = _make_hass()
    hass.states.get = MagicMock(return_value=_make_available_state())
    hass.services.async_call = AsyncMock(
        side_effect=[
            {"weather.home": {"forecast": [{"temperature": 7.0, "humidity": 43}]}},
            {"weather.home": {"forecast": [{"temperature": 12.0, "templow": 6.0, "humidity": 53}]}},
        ]
    )

    mgr = WeatherManager(hass)
    settings = {"weather_entity": "weather.home"}
    first = await mgr.async_read_forecast(settings, min_interval_seconds=1800.0)
    second = await mgr.async_read_forecast(settings, min_interval_seconds=1800.0)

    assert first == second
    assert len(mgr.daily_forecast) == 1
    assert mgr.daily_forecast[0]["templow"] == 6.0
    assert hass.services.async_call.call_count == 2


# --- extract_cloud_series ---


def test_extract_cloud_series_with_valid_data():
    """Forecast entries with cloud_coverage return list of floats."""
    forecast = [
        {"cloud_coverage": 20},
        {"cloud_coverage": 80},
        {"cloud_coverage": 50},
    ]
    result = WeatherManager.extract_cloud_series(forecast)
    assert result == [20.0, 80.0, 50.0]


def test_extract_cloud_series_empty_forecast():
    """Empty forecast list returns None."""
    result = WeatherManager.extract_cloud_series([])
    assert result is None


def test_extract_cloud_series_missing_key():
    """Entries without cloud_coverage key produce None in the series."""
    forecast = [
        {"cloud_coverage": 30},
        {"temperature": 10},  # no cloud_coverage
        {"cloud_coverage": 70},
    ]
    result = WeatherManager.extract_cloud_series(forecast)
    assert result == [30.0, None, 70.0]


def test_extract_cloud_series_invalid_values_are_missing():
    """Invalid cloud_coverage values should not enter solar math."""
    forecast = [
        {"cloud_coverage": 30},
        {"cloud_coverage": "bad"},
        {"cloud_coverage": float("nan")},
        {"cloud_coverage": 70},
    ]
    result = WeatherManager.extract_cloud_series(forecast)
    assert result == [30.0, None, None, 70.0]


def test_extract_cloud_series_all_missing_returns_none():
    """If no entry has cloud_coverage, returns None (clear-sky fallback)."""
    forecast = [
        {"temperature": 10},
        {"temperature": 12},
    ]
    result = WeatherManager.extract_cloud_series(forecast)
    assert result is None


@pytest.mark.asyncio
async def test_service_response_parsed_and_stored():
    """Successful get_forecasts service call returns converted forecast."""
    hass = _make_hass()
    hass.states.get = MagicMock(return_value=_make_available_state())
    hass.services.async_call = AsyncMock(
        return_value={"weather.home": {"forecast": [{"temperature": 10.0}, {"temperature": 12.0}]}}
    )

    mgr = WeatherManager(hass)
    result = await mgr.async_read_forecast({"weather_entity": "weather.home"})

    assert len(result) == 2
    assert result[0]["temperature"] == 10.0
    assert mgr.forecast == result


@pytest.mark.asyncio
async def test_service_response_filters_malformed_forecast_entries():
    """One malformed service entry must not discard the remaining forecast."""
    hass = _make_hass()
    hass.states.get = MagicMock(return_value=_make_available_state())
    hass.services.async_call = AsyncMock(
        return_value={
            "weather.home": {
                "forecast": [
                    {"temperature": 10.0},
                    None,
                    "invalid",
                    {"temperature": 12.0},
                ]
            }
        }
    )

    mgr = WeatherManager(hass)
    result = await mgr.async_read_forecast({"weather_entity": "weather.home"})

    assert result == [{"temperature": 10.0}, {"temperature": 12.0}]


@pytest.mark.asyncio
async def test_service_response_converts_fahrenheit():
    """Forecast temperatures are converted from °F to °C when HA uses Fahrenheit."""
    hass = _make_hass(fahrenheit=True)
    hass.states.get = MagicMock(return_value=_make_available_state())
    hass.services.async_call = AsyncMock(
        return_value={
            "weather.home": {"forecast": [{"temperature": 50.0}]}  # 50°F = 10°C
        }
    )

    mgr = WeatherManager(hass)
    result = await mgr.async_read_forecast({"weather_entity": "weather.home"})

    assert abs(result[0]["temperature"] - 10.0) < 0.01


def test_convert_forecast_temps_omits_invalid_temperature():
    """Bad forecast temperature values should not abort weather ingestion."""
    hass = _make_hass(fahrenheit=True)
    mgr = WeatherManager(hass)

    result = mgr._convert_forecast_temps(
        [
            {"temperature": 50.0, "cloud_coverage": 10},
            {"temperature": None, "cloud_coverage": 20},
            {"temperature": "bad", "cloud_coverage": 30},
        ]
    )

    assert abs(result[0]["temperature"] - 10.0) < 0.01
    assert "temperature" not in result[1]
    assert "temperature" not in result[2]
    assert result[1]["cloud_coverage"] == 20
    assert result[2]["cloud_coverage"] == 30


@pytest.mark.asyncio
async def test_service_failure_falls_back_to_state_attributes():
    """If get_forecasts service fails, falls back to state attributes."""
    hass = _make_hass()
    hass.services.async_call = AsyncMock(side_effect=Exception("service unavailable"))

    hass.states.get = MagicMock(return_value=_make_available_state({"forecast": [{"temperature": 8.0}]}))

    mgr = WeatherManager(hass)
    result = await mgr.async_read_forecast({"weather_entity": "weather.home"})

    assert len(result) == 1
    assert result[0]["temperature"] == 8.0


@pytest.mark.asyncio
async def test_service_failure_no_state_returns_empty():
    """If service fails and state is unavailable, returns empty list."""
    hass = _make_hass()
    hass.services.async_call = AsyncMock(side_effect=Exception("unavailable"))
    hass.states.get = MagicMock(return_value=None)

    mgr = WeatherManager(hass)
    result = await mgr.async_read_forecast({"weather_entity": "weather.home"})

    assert result == []


@pytest.mark.asyncio
async def test_unavailable_weather_entity_skips_service_call():
    """Unavailable weather entities are skipped until HA has loaded them."""
    hass = _make_hass()
    state = _make_available_state()
    state.state = "unavailable"
    hass.states.get = MagicMock(return_value=state)
    hass.services.async_call = AsyncMock()

    mgr = WeatherManager(hass)
    result = await mgr.async_read_forecast({"weather_entity": "weather.home"})

    assert result == []
    assert mgr.forecast == []
    hass.services.async_call.assert_not_called()


def test_resolve_weather_entity_single_fallback_and_ambiguity():
    """Auto-selects single valid weather.* entity; skips when zero or multiple."""
    from types import SimpleNamespace

    from custom_components.roommind.managers.weather_manager import resolve_weather_entity

    hass = _make_hass()
    hass.states.async_all = MagicMock(return_value=[SimpleNamespace(entity_id="weather.home", state="cloudy")])
    assert resolve_weather_entity(hass, {}) == "weather.home"
    assert resolve_weather_entity(hass, {"weather_entity": "weather.explicit"}) == "weather.explicit"

    hass.states.async_all = MagicMock(
        return_value=[
            SimpleNamespace(entity_id="weather.a", state="cloudy"),
            SimpleNamespace(entity_id="weather.b", state="sunny"),
        ]
    )
    assert resolve_weather_entity(hass, {}) == ""
