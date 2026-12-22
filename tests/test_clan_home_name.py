"""Another home's name in clans (#167): shown when it means something, "Another home" when it's empty or just "Home"."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

CARD = Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_a_home_named_home_shows_as_another_home():
    src = CARD.read_text(encoding="utf-8")
    start = src.index("  const homeName = (n) => {")
    block = src[start:src.index("  };\n", start) + 5]
    names = ["The Springfield Crew", "Home", " home ", "HOME", "", None, "Zuhause", "Homestead", "Grandma's Home"]
    out = {}
    for lang, home in (("en", "Home"), ("de", "Zuhause")):
        js = (f"const tr = (s) => (s === 'Home' ? {json.dumps(home)} : s);\n" + block
              + f"console.log(JSON.stringify({json.dumps(names)}.map(homeName)));")
        out[lang] = json.loads(subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True).stdout)
    a = "Another home"
    assert out["en"] == ["The Springfield Crew", a, a, a, a, a, "Zuhause", "Homestead", "Grandma's Home"]
    assert out["de"] == ["The Springfield Crew", a, a, a, a, a, a, "Homestead", "Grandma's Home"]
    # Every place that shows another home's name goes through it.
    assert "return homeName(s && s.attributes.fl_home);" in src
    assert "here.map((r) => homeName(r.home))" in src
    assert "fl_home) || tr('Another home')" not in src and "r.home || tr('Another home')" not in src
