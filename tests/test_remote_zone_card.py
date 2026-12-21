"""People from another home: their Home and place names are their home's, never this home's (0.9.9b10)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CARD = Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs node")


def _method(src: str, name: str) -> str:
    m = re.search(r"\n    " + re.escape(name) + r"\((.*?)\) \{\n(.*?)\n    \}\n", src, re.S)
    return f"{name}({m.group(1)}) {{\n{m.group(2)}\n}}"


def _zone_of(states: dict, pid: str, at_zone: str | None = None):
    src = CARD.read_text(encoding="utf-8")
    obj = "({ _hass: { states: %s }, _zoneIdAt() { return %s; }, %s, %s })" % (
        json.dumps(states), json.dumps(at_zone), _method(src, "_zoneOf"), src[src.index("_isRemote(pid) {"):].split("\n")[0])
    out = subprocess.run(["node", "-e", f"console.log(JSON.stringify({obj}._zoneOf({json.dumps(pid)})))"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


STATES = {
    "zone.home": {"state": "0", "attributes": {"friendly_name": "Carter Home"}},
    "zone.school": {"state": "0", "attributes": {"friendly_name": "Lincoln High"}},
    "device_tracker.clan_radar_r_elena": {"state": "home", "attributes": {"latitude": 1, "longitude": 2, "fl_remote": True}},
    "device_tracker.clan_radar_r_sofia": {"state": "Lincoln High", "attributes": {"latitude": 1, "longitude": 2, "fl_remote": True}},
    "device_tracker.clan_radar_leo": {"state": "home", "attributes": {"latitude": 1, "longitude": 2}},
}


def test_someone_from_another_home_at_their_home_is_not_at_this_home():
    assert _zone_of(STATES, "device_tracker.clan_radar_r_elena") is None


def test_their_place_with_the_same_name_as_ours_is_not_ours():
    assert _zone_of(STATES, "device_tracker.clan_radar_r_sofia") is None


def test_someone_from_another_home_standing_in_one_of_our_places_still_counts():
    assert _zone_of(STATES, "device_tracker.clan_radar_r_elena", "zone.school") == "zone.school"


def test_our_own_people_are_unchanged():
    assert _zone_of(STATES, "device_tracker.clan_radar_leo") == "zone.home"
