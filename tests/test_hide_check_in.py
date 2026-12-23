"""Exercise the actual button renderer in both views."""
from pathlib import Path
import subprocess


def test_hide_check_in_per_card():
    source = (Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js").read_text()
    start = source.index("    _ciButtonHtml(pid) {")
    method = source[start:source.index("\n    }", start) + 6]
    subprocess.run(["node", "-e", """
const assert = require('node:assert/strict');
const tr = s => s, esc = s => s;
const card = { _ci: { members: ['demo'] }, _membersForPid: () => ['demo'],
""" + method + """
};
for (const pid of [undefined, 'person']) {
  for (const value of [undefined, true, false]) {
    card._config = {hide_check_in: value};
    assert.equal(card._ciButtonHtml(pid).includes('ci-open'), value !== true);
  }
  card._ci.members = [];
  assert.equal(card._ciButtonHtml(pid), '');
  card._ci.members = ['demo'];
}
"""], check=True)


def test_editor_preserves_card_options():
    source = (Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js").read_text()
    editor = source[source.index("  class PeopleMapEditor"):source.index("  if (!customElements.get('people-map-card-editor'))")]
    subprocess.run(["node", "-e", """
const assert = require('node:assert/strict');
const tr = (s) => s, loadLang = () => {}, PREF = { lang: 'auto' };
class HTMLElement {
  attachShadow() { return { append() {} }; }
  dispatchEvent(event) { this.saved = event.detail.config; }
}
const document = { createElement: () => ({
  append() {}, addEventListener(type, handler) { this[type] = handler; }
}) };
""" + editor + """
const element = new PeopleMapEditor();
const config = Object.freeze({type: 'custom:people-map-card', hours: 12});
element.setConfig(config);
assert.equal(element._toggle.checked, false);
for (const checked of [true, false]) {
  element._toggle.checked = checked;
  element._toggle.change();
  assert.deepEqual(element.saved, {...config, hide_check_in: checked});
  element.setConfig(element.saved);
  assert.equal(element._toggle.checked, checked);
}
"""], check=True)


def test_new_texts_are_in_every_language():
    """The editor and the Phones notice go through the translation files, in all 13 languages."""
    import json
    root = Path(__file__).parents[1] / "custom_components/clan_radar/frontend"
    source = (root / "clan-radar.js").read_text()
    keys = ["Hide Check in button", "Other settings are in the code editor.", "person deleted in Home Assistant",
            "Their Home Assistant person was deleted, but they stay in Clan Radar until you tap Remove here. "
            "If they have a second entry, remove the one that isn\u2019t used."]
    for k in keys:
        assert "tr('" + k.replace("\u2019", "\\u2019") + "')" in source, k
    for f in (root / "i18n").glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        for k in keys:
            assert d.get(k) and d[k] != k, (f.stem, k)


def test_tag_texts_are_in_every_language():
    """The tag form says to add the tracker's integration in Home Assistant first, in every language (0.9.8.12)."""
    import json

    root = Path(__file__).parents[1] / "custom_components/clan_radar/frontend"
    src = (root / "clan-radar.js").read_text(encoding="utf-8")
    keys = ["First add the tracker to Home Assistant with its own integration: Settings \u2192 Devices & services \u2192 Add "
            "integration, for example Tile or your car\u2019s brand. Once Home Assistant shows it, pick it here to put it on the family map.",
            "No trackers to add yet. First add the tracker\u2019s own integration in Home Assistant: Settings \u2192 Devices & services "
            "\u2192 Add integration (for example Tile, or your car\u2019s brand). Then come back here."]
    for k in keys:
        js = k.replace("\u2192", "\\u2192").replace("\u2019", "\\u2019")
        assert f"tr('{js}')" in src, k[:40]
    assert "AirTag or SmartTag shared into Home Assistant" not in src
    for f in (root / "i18n").glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        for k in keys:
            assert d.get(k) and d[k] != k and "Tile" in d[k], (f.stem, k[:30])
