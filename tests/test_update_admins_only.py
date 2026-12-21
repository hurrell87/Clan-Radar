"""Only admins are told a new version is out; What's new itself stays for everyone (0.9.9b11)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CARD = Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs node")

STATES = {
    "update.clan_radar_update": {"entity_id": "update.clan_radar_update", "state": "on", "attributes": {
        "friendly_name": "Clan Radar update", "installed_version": "0.9.6", "latest_version": "0.9.8.8"}},
}


def _method(src: str, name: str) -> str:
    m = re.search(r"\n    " + re.escape(name) + r"\((.*?)\) \{\n(.*?)\n    \}\n", src, re.S)
    return f"{name}({m.group(1)}) {{\n{m.group(2)}\n}}"


def _info(admin: bool, config: dict | None = None):
    src = CARD.read_text(encoding="utf-8")
    obj = "({ _hass: { states: %s }, _config: %s, _isAdmin() { return %s; }, %s })" % (
        json.dumps(STATES), json.dumps(config or {}), json.dumps(admin), _method(src, "_update_info"))
    out = subprocess.run(["node", "-e", f"console.log(JSON.stringify({obj}._update_info()))"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_admin_is_told_about_the_update():
    u = _info(True)
    assert u["update"] is True and u["installed"] == "0.9.6" and u["latest"] == "0.9.8.8"


def test_anyone_else_is_not():
    assert _info(False) == {}


def test_whats_new_stays_for_everyone():
    # {"hidden": true} would take What's new out of the menu; a non-admin only loses the version line.
    assert "hidden" not in _info(False)


def test_hide_update_notification_still_hides_for_admins():
    assert _info(True, {"hide_update_notification": True}) == {"hidden": True}
