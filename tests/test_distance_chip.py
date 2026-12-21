"""How far someone is: "from you" takes the place of "from home" for everyone else (Jonathan, Dec 21, 2026).

Your own entry, and a login with no position of its own (a wall display), still show "from home".
"""

from pathlib import Path

CARD = (Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js").read_text(encoding="utf-8")


def test_from_home_only_where_there_is_no_from_you():
    i = CARD.index("tr('{dist} · {time} from home'")
    block = CARD[CARD.rindex("const viewer = this._mePos();", 0, i):i]
    assert "if (!(viewer && viewer.id !== id)" in block   # a viewer with a position, looking at someone else: no "from home"
    assert "tr('{dist} · {time} from you'" in CARD
    assert "if (!me || me.id === pid" in CARD               # and never "from you" for yourself or without a position
