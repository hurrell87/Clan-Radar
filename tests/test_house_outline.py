"""Which house, by its building outline (addresses.py, 0.9.8.11).

The shapes below come from a real street in Overture Maps (release 2026-12-16), about 130 m around where two phones sat
inside one house, moved to a made-up place with made-up names and numbers. Coordinates are millionths of a degree from
that spot. The county's address points sit at the curb, and the point for the house next door (159) was closer to the
phones than their own (151), so Clan Radar said 159.
"""

from __future__ import annotations

import gzip
import json

from custom_components.clan_radar import addresses as ad

from .test_addresses import XY, Web, at, book, house, pmtiles, tile

P = (41.500000, -81.000000)
STREETS = {"T": "MAPLE Lane", "W": "North BIRCH Drive", "G": "CEDAR Drive"}
POINTS = [
    [-163, 781, "654", "W"], [-456, 1001, "651", "W"], [-14, 1028, "655", "W"], [533, 818, "698", "W"], [-537, -147, "145", "T"],
    [175, 1033, "657", "W"], [-569, 754, "650", "W"], [14, 786, "656", "W"], [-348, 770, "652", "W"], [320, -99, "165", "T"],
    [-307, -137, "147", "T"], [779, 834, "706", "W"], [988, -416, "184", "T"], [682, -437, "180", "T"], [698, -72, "181", "T"],
    [-360, -1059, "770", "G"], [75, -99, "159", "T"], [461, -448, "172", "T"], [401, 1049, "659", "W"], [300, 802, "658", "W"],
    [-86, -126, "151", "T"], [-356, -743, "800", "G"], [-135, 1017, "653", "W"], [-617, -512, "132", "T"], [-167, -748, "801", "G"],
    [650, 1065, "701", "W"], [1008, -83, "183", "T"], [-167, -1360, "739", "G"], [304, -458, "164", "T"], [-179, -1092, "771", "G"],
    [489, -88, "173", "T"], [163, -453, "158", "T"],
]
OUTLINES = [
    [-476, 550, -299, 555, -303, 679, -481, 673], [103, -1258, 107, -1177, 55, -1177, 55, -1027, -46, -1027, -46, -1258],
    [433, -13, 429, 89, 264, 89, 264, -19], [831, 105, 662, 100, 662, 3, 831, 8], [461, -8, 638, -2, 638, 132, 461, 132],
    [340, 716, 244, 716, 244, 695, 191, 690, 191, 566, 340, 572], [425, -646, 421, -518, 236, -523, 236, -646],
    [517, 572, 473, 572, 473, 539, 517, 545],
    [115, -673, 119, -716, 151, -716, 151, -673, 211, -673, 211, -523, 115, -528, 119, -555, 34, -555, 34, -678],
    [10, -40, 6, 67, -146, 62, -143, -45], [344, 1172, 344, 1296, 284, 1296, 284, 1344, 163, 1339, 167, 1167],
    [-416, -576, -509, -582, -505, -727, -537, -727, -537, -802, -412, -796],
    [-299, -40, -299, -56, -175, -56, -179, 73, -211, 73, -211, 116, -312, 116, -312, 67, -360, 67, -356, -40],
    [22, 491, 22, 443, 95, 443, 95, 496, 127, 502, 127, 636, 43, 636, 39, 700, -26, 700, -22, 491],
    [39, 1178, 103, 1183, 99, 1306, 39, 1301, 39, 1344, -42, 1339, -34, 1151, 39, 1156],
    [-513, 566, -517, 673, -686, 668, -686, 561],
    [-424, -104, -380, -104, -384, 78, -424, 78, -424, 51, -557, 51, -553, -67, -424, -67],
    [706, 512, 775, 512, 771, 657, 710, 657, 710, 738, 630, 732, 634, 545, 702, 545],
    [570, -641, 574, -673, 634, -673, 630, -512, 441, -523, 441, -646], [232, 94, 47, 89, 51, -40, 236, -29],
    [843, -507, 662, -512, 666, -641, 847, -636], [409, 609, 469, 609, 469, 572, 574, 577, 570, 727, 405, 722],
    [-686, -721, -585, -716, -585, -593, -686, -598], [-86, 1290, -287, 1280, -283, 1135, -82, 1146],
    [-537, -1000, -597, -1000, -597, -1038, -641, -1038, -641, -1124, -613, -1124, -609, -1274, -533, -1274],
    [-243, 684, -239, 518, -102, 523, -106, 716, -175, 711, -175, 690],
    [-589, 19, -633, 19, -637, 78, -686, 73, -686, -88, -589, -83], [-18, -780, -26, -550, -114, -555, -106, -786],
]
HOUSE_151 = OUTLINES.index([10, -40, 6, 67, -146, 62, -143, -45])


