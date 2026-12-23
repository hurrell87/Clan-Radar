"""All movement's From and To: the dates someone picks stay until Show this time.

Found by a tester on 0.9.8.6: the side panel redraws when a box is left and on every location update, and each redraw
put the default last 3 hours back, so Show this time showed that instead of the dates picked.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

CARD = (Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js").read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_picked_dates_are_kept_for_the_person_they_were_picked_for():
    # The start of _formInput, up to the first other kind of box: the part that keeps the dates.
    part = re.search(r"    _formInput\(e\) \{\n(.*?)\n      if \(t\.dataset", CARD, re.S)
    assert part, "_formInput should start by keeping the All movement dates"
    fn = "function formInput(e) {\n" + part.group(1) + "\n  return 'not kept';\n}"
    body = """
      const card = { _person: 'person.ben' }, f = formInput.bind(card);
      const box = (name, value) => ({ target: { name, value, dataset: {} }, type: 'change' });
      f(box('rgfrom', '2026-12-20T09:00')); f(box('rgto', '2026-12-20T11:30'));
      const ben = { ...card._rgDraft };
      card._person = 'person.ann'; f(box('rgfrom', '2026-12-19T08:00'));
      return [ben, card._rgDraft];
    """
    out = subprocess.run(["node", "-e", fn + "\nconsole.log(JSON.stringify((() => {" + body + "})()));"],
                         capture_output=True, text=True, check=True).stdout
    ben, ann = json.loads(out)
    assert ben == {"pid": "person.ben", "rgfrom": "2026-12-20T09:00", "rgto": "2026-12-20T11:30"}
    assert ann == {"pid": "person.ann", "rgfrom": "2026-12-19T08:00"}   # someone else starts again


def test_the_boxes_and_show_this_time_use_the_picked_dates():
    # A redraw fills the boxes from what was picked, and Show this time reads it, not whatever a redraw put back.
    assert 'name="rgfrom" value="${esc(dr.rgfrom || loc(f))}"' in CARD
    assert 'name="rgto" value="${esc(dr.rgto || loc(t))}"' in CARD
    show = CARD[CARD.index("if (act === 'range-show' || act === 'range-clear')"):][:900]
    assert "dr.rgfrom ||" in show and "dr.rgto ||" in show and "this._rgDraft = null" in show
