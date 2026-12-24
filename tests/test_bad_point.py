"""#190: a report with an infinite or out-of-range position is refused, and one already saved doesn't stop Clan Radar."""

from __future__ import annotations

import time

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.clan_radar.const import DOMAIN


@pytest.fixture
async def setup(hass):
    for c in ("http", "zone"):
        assert await async_setup_component(hass, c, {})
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    fl = hass.data[DOMAIN]
    mid = (await fl.async_add_member("Ina Finity"))["id"]
    await hass.async_add_executor_job(fl.db.delete_member, mid)
    assert await fl._add_point(mid, {"lat": 41.0, "lon": -81.0, "acc": 10, "tst": int(time.time()) - 60})
    return entry, fl, mid


@pytest.mark.parametrize("where", [
    {"lat": "Infinity", "lon": -81.0},
    {"lat": 41.0, "lon": float("-inf")},
    {"lat": float("nan"), "lon": -81.0},
    {"lat": 91.0, "lon": -81.0},
    {"lat": 41.0, "lon": 181.0},
    {"lat": 10 ** 400, "lon": -81.0},
])
async def test_a_position_that_isnt_on_earth_is_refused(hass, setup, where):
    _, fl, mid = setup
    assert await fl._add_point(mid, {**where, "acc": 10, "tst": int(time.time())}) is False
    rows = await hass.async_add_executor_job(fl.db.track, mid, 0, int(time.time()) + 60)
    assert len(rows) == 1


async def test_an_infinite_time_is_refused(hass, setup):
    _, fl, mid = setup
    assert await fl._add_point(mid, {"lat": 41.0, "lon": -81.0, "tst": float("inf")}) is False


async def test_infinite_extras_are_left_out(hass, setup):
    _, fl, mid = setup
    assert await fl._add_point(mid, {"lat": 41.0, "lon": -81.0, "acc": "Infinity", "vel": float("inf"),
                                     "alt": float("nan"), "cog": 10 ** 400, "tst": int(time.time())})
    p = fl.last[mid]
    assert p["acc"] is None and p["vel"] is None and p["alt"] is None and p["cog"] is None


async def test_one_already_saved_doesnt_stop_a_restart(hass, setup):
    entry, fl, mid = setup
    bad = {"tst": int(time.time()), "lat": float("inf"), "lon": -81.0, "received": int(time.time()), "backfilled": 0}
    assert await hass.async_add_executor_job(fl.db.add, mid, bad)
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert entry.state is ConfigEntryState.LOADED
    fl = hass.data[DOMAIN]
    rows = await hass.async_add_executor_job(fl.db.track, mid, 0, int(time.time()) + 60)
    assert len(rows) == 1 and rows[0][1] == 41.0
