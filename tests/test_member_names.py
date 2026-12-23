"""The name typed in Clan Radar is the one everyone sees (Steve: linked to the admin's Home Assistant person, the map
showed the server's name), and it can be changed later from Phones."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from homeassistant.helpers import device_registry as dr

from custom_components.clan_radar.const import DOMAIN

from .test_checkin import _setup

CARD = Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js"


def _view(body: str):
    src = CARD.read_text(encoding="utf-8")
    block = src[src.index("  let flOwners = {}, flOwnersKey = '';"):src.index("  const placeName = ")]
    out = subprocess.run(["node", "-e", block + "\nconsole.log(JSON.stringify((() => {" + body + "})()));"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_map_shows_the_name_typed_in_clan_radar():
    r = _view("""
      const h = { states: {
        'person.admin': { state: 'home', attributes: { friendly_name: 'Homeserver', device_trackers: [] } },
        'person.wife': { state: 'home', attributes: { friendly_name: 'Jane', device_trackers: [] } },
        'person.guest': { state: 'home', attributes: { friendly_name: 'Guest', device_trackers: [] } } } };
      const before = flView(h).states['person.admin'].attributes.friendly_name;
      setFlHeld([{ id: 'steve', name: 'Steve', person: 'person.admin' }, { id: 'jane', name: 'Jane', person: 'person.wife' },
                 { id: 'kid', name: 'Kid' }]);
      const v = flView(h);
      const out = [before, v.states['person.admin'].attributes.friendly_name, v.states['person.wife'].attributes.friendly_name,
                   v.states['person.guest'].attributes.friendly_name, h.states['person.admin'].attributes.friendly_name];
      setFlHeld([{ id: 'steve', name: 'Steven', person: 'person.admin' }]);   // renamed: not stuck on the cached view
      out.push(flView(h).states['person.admin'].attributes.friendly_name);
      return out;""")
    # Home Assistant's own state is never changed, only what the card shows.
    assert r == ["Homeserver", "Steve", "Jane", "Guest", "Homeserver", "Steven"]


async def test_renaming_someone_in_phones(hass):
    fl = await _setup(hass)
    m = await fl.async_add_member("Kid", kid=True)
    mid = m["id"]
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    reg = dr.async_get(hass)
    dev = reg.async_get_or_create(config_entry_id=entry.entry_id, identifiers={(DOMAIN, mid)}, name="Kid")
    await fl.async_update_member(mid, name="  Ryan Smith ")
    assert (fl.members[mid]["name"], fl.members[mid]["tid"]) == ("Ryan Smith", "RS")
    assert reg.async_get(dev.id).name == "Ryan Smith"
    await fl.async_update_member(mid, name="   ")          # a blank name keeps the old one
    assert fl.members[mid]["name"] == "Ryan Smith"
    reg.async_update_device(dev.id, name_by_user="Ryan's phone")
    await fl.async_update_member(mid, name="Ryan")         # a name someone gave the device in Home Assistant stays
    assert fl.members[mid]["name"] == "Ryan" and reg.async_get(dev.id).name_by_user == "Ryan's phone"
