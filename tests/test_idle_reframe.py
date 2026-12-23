"""Moving the map by hand pauses the automatic framing; left alone for a minute it centers everyone again (Steve)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

CARD = Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js"


def _method(src: str, head: str) -> str:
    i = src.index("    " + head)
    return src[i:src.index("\n    }\n", i) + 7]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_map_centers_again_after_a_minute_alone():
    src = CARD.read_text(encoding="utf-8")
    assert "const IDLE_REFRAME_MS = 60000;" in src
    js = "const IDLE_REFRAME_MS = 60000;\nlet now = 0; const timers = [];\n" \
         "globalThis.setTimeout = (f, ms) => { const t = { f, at: now + ms }; timers.push(t); return t; };\n" \
         "globalThis.clearTimeout = (t) => { const i = timers.indexOf(t); if (i >= 0) timers.splice(i, 1); };\n" \
         "const run = (to) => { now = to; for (const t of timers.filter((x) => x.at <= now)) { timers.splice(timers.indexOf(t), 1); t.f(); } };\n" \
         "class Card { constructor() { this.isConnected = true; this._config = {}; this.framed = 0; moving = false;\n" \
         "  this._mapObj = { isMoving: () => moving }; }\n" \
         "_frameOverview() { if (this._autoFrame) this.framed++; }\n" \
         + _method(src, "_idleFrame() {") + _method(src, "_resetFrame() {") + "}\nlet moving;\n" + """
const c = new Card(); c._autoFrame = true;
const hand = () => { c._autoFrame = false; c._idleFrame(); };   // what movestart does for a hand move
const out = [];
hand(); run(30000); out.push([c._autoFrame, c.framed]);       // 30 s: still where they put it
hand(); run(80000); out.push([c._autoFrame, c.framed]);       // moved again at 30 s: 80 s is only 50 s later
moving = true; run(95000); out.push([c._autoFrame, c.framed]); // a minute after, but still dragging: wait
moving = false; run(160000); out.push([c._autoFrame, c.framed]);
const d = new Card(); d._config = { auto_zoom: false }; d._autoFrame = false; d._idleFrame(); run(400000);
out.push([d._autoFrame, d.framed]);                           // auto_zoom: false stays manual
console.log(JSON.stringify(out));
"""
    out = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    assert out == [[False, 0], [False, 0], [False, 0], [True, 1], [False, 0]]
    # The map's own hand moves start the timer, and coming back to the page re-arms it.
    assert "this._autoFrame = false;\n            this._idleFrame();" in src
    assert "if (!this._autoFrame) this._idleFrame();" in src
