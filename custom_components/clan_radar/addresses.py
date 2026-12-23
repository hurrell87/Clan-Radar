"""Which house is this? Looked up at home, anywhere in the world.

Home Assistant downloads a small neighbourhood map (about 1-2 km across) once, keeps it, and finds the house itself.
So the services it comes from see which neighbourhood was asked for, never a spot, a person or a time of visit.

Two free, open sources, no account or key:
- Overture Maps addresses: official address points from governments in 41 countries (475 million of them), and
  building outlines (OpenStreetMap, Microsoft, Google and Esri; nearly every house in the world).
- OpenFreeMap (OpenStreetMap): street and business names, and house numbers where Overture has none.

A house number is only shown when there's a real one on the map near the spot. Nothing is guessed along the street,
which is what made numbers wrong before.

Which house: the building someone is in decides it, not the closest address point. Address points sit wherever the
county put them (often at the curb), so the point for the house next door can be closer to someone standing in their
own house. Each address point belongs to the building it's nearest to, and someone in a building gets that building's
address. Without an outline nearby, the closest address point is used, as before. Formats: PMTiles v3 and Mapbox Vector Tiles, read here without extra packages.

No Home Assistant in this file: `fetch(url, start, length)` is passed in.
"""

from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import re
import sqlite3
import threading
import time
import zlib
from collections.abc import Awaitable, Callable
from typing import Any

OVERTURE_CATALOG = "https://stac.overturemaps.org/catalog.json"
OVERTURE_FILE = "https://tiles.overturemaps.org/{release}/{theme}.pmtiles"
STREETS_INDEX = "https://tiles.openfreemap.org/planet"
Z = 14

HOUSE_M = 60          # an address point this close is the house (it can be at the street, the door or the middle of the lot)
MAPPED_M = 35         # a house number from OpenStreetMap
STREET_M = 150
EDGE_M = 70           # this close to the edge of a neighbourhood, look in the next one too
BUSINESS_M = 30
IN_BUILDING_M = 8     # a spot this close to a house outline (the driveway, the porch, a rough fix) is at that house
OWN_M = 40            # an address point further than this from a building isn't that building's
GARAGE_M = 25         # a house can still have a point a garage is nearer to, when it's this close to the house
HOUSE_M2 = 40         # smaller buildings (sheds, carports, most garages) don't get an address of their own
AREA_VER = 2          # kept neighbourhoods from before building outlines are downloaded again
KEEP_DAYS = 120       # then it's downloaded again; the old one stays in use until that works
RETRY_S = 15 * 60
MAX_TILES = 600
MAX_UNZIPPED = 48 * 1024 * 1024

# Countries that write the number before the street. Everywhere else it comes after.
NUMBER_FIRST = set("AU BD CA FR GB GH HK IE IN JM KE LK LU MC MT MY NC NG NZ PF PH PK SG TH TT UG US ZA ZW".split())
NOT_A_STOP = {  # map markers that aren't somewhere people go
    "atm", "bicycle_parking", "bollard", "border_control", "bus", "bus_stop", "cycle_barrier", "drinking_water", "entrance", "gate",
    "information", "lift_gate", "motorcycle_parking", "parking", "picnic_site", "post", "recycling", "shelter", "stile",
    "telephone", "toilets", "toll_booth", "tram_stop", "waste_basket",
}

Fetch = Callable[[str, int | None, int | None], Awaitable[bytes]]


class NotReachable(Exception):
    """The neighbourhood isn't here yet and couldn't be downloaded."""


# ---------- reading the files ----------
def _unzip(b: bytes) -> bytes:
    if b[:2] != b"\x1f\x8b":
        return b
    d = zlib.decompressobj(31)
    out = d.decompress(b, MAX_UNZIPPED)
    if d.unconsumed_tail:
        raise ValueError("too big")
    return out


def _varint(b: bytes, p: int) -> tuple[int, int]:
    r = s = 0
    while True:
        c = b[p]
        p += 1
        r |= (c & 127) << s
        if c < 128:
            return r, p
        s += 7
        if s > 63:
            raise ValueError("bad number")


def _varints(b: bytes) -> list[int]:
    out, p = [], 0
    while p < len(b):
        v, p = _varint(b, p)
        out.append(v)
    return out


