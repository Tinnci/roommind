"""Tests for PriceManager coordinator helper."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.roommind.managers.price_manager import PriceManager
from custom_components.roommind.utils.price_utils import LEVEL_CHEAP


@pytest.mark.asyncio
async def test_price_manager_switch_holds_level_and_reports_status(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("custom_components.roommind.managers.price_manager.time.time", lambda: now[0])
    hass = MagicMock()
    hass.states.get.return_value = SimpleNamespace(state="on", attributes={})

    mgr = PriceManager(hass)
    sig = await mgr.async_update({"price_entity": "input_boolean.cheap_power"})
    assert sig is not None
    assert sig.current_level == LEVEL_CHEAP

    st = mgr.status()
    assert st is not None
    assert st["readable"] is True
    assert st["kind"] == "switch"
    assert st["level"] == LEVEL_CHEAP

    # Switch turns off: holds previous level until LEVEL_HOLD_S (900s) elapses
    hass.states.get.return_value = SimpleNamespace(state="off", attributes={})
    now[0] += 300
    sig2 = await mgr.async_update({"price_entity": "input_boolean.cheap_power"})
    assert sig2 is not None and sig2.current_level == LEVEL_CHEAP

    now[0] += 901
    sig3 = await mgr.async_update({"price_entity": "input_boolean.cheap_power"})
    assert sig3 is not None and sig3.current_level == "normal"


@pytest.mark.asyncio
async def test_price_manager_empty_entity_and_unreadable_state(monkeypatch):
    monkeypatch.setattr("custom_components.roommind.managers.price_manager.time.time", lambda: 1000.0)
    hass = MagicMock()
    hass.states.get.return_value = None
    mgr = PriceManager(hass)

    assert mgr.status() is None
    assert await mgr.async_update({"price_entity": ""}) is None
    assert await mgr.async_update({"price_entity": "sensor.price"}) is None
    st = mgr.status()
    assert st is not None and st["readable"] is False and st["kind"] is None

    # Invalid numeric payload is ignored without crashing
    hass.states.get.return_value = SimpleNamespace(state="unavailable", attributes={})
    assert await mgr.async_update({"price_entity": "sensor.price"}) is None
    assert mgr._observed == []


@pytest.mark.asyncio
async def test_price_manager_seeds_history_prunes_and_reports_forecast(monkeypatch):
    base = 100_000.0
    now = [base]
    monkeypatch.setattr("custom_components.roommind.managers.price_manager.time.time", lambda: now[0])
    hass = MagicMock()
    hass.states.get.return_value = SimpleNamespace(state="0.25", attributes={})

    async def load_history():
        return [(base - 3600 * h, 0.15 + 0.01 * (h % 5)) for h in range(1, 30)]

    mgr = PriceManager(hass)
    sig = await mgr.async_update({"price_entity": "sensor.spot_price"}, load_history=load_history)
    assert sig is not None
    st = mgr.status()
    assert st is not None and st["kind"] == "history" and st["history_hours"] >= 24

    # Advance past sampling interval and history window to trigger pruning
    now[0] += 3600 * 10
    await mgr.async_update({"price_entity": "sensor.spot_price"})
    assert mgr._observed[-1][1] == pytest.approx(0.25)

    # Switch to a forecast entity resets observed state
    hass.states.get.return_value = SimpleNamespace(
        state="0.30",
        attributes={
            "raw_today": [
                {"start": "1970-01-02T10:00:00+00:00", "value": 0.30},
                {"start": "1970-01-02T11:00:00+00:00", "value": 0.10},
            ]
        },
    )
    sig_fc = await mgr.async_update({"price_entity": "sensor.tibber_price"})
    assert sig_fc is not None
    assert mgr._seeded is False
    st_fc = mgr.status()
    assert st_fc is not None and st_fc["entity_id"] == "sensor.tibber_price"
