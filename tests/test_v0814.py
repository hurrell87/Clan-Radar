"""0.8.14: Clan Radar's own page in the sidebar."""
from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.components.frontend import DATA_PANELS
from homeassistant.setup import async_setup_component

from custom_components.family_locator.const import DOMAIN


async def _setup(hass, **options):
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, data={"public_url": "https://example.com"}, options=options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_page_is_added_and_goes_away_with_the_integration(hass, hass_client):
    entry = await _setup(hass)
    panel = hass.data[DATA_PANELS]["clanradar"]
    assert (panel.sidebar_title, panel.sidebar_icon, panel.require_admin) == ("Clan Radar", "mdi:radar", False)
    js = panel.config["_panel_custom"]["module_url"]
    r = await (await hass_client()).get(js)
    assert r.status == 200 and "customElements.define('clan-radar-panel'" in await r.text()
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert "clanradar" in hass.data[DATA_PANELS]
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert "clanradar" not in hass.data[DATA_PANELS]


async def test_page_can_be_turned_off(hass):
    entry = await _setup(hass)
    form = await hass.config_entries.options.async_init(entry.entry_id)
    form = await hass.config_entries.options.async_configure(form["flow_id"], {"next_step_id": "settings"})
    defaults = {str(k): k.default() for k in form["data_schema"].schema if callable(getattr(k, "default", None))}
    assert defaults["sidebar"] is True
    await hass.config_entries.options.async_configure(form["flow_id"], {**defaults, "sidebar": False})
    await hass.async_block_till_done()
    assert "clanradar" not in hass.data[DATA_PANELS]


@pytest.mark.parametrize(("sidebar", "saved", "opens"), [
    (True, None, "/clanradar"), (True, "/home/map", "/home/map"),
    (False, "/home/map", "/home/map"), (False, "/clanradar", None), (False, None, None),
])
async def test_notifications_open_the_page_unless_a_dashboard_has_the_map(hass, sidebar, saved, opens):
    await _setup(hass, sidebar=sidebar)
    fl = hass.data[DOMAIN]
    fl.data["card_page"] = saved
    assert fl.open_card().get("url") == opens