def tile_id(z: int, x: int, y: int) -> int:
    """PMTiles numbers its tiles along a Hilbert curve."""
    acc, d, s = (4**z - 1) // 3, 0, 2**z // 2
    while s:
        rx, ry = int(x & s > 0), int(y & s > 0)
        d += s * s * ((3 * rx) ^ ry)
        if not ry:
            if rx:
                x, y = s - 1 - (x & (s - 1)), s - 1 - (y & (s - 1))
            x, y = y, x
        s //= 2
    return acc + d


def _directory(b: bytes) -> list[tuple[int, int, int, int]]:
    """(first tile, how many, where, length) rows."""
    v = _varints(b)
    n = v[0]
    ids, runs, lens, offs = (v[1 + i * n:1 + (i + 1) * n] for i in range(4))
    out, tid = [], 0
    for i in range(n):
        tid += ids[i]
        off = out[-1][2] + out[-1][3] if offs[i] == 0 and i else offs[i] - 1
        out.append((tid, runs[i], off, lens[i]))
    return out


def _find(rows: list[tuple[int, int, int, int]], tid: int) -> tuple[int, int, int, int] | None:
    lo, hi = 0, len(rows)
    while lo < hi:
        mid = (lo + hi) // 2
        if rows[mid][0] <= tid:
            lo = mid + 1
        else:
            hi = mid
    return rows[lo - 1] if lo else None


def _fields(b: bytes):
    p = 0
    while p < len(b):
        k, p = _varint(b, p)
        w = k & 7
        if w == 0:
            v, p = _varint(b, p)
        elif w in (1, 5):
            n = 8 if w == 1 else 4
            v, p = b[p:p + n], p + n
        elif w == 2:
            n, p = _varint(b, p)
            v, p = b[p:p + n], p + n
        else:
            raise ValueError("bad tile")
        yield k >> 3, v


def read_tile(data: bytes, x: int, y: int, want: dict[str, tuple[str, ...]]) -> dict[str, list[tuple[dict[str, str], list[list[tuple[float, float]]]]]]:
    """{layer: [(text properties, lines of (lat, lon))]} for the layers and properties asked for."""
    n = 2**Z

    def spot(px: int, py: int, ext: int) -> tuple[float, float]:
        return (math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + py / ext) / n)))), (x + px / ext) / n * 360 - 180)

    out: dict[str, list] = {}
    for num, layer in _fields(_unzip(data)):
        if num != 3:
            continue
        parts = list(_fields(layer))
        name = next((v.decode() for k, v in parts if k == 1), "")
        if name not in want:
            continue
        ext = next((v for k, v in parts if k == 5), 4096)
        keys = [v.decode() for k, v in parts if k == 3]
        vals = [v for k, v in parts if k == 4]
        wanted = {i for i, k in enumerate(keys) if k in want[name]}
        rows = out.setdefault(name, [])
        for k, feat in parts:
            if k != 2:
                continue
            props, geom = {}, b""
            for fk, fv in _fields(feat):
                if fk == 2:
                    t = _varints(fv)
                    for i in range(0, len(t) - 1, 2):
                        if t[i] in wanted:
                            text = next((vv for vk, vv in _fields(vals[t[i + 1]]) if vk == 1), None)
                            if text is not None:
                                props[keys[t[i]]] = text.decode("utf-8", "replace")
                elif fk == 4:
                    geom = fv
            g, lines, i, cx, cy = _varints(geom), [], 0, 0, 0
            while i < len(g):
                cmd, cnt = g[i] & 7, g[i] >> 3
                i += 1
                if cmd == 7:
                    continue
                for _ in range(cnt):
                    cx += (g[i] >> 1) ^ -(g[i] & 1)
                    cy += (g[i + 1] >> 1) ^ -(g[i + 1] & 1)
                    i += 2
                    if cmd == 1 or not lines:
                        lines.append([])
                    lines[-1].append(spot(cx, cy, ext))
            if props and lines:
                rows.append((props, lines))
    return out