def spot(n: float, e: float) -> tuple[float, float]:
    return round(P[0] + n * 1e-6, 7), round(P[1] + e * 1e-6, 7)


AREA = {
    "v": ad.AREA_VER,
    "a": [[*spot(n, e), num, STREETS[s], "Demo Town", "US"] for n, e, num, s in POINTS],
    "h": [[list(spot(r[i], r[i + 1])) for i in range(0, len(r), 2)] for r in OUTLINES],
    "n": [], "s": [], "b": [], "t": [],
}


def where(lat: float, lon: float) -> str:
    return ad.look([AREA], lat, lon)["short"]


def centre(ring: list[list[float]]) -> tuple[float, float]:
    return sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)


def test_people_in_151_show_151_not_159():
    assert where(*P) == "151 Maple Lane"                          # one phone's steady spot
    assert where(*spot(-19, -19)) == "151 Maple Lane"            # the other phone's, 3 m away
    assert ad.look([{**AREA, "h": []}], *P)["short"] == "159 Maple Lane"   # without outlines: what it said


def test_anywhere_in_151_or_just_outside_it():
    ring = AREA["h"][HOUSE_151]
    lats, lons = [p[0] for p in ring], [p[1] for p in ring]
    for la in (min(lats) + 0.000008, (min(lats) + max(lats)) / 2, max(lats) - 0.000008):
        for lo in (min(lons) + 0.000008, (min(lons) + max(lons)) / 2, max(lons) - 0.000008):
            assert where(la, lo) == "151 Maple Lane", (la, lo)
    assert where(*spot(-60, -75)) == "151 Maple Lane"              # 3 m out the front toward the street
    assert where(*spot(18, 0)) == "151 Maple Lane"                 # 1 m past the north wall, in the gap


def test_every_house_keeps_its_own_number():
    """Standing in the middle of each house on Maple Lane gives the number in front of it."""
    want = {"151": spot(-68, 11), "159": spot(141, 28), "147": spot(-271, 32), "165": spot(347, 35), "173": spot(550, 64),
            "181": spot(746, 54), "158": spot(120, -600), "164": spot(330, -585), "172": spot(536, -590),
            "180": spot(755, -574), "145": spot(-470, -10)}
    for num, s in want.items():
        assert where(*s) == f"{num} Maple Lane", num


def test_out_in_the_yard_goes_by_the_closest_address_as_before():
    assert ad._building_house(AREA["h"], AREA["a"], *spot(-60, 300)) is None   # back yard, far from any outline


def test_a_shed_is_not_a_house():
    shed = [list(at(0, 0)), list(at(0, 4)), list(at(4, 4)), list(at(4, 0))]
    assert ad._ring_m2(shed) < ad.HOUSE_M2
    assert ad.condense(None, None, *XY, tile(*XY, {"building": [({"id": "s"}, [*map(tuple, shed), tuple(shed[0])])]}))["h"] == []


def test_a_garage_by_the_street_doesnt_take_the_house_number():
    # One address at the curb; a garage stands between it and the house, so the point is nearest the garage.
    pts = [[*at(0, 0), "12", "Oak Street", "Demo Town", "US"], [*at(40, 0), "16", "Oak Street", "Demo Town", "US"]]
    garage = [list(at(-4, 3)), list(at(-4, 10)), list(at(4, 10)), list(at(4, 3))]
    home = [list(at(-6, 14)), list(at(-6, 26)), list(at(6, 26)), list(at(6, 14))]
    assert ad._building_house([garage, home], pts, *at(0, 20))[1][2] == "12"


