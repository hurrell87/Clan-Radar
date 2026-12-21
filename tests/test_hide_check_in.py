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