# ---------- tidying ----------
def _tidy(s: str) -> str:
    """"KENYON Avenue" -> "Kenyon Avenue", "7Th Street" -> "7th Street". Anything not shouted is left as it is."""
    def word(w: str) -> str:
        if re.fullmatch(r"\d+(St|Nd|Rd|Th|ST|ND|RD|TH)", w):
            return w.lower()
        return w.capitalize() if len(w) > 2 and w.isupper() and w.isalpha() else w

    out = " ".join(word(w) for w in s.split())
    if s.isupper():   # all of it was shouted: short words too, apart from compass points
        out = " ".join(w if w in ("N", "S", "E", "W", "NE", "NW", "SE", "SW") else w.capitalize() if w.isalpha() else w for w in out.split())
    return out


def _town(p: dict[str, str]) -> str:
    if p.get("postal_city"):
        return _tidy(p["postal_city"])
    try:
        levels = [v.get("value") for v in json.loads(p.get("address_levels") or "[]")]
    except (ValueError, AttributeError):
        return ""
    names = [v for v in levels if isinstance(v, str) and re.search(r"[^\W\d]{3}", v)]
    return _tidy(names[-1]) if names else ""


def street_line(number: str, street: str, country: str | None) -> str:
    if not number:
        return street
    return f"{number} {street}".strip() if (country or "").upper() in NUMBER_FIRST else f"{street} {number}".strip()


def _ring_m2(ring: list) -> float:
    """A building outline's floor area in square metres."""
    if len(ring) < 3:
        return 0.0
    k = 111_320 * math.cos(math.radians(ring[0][0]))
    pts = [(b * k, a * 111_320) for a, b in ring]
    return abs(sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]))) / 2


def condense(addresses: bytes | None, streets: bytes | None, x: int, y: int, buildings: bytes | None = None) -> dict[str, Any]:
    """Just what a lookup needs, small enough to keep."""
    out: dict[str, Any] = {"v": AREA_VER, "a": [], "n": [], "s": [], "b": [], "t": [], "h": []}
    if buildings:
        for _p, rings in read_tile(buildings, x, y, {"building": ("id",)}).get("building", []):
            # Each ring separately: a building cut by the tile's edge, or one of several parts. Sheds are left out.
            out["h"] += [[[round(a, 6), round(b, 6)] for a, b in r] for r in rings if len(r) >= 3 and _ring_m2(r) >= HOUSE_M2]
    if addresses:
        seen = set()
        for p, g in read_tile(addresses, x, y, {"address": ("number", "street", "postal_city", "address_levels", "country")}).get("address", []):
            lat, lon = g[0][0]
            row = (round(lat, 6), round(lon, 6), p.get("number", ""), p.get("street", ""), _town(p), p.get("country", ""))
            key = (row[2], row[3], round(lat, 4), round(lon, 4))  # flats in one building
            if p.get("street") and key not in seen:
                seen.add(key)
                out["a"].append(row)
    if streets:
        t = read_tile(streets, x, y, {"housenumber": ("housenumber",), "transportation_name": ("name", "class"),
                                      "poi": ("name", "class", "subclass"), "place": ("name", "class")})
        pt = lambda g: (round(g[0][0][0], 6), round(g[0][0][1], 6))  # noqa: E731
        out["n"] = [(*pt(g), p["housenumber"]) for p, g in t.get("housenumber", [])]
        out["s"] = [(p["name"], [[(round(a, 6), round(b, 6)) for a, b in line] for line in g])
                    for p, g in t.get("transportation_name", []) if p.get("name") and p.get("class") not in ("path", "track", "ferry", "rail")]
        out["b"] = [(*pt(g), p["name"]) for p, g in t.get("poi", [])
                    if p.get("name") and not {p.get("class"), p.get("subclass")} & NOT_A_STOP]
        out["t"] = [(*pt(g), p["name"]) for p, g in t.get("place", []) if p.get("name") and p.get("class") in ("city", "town", "village")]
    return out


# ---------- finding the house ----------
def _m(lat: float, lon: float, a: float, b: float) -> float:
    return math.hypot((a - lat) * 111_320, (b - lon) * 111_320 * math.cos(math.radians(lat)))


def _line_m(lat: float, lon: float, line: list) -> float:
    k = 111_320 * math.cos(math.radians(lat))
    pts = [((b - lon) * k, (a - lat) * 111_320) for a, b in line]
    best = min(math.hypot(*p) for p in pts)
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        dx, dy = x2 - x1, y2 - y1
        t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / (dx * dx + dy * dy or 1)))
        best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return best