def test_flats_in_one_building_get_the_nearest_flat():
    pts = [[*at(-5, 10), "1A", "Oak Street", "", "US"], [*at(5, 10), "1B", "Oak Street", "", "US"]]
    block = [list(at(-10, 5)), list(at(-10, 20)), list(at(10, 20)), list(at(10, 5))]
    assert ad._building_house([block], pts, *at(4, 12))[1][2] == "1B"


def _outlines_tile(rings):
    """A buildings tile. The test tile writer draws closed lines, which read the same as outlines."""
    return tile(*XY, {"building": [({"id": f"b{i}"}, [*r, r[0]]) for i, r in enumerate(rings)]})


class BuildingWeb(Web):
    def __init__(self, houses, outlines):
        super().__init__(houses)
        self.bfile = pmtiles({XY: _outlines_tile(outlines)})

    async def __call__(self, url, start, length):
        if url.endswith("/buildings.pmtiles"):
            self.asked.append((url, start, length))
            if self.down:
                raise OSError("no internet")
            return self.bfile[start:start + length]
        return await super().__call__(url, start, length)


# 16's address point is at the curb beside 12's house; both houses are set back from the street.
HOMES = [house("12", "OAK Street", at(-12, 0), postal_city="DEMO TOWN"), house("16", "OAK Street", at(8, 0), postal_city="DEMO TOWN")]
OUT = [[at(-8, 8), at(-8, 22), at(4, 22), at(4, 8)], [at(10, 8), at(10, 22), at(22, 22), at(22, 8)]]
IN_12 = at(3, 10)   # inside 12, but 11 m from 16's point and 18 m from its own


async def test_downloads_outlines_and_keeps_them(tmp_path):
    web = BuildingWeb(HOMES, OUT)
    b = book(tmp_path, web)
    assert (await b.find(*IN_12))["short"] == "12 Oak Street"
    assert any(u.endswith("/buildings.pmtiles") for u, *_ in web.asked)
    asked = " ".join(str(u) for u, *_ in web.asked)
    assert "40.0" not in asked and "80.0" not in asked             # still only the neighbourhood goes out
    b.close()
    web.down = True                                                # restart, no internet: kept
    assert (await book(tmp_path, web).find(*IN_12))["short"] == "12 Oak Street"


def _keep_old(b):
    """A neighbourhood as 0.9.8.10 kept it: no outlines, kept just now."""
    old = ad.condense(tile(*XY, {"address": HOMES}), None, *XY)
    old.pop("v"), old.pop("h")
    with b._lock:
        b._db().execute("INSERT INTO areas VALUES (?,?,?,?,?)", (*XY, 2_000_000_000, 2_000_000_000, gzip.compress(json.dumps(old).encode())))
        b._db().commit()


async def test_a_neighbourhood_kept_before_outlines_is_downloaded_again(tmp_path):
    web = BuildingWeb(HOMES, OUT)
    b = book(tmp_path, web)
    _keep_old(b)
    assert (await b.find(*IN_12))["short"] == "12 Oak Street"
    b.close()
    web.down = True
    assert (await book(tmp_path, web).find(*IN_12))["short"] == "12 Oak Street"   # the new one was kept


async def test_old_neighbourhood_still_answers_when_the_download_fails(tmp_path):
    web = BuildingWeb(HOMES, OUT)
    b = book(tmp_path, web)
    _keep_old(b)
    web.down = True
    assert (await b.find(*IN_12))["short"] == "16 Oak Street"      # what it said before: nothing lost


async def test_private_mode_uses_the_old_one_and_downloads_nothing(tmp_path):
    web = BuildingWeb(HOMES, OUT)
    b = book(tmp_path, web)
    _keep_old(b)
    assert (await b.find(*IN_12, download=False))["short"] == "16 Oak Street"
    assert web.asked == []


async def test_no_outlines_there_at_all(tmp_path):
    assert (await book(tmp_path, BuildingWeb(HOMES, [])).find(*IN_12))["short"] == "16 Oak Street"   # the closest point, as before


def test_the_card_forgets_addresses_saved_by_the_old_rule():
    from pathlib import Path
    js = (Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js").read_text(encoding="utf-8")
    assert "k.startsWith('cr.geo2.')" in js                     # 159 was saved on the device under the old rule
    assert "const geoKey = (lat, lon) => GEO + (+lat).toFixed(5) + ',' + (+lon).toFixed(5);" in js   # 1 m, not 11 m