def _closest(rows: list, lat: float, lon: float, within: float) -> tuple[float, Any] | None:
    best = None
    for r in rows:
        d = _m(lat, lon, r[0], r[1])
        if d <= within and (best is None or d < best[0]):
            best = (d, r)
    return best


def _flat(lat: float, lon: float, ring: list) -> list[tuple[float, float]]:
    k = 111_320 * math.cos(math.radians(lat))
    return [((b - lon) * k, (a - lat) * 111_320) for a, b in ring]


def _ring_dist(lat: float, lon: float, ring: list) -> float:
    """Metres from a spot to a building outline; 0 inside it."""
    pts, inside, best = _flat(lat, lon, ring), False, math.inf
    for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
        if (y1 > 0) != (y2 > 0) and 0 < x1 + (0 - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
        dx, dy = x2 - x1, y2 - y1
        t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / (dx * dx + dy * dy or 1)))
        best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return 0.0 if inside else best


def _building_house(buildings: list, points: list, lat: float, lon: float) -> tuple[float, Any] | None:
    """(metres, address row) for the house someone is in, by its outline; None when no outline settles it."""
    near = []   # (outline, middle, metres from the middle to its furthest corner), so most can be skipped unmeasured
    for r in buildings:
        if _m(lat, lon, *r[0]) <= 200:
            mid = (sum(p[0] for p in r) / len(r), sum(p[1] for p in r) / len(r))
            near.append((r, mid, max(_m(mid[0], mid[1], *p) for p in r)))
    here = [(_ring_dist(lat, lon, r), _ring_m2(r), i) for i, (r, mid, rad) in enumerate(near) if _m(lat, lon, *mid) - rad <= IN_BUILDING_M]
    inside = [h for h in here if h[0] == 0]
    if inside:
        at = min(inside, key=lambda h: h[1])[2]           # inside two (a part of a bigger one): the smaller
    else:
        d, _a, at = min(here, default=(math.inf, 0, -1))
        if d > IN_BUILDING_M:
            return None
    ring, mid, rad = near[at]
    size = _ring_m2(ring)
    owned, loose = [], []
    for p in points:
        if not p[2] or _m(p[0], p[1], *mid) - rad > OWN_M:
            continue
        mine = _ring_dist(p[0], p[1], ring)
        if mine > OWN_M:
            continue
        # Is another building nearer this point? Only ones that could be are measured.
        other = min(((_ring_dist(p[0], p[1], r), r) for i, (r, m2, rd) in enumerate(near)
                     if i != at and _m(p[0], p[1], *m2) - rd < mine), default=None, key=lambda o: o[0])
        if other is None or mine <= other[0]:
            owned.append((mine, _m(lat, lon, p[0], p[1]), p))
        elif mine <= GARAGE_M and _ring_m2(other[1]) < size * 0.6:
            loose.append((mine, _m(lat, lon, p[0], p[1]), p))
    if owned:   # its own address; several in one building (flats): one inside it, then the one nearest the spot
        best = min(owned, key=lambda o: (o[0] > 0, o[1]))
    elif loose:  # its point is nearer a smaller building, like a garage by the street: still this house's
        best = min(loose, key=lambda o: o[0])
    else:
        return None
    return best[1], best[2]


def look(areas: list[dict[str, list]], lat: float, lon: float, country: str | None = None) -> dict[str, str] | None:
    """{name, addr, road, short}: what the card shows. None when the map has nothing here."""
    def rows(k: str) -> list:
        return [r for a in areas for r in a.get(k, [])]

    def road(la: float, lo: float) -> str:
        d, name = min(((min(_line_m(la, lo, ln) for ln in g), n) for n, g in rows("s")), default=(STREET_M + 1, ""))
        return name if d <= STREET_M else ""

    near = _closest(rows("a"), lat, lon, STREET_M)
    if own := _building_house(rows("h"), rows("a"), lat, lon):
        near = (min(own[0], HOUSE_M), own[1])
    number = street = town = ""
    house_m = HOUSE_M
    if near and near[1][5]:
        country = near[1][5]
    if near:
        town = near[1][4]
    if near and near[0] <= HOUSE_M and near[1][2]:
        house_m, number, street = near[0], near[1][2], _tidy(near[1][3])
    elif mapped := _closest(rows("n"), lat, lon, MAPPED_M):
        house_m, number = mapped[0], mapped[1][2].split(";")[0]
        street = road(mapped[1][0], mapped[1][1])
        if not street:
            number = ""
    if not street:
        street = road(lat, lon) or (_tidy(near[1][3]) if near else "")
    if not town and (t := _closest(rows("t"), lat, lon, 5_000)):
        town = t[1][2]
    biz = _closest(rows("b"), lat, lon, BUSINESS_M)
    name = biz[1][2] if biz and biz[0] < house_m else ""
    line = street_line(number, street, country)
    addr = ", ".join(v for v in (line, town) if v)
    if not addr and not name:
        return None
    return {"name": name, "addr": addr, "road": street, "short": name or line or town}


# ---------- keeping neighbourhoods ----------
def tile_of(lat: float, lon: float) -> tuple[float, float]:
    n, s = 2**Z, math.radians(max(-85.0, min(85.0, lat)))
    return (lon + 180) / 360 * n, (1 - math.asinh(math.tan(s)) / math.pi) / 2 * n


def tiles_near(lat: float, lon: float) -> list[tuple[int, int]]:
    """The neighbourhood, and the ones next door when the spot is close to the edge."""
    fx, fy = tile_of(lat, lon)
    edge, n = EDGE_M / (40_075_017 * math.cos(math.radians(lat)) / 2**Z), 2**Z
    xs = {math.floor(fx - edge) % n, math.floor(fx) % n, math.floor(fx + edge) % n}
    ys = {v for v in (math.floor(fy - edge), math.floor(fy), math.floor(fy + edge)) if 0 <= v < n}
    home = (math.floor(fx) % n, math.floor(fy))
    return [home, *sorted({(x, y) for x in xs for y in ys} - {home})]


class AddressBook:
    """Neighbourhoods on disk, downloaded when someone first goes there."""

    def __init__(self, path: str, fetch: Fetch) -> None:
        self._path, self._fetch = path, fetch
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.Lock()
        self._mem: dict[tuple[int, int], dict[str, list]] = {}
        self._busy: dict[tuple[int, int], asyncio.Lock] = {}
        self._gate = asyncio.Semaphore(2)
        self._failed: dict[tuple[int, int], float] = {}
        self._pm: dict[str, dict[str, Any]] = {}   # per Overture file: addresses, buildings
        self._streets: tuple[float, str] | None = None

    # disk (runs in a thread)
    def _db(self) -> sqlite3.Connection:
        if self._conn is None:
            os.makedirs(os.path.dirname(self._path), exist_ok=True)
            c = sqlite3.connect(self._path, check_same_thread=False)
            c.execute("CREATE TABLE IF NOT EXISTS areas (x INTEGER, y INTEGER, at INTEGER, used INTEGER, data BLOB, PRIMARY KEY (x, y))")
            self._conn = c
        return self._conn

    def _load(self, t: tuple[int, int]) -> tuple[int, dict[str, list]] | None:
        with self._lock:
            row = self._db().execute("SELECT at, data FROM areas WHERE x=? AND y=?", t).fetchone()
            if not row:
                return None
            self._db().execute("UPDATE areas SET used=? WHERE x=? AND y=?", (int(time.time()), *t))
            self._db().commit()
        return row[0], json.loads(gzip.decompress(row[1]))

    def _keep(self, t: tuple[int, int], raw: tuple[bytes | None, ...]) -> dict[str, list]:
        area = condense(raw[0], raw[1], *t, raw[2] if len(raw) > 2 else None)
        now = int(time.time())
        with self._lock:
            c = self._db()
            c.execute("INSERT OR REPLACE INTO areas VALUES (?,?,?,?,?)", (*t, now, now, gzip.compress(json.dumps(area).encode())))
            c.execute("DELETE FROM areas WHERE rowid NOT IN (SELECT rowid FROM areas ORDER BY used DESC LIMIT ?)", (MAX_TILES,))
            c.commit()
        return area

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    # downloads
    async def _address_tile(self, x: int, y: int) -> bytes | None:
        return await self._overture_tile("addresses", x, y)

    async def _building_tile(self, x: int, y: int) -> bytes | None:
        return await self._overture_tile("buildings", x, y)

    async def _overture_tile(self, theme: str, x: int, y: int) -> bytes | None:
        pm, now = self._pm.get(theme, {}), time.time()
        if not pm or now - pm["at"] > 86_400:
            release = json.loads(await self._fetch(OVERTURE_CATALOG, None, None))["latest"]
            if not re.fullmatch(r"[0-9.\-]{8,20}", str(release)):
                raise ValueError("unexpected release")
            url = OVERTURE_FILE.format(release=release, theme=theme)
            if pm.get("url") == url:
                pm["at"] = now
            else:
                h = await self._fetch(url, 0, 127)
                if h[:8] != b"PMTiles\x03" or h[97] not in (1, 2) or h[98] not in (1, 2) or h[101] != Z:
                    raise ValueError("unexpected file")
                q = [int.from_bytes(h[8 + i * 8:16 + i * 8], "little") for i in range(8)]
                pm = self._pm[theme] = {"url": url, "at": now, "leaf": q[4], "data": q[6], "dirs": {}, "root": _directory(_unzip(await self._fetch(url, q[0], q[1])))}
        rows, tid = pm["root"], tile_id(Z, x, y)
        for _ in range(4):
            hit = _find(rows, tid)
            if hit is None:
                return None
            first, run, off, length = hit
            if run:
                return await self._fetch(pm["url"], pm["data"] + off, length) if tid < first + run else None
            if off not in pm["dirs"]:
                if len(pm["dirs"]) > 8:
                    pm["dirs"].clear()
                pm["dirs"][off] = _directory(_unzip(await self._fetch(pm["url"], pm["leaf"] + off, length)))
            rows = pm["dirs"][off]
        return None

    async def _street_tile(self, x: int, y: int) -> bytes | None:
        now = time.time()
        if not self._streets or now - self._streets[0] > 86_400:
            tpl = json.loads(await self._fetch(STREETS_INDEX, None, None))["tiles"][0]
            if not tpl.startswith("https://tiles.openfreemap.org/"):
                raise ValueError("unexpected address")
            self._streets = (now, tpl)
        return await self._fetch(self._streets[1].replace("{z}", str(Z)).replace("{x}", str(x)).replace("{y}", str(y)), None, None)

    async def _area(self, t: tuple[int, int], download: bool) -> dict[str, list] | None:
        if t in self._mem:
            return self._mem[t]
        loop = asyncio.get_running_loop()
        async with self._busy.setdefault(t, asyncio.Lock()):
            if t in self._mem:
                return self._mem[t]
            kept = await loop.run_in_executor(None, self._load, t)
            area = kept[1] if kept else None
            # Kept before building outlines (0.9.8.10 and older): downloaded again, and used until that works.
            stale = not kept or time.time() - kept[0] > KEEP_DAYS * 86_400 or kept[1].get("v") != AREA_VER
            if download and stale and time.time() - self._failed.get(t, 0) > RETRY_S:
                async with self._gate:
                    got = await asyncio.gather(self._address_tile(*t), self._street_tile(*t), self._building_tile(*t), return_exceptions=True)
                if any(isinstance(g, asyncio.CancelledError) for g in got):
                    raise asyncio.CancelledError
                raw = tuple(None if isinstance(g, BaseException) else g for g in got)
                try:
                    if not any(isinstance(g, BaseException) for g in got):
                        area = await loop.run_in_executor(None, self._keep, t, raw)
                    else:
                        self._failed[t] = time.time()
                        if area is None and any(raw):   # half of it is better than nothing, but isn't kept
                            return await loop.run_in_executor(None, condense, raw[0], raw[1], *t, raw[2])
                except (ValueError, IndexError, KeyError, zlib.error):
                    self._failed[t] = time.time()
            if area is not None:
                if len(self._mem) >= 12:
                    self._mem.pop(next(iter(self._mem)))
                self._mem[t] = area
            return area

    async def find(self, lat: float, lon: float, country: str | None = None, download: bool = True) -> dict[str, str] | None:
        """The address at a spot. `download` off (private mode): only neighbourhoods already kept at home."""
        tiles = tiles_near(lat, lon)
        home = await self._area(tiles[0], download)
        if home is None:
            raise NotReachable
        areas = [home, *[a for t in tiles[1:] if (a := await self._area(t, download)) is not None]]
        return await asyncio.get_running_loop().run_in_executor(None, look, areas, lat, lon, country)
