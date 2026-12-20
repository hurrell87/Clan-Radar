"""Stop-and-go traffic stays Driving; walks after parking are still walks (movement.py)."""

from __future__ import annotations

import math

from custom_components.clan_radar import movement as mv

LAT0, LON0, T0 = 41.43, -82.20, 1_800_000_000


class Route:
    """Make OwnTracks-like points: move at a speed, in a direction, reporting every few seconds."""

    def __init__(self) -> None:
        self.lat, self.lon, self.t = LAT0, LON0, T0
        self.pts: list[dict] = []
        self.marks: dict[str, int] = {}

    def mark(self, name: str) -> None:
        self.marks[name] = len(self.pts)

    def go(self, mph: float, seconds: int, bearing: float = 90, every: int = 5) -> "Route":
        for _ in range(0, seconds, every):
            d = mph * 0.44704 * every
            b = math.radians(bearing)
            self.lat += d * math.cos(b) / 111_320
            self.lon += d * math.sin(b) / (111_320 * math.cos(math.radians(self.lat)))
            self.t += every
            if mph > 0 or not self.pts or self.t - self.pts[-1]["tst"] >= 30:
                self.pts.append({"tst": self.t, "lat": self.lat, "lon": self.lon, "acc": 5,
                                 "vel": mph / mv.KMH_TO_MPH, "cog": bearing})
        return self


def kinds(r: Route, a: str | None = None, b: str | None = None) -> list[str]:
    lab = mv.label(r.pts)
    return lab[r.marks[a] if a else 0: r.marks[b] if b else None]


def test_stop_and_go_jam_stays_driving():
    r = Route().go(45, 120)
    r.mark("jam")
    for i in range(10):                   # 20+ minutes of stop, creep, short burst
        r.go(0, 90 + (i % 3) * 30)
        r.go(3, 40)                       # creeping at walking pace
        r.go(0, 45)
        r.go(11, 15)                      # the queue moves for a moment
    r.mark("end")
    assert set(kinds(r, "jam", "end")) <= {"drive", "drive_stopped"}


def test_long_standstill_in_a_jam_is_driving_stopped():
    r = Route().go(50, 120)
    r.mark("still")
    r.go(0, 4 * 60 + 30)                  # a long light or a stuck queue, under the 5 minutes that mean parked
    assert set(kinds(r, "still")) <= {"drive", "drive_stopped"}
    assert mv.current(r.pts, r.t + 20) == "drive_stopped"


def _restaurant() -> Route:
    """Shaped like a real stop (Dec 20): slowing into a car park, then a phone lying still that reports every
    2 s with metre-level wander, now and then a rough reading and a speed blip of 2-3 km/h."""
    r = Route().go(40, 300)
    r.go(12, 20, bearing=180)             # turning into the car park
    r.go(6, 10, bearing=180)
    r.mark("parked")
    base = (r.lat, r.lon)
    for i in range(0, 20 * 60, 2):
        r.t += 2
        wob = ((i % 7) - 3) * 0.000008     # about a metre either way
        p = {"tst": r.t, "lat": base[0] + wob, "lon": base[1] - wob, "acc": 4, "vel": None, "cog": None}
        if i % 37 == 0:
            p["acc"] = 90                   # a rough reading now and then
        if i % 53 == 0:
            p["vel"] = 3.0                  # a 2 mph blip
        r.pts.append(p)
    return r


def test_parked_at_a_restaurant_is_stopped_after_five_minutes():
    """Ryleigh showed Driving for 15 minutes at a restaurant: the car hadn't moved since she pulled in."""
    r = _restaurant()
    i = r.marks["parked"]
    t0 = r.pts[i]["tst"]
    four = next(j for j, p in enumerate(r.pts) if p["tst"] >= t0 + 4 * 60)
    six = next(j for j, p in enumerate(r.pts) if p["tst"] >= t0 + 6 * 60)
    assert mv.current(r.pts[:four], r.pts[four - 1]["tst"]) in ("drive", "drive_stopped")   # could still be a light
    assert mv.current(r.pts[:six], r.pts[six - 1]["tst"]) == "stop"
    # Afterwards the whole stay is a stop, from when the car came to rest, also in "Show all movement":
    # the phone's 2 mph blips while lying still aren't a walk.
    lab = mv.label(r.pts)
    assert set(lab[i + 10:]) == {"stop"}
    blip = [p for p in r.pts if p["vel"] == 3.0][-1]
    assert mv.current(r.pts[:r.pts.index(blip) + 1], blip["tst"]) == "stop"
    # Getting up and walking out to the car is a walk again.
    r.go(3, 120, bearing=0)
    assert mv.current(r.pts, r.t) == "walk"


def test_parked_then_the_phone_goes_quiet():
    """Battery saver sends nothing more once parked: the time since the car stopped still ends the drive."""
    r = Route().go(35, 300)
    r.go(0, 70)                           # a minute of readings at rest, then nothing
    assert mv.current(r.pts, r.t + 60) == "drive_stopped"
    assert mv.current(r.pts, r.t + 5 * 60) == "stop"


def test_a_queue_that_creeps_stays_driving():
    """Creeping forward 30 m or more every few minutes is a queue, not a parked car."""
    r = Route().go(45, 120)
    r.mark("jam")
    for _ in range(3):                    # under the 15 minutes without a burst that end any drive
        r.go(0, 4 * 60)
        r.go(5, 15)                       # creeps about 35 m
    assert set(kinds(r, "jam")) <= {"drive", "drive_stopped"}


def test_park_and_walk_into_a_store_is_a_walk():
    r = Route().go(30, 300)
    r.go(5, 20)                           # into the car park
    r.mark("park")
    r.go(0, 120)                          # parked, getting out
    r.mark("walk")
    r.go(3, 300, bearing=0)               # walking across to the store
    lab = kinds(r, "walk")
    assert lab.count("walk") / len(lab) >= 0.9
    assert mv.current(r.pts, r.t + 5) == "walk"


def test_walk_along_the_same_road_after_parking_is_a_walk():
    r = Route().go(30, 300)
    r.go(0, 30)
    r.mark("walk")
    r.go(3, 6 * 60)                       # same direction as the car, steady walking pace
    lab = kinds(r, "walk")
    assert lab.count("walk") / len(lab) >= 0.9


def test_walk_without_a_drive_is_a_walk():
    r = Route().go(3, 600, bearing=200)
    assert set(kinds(r)[1:]) == {"walk"}


def test_slow_turn_after_waiting_at_a_light_stays_driving():
    r = Route().go(35, 120)
    r.go(0, 75)                           # long red light
    r.mark("turn")
    r.go(3, 20, bearing=0)                # crawling round the corner
    r.go(25, 60, bearing=0)
    assert set(kinds(r, "turn")) <= {"drive", "drive_stopped"}


def test_drive_ends_after_fifteen_minutes_without_moving_on():
    r = Route().go(40, 120)
    r.go(0, 16 * 60)
    assert mv.current(r.pts, r.t) == "stop"


async def test_hub_keeps_live_tracking_and_driving_in_a_jam(hass, hass_admin_user):
    import time
    from collections import deque

    from custom_components.clan_radar.const import MODE_MOVE, STATUS_NO_SIGNAL
    from tests.test_access import _person, _setup

    fl = await _setup(hass)
    _person(hass, "kid")
    now = time.time()
    r = Route()
    r.go(45, 120)
    r.go(4, 20)
    r.go(0, 10)                                # stopped in the queue, phone goes quiet
    shift = now - 4.5 * 60 - r.t              # the last point was 4.5 minutes ago (5 still minutes would be parked)
    pts = [{**p, "tst": p["tst"] + shift} for p in r.pts]
    fl._recent["kid"] = deque(pts, maxlen=400)
    fl.last["kid"] = pts[-1]
    m = fl.members["kid"]
    m["mode"] = MODE_MOVE
    assert fl.motion("kid", now) == "drive_stopped"
    fl._maybe_end_drive("kid", m, now)
    assert m["mode"] == MODE_MOVE              # not dropped to battery saver in traffic
    assert fl.status("kid")["status"] != STATUS_NO_SIGNAL
    # 16 minutes with no movement at all: the drive is over
    assert fl.motion("kid", now + 10 * 60) == "stop"
    fl._maybe_end_drive("kid", m, now + 10 * 60)
    assert m["mode"] != MODE_MOVE


def test_card_rules_match_the_server():
    """The card's labelMotion gives the same answer as movement.label on the same points."""
    import json
    import pathlib
    import shutil
    import subprocess

    import pytest

    if not shutil.which("node"):
        pytest.skip("node isn't installed")
    js = (pathlib.Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js").read_text()
    start = js.index("  const MV = {")
    end = js.index("\n  }\n", js.index("  function motionNow(")) + 4
    code = ("const miles=(a1,o1,a2,o2)=>{const r=x=>x*Math.PI/180,R=3958.8;const d1=r(a2-a1),d2=r(o2-o1);"
            "const h=Math.sin(d1/2)**2+Math.cos(r(a1))*Math.cos(r(a2))*Math.sin(d2/2)**2;return 2*R*Math.asin(Math.min(1,Math.sqrt(h)));};"
            "const mi=(p,q)=>miles(p.lat,p.lon,q.lat,q.lon);\n" + js[start:end] +
            "\nlet s='';process.stdin.on('data',d=>s+=d).on('end',()=>process.stdout.write(JSON.stringify(labelMotion(JSON.parse(s)))));")
    routes = []
    r = Route().go(45, 120)
    for i in range(10):
        r.go(0, 90 + (i % 3) * 30).go(3, 40).go(0, 45).go(11, 15)
    routes.append(r)
    routes.append(Route().go(30, 300).go(5, 20).go(0, 120).go(3, 300, bearing=0))
    routes.append(Route().go(30, 300).go(0, 30).go(3, 360))
    routes.append(Route().go(35, 120).go(0, 75).go(3, 20, bearing=0).go(25, 60, bearing=0))
    routes.append(_restaurant())
    routes.append(Route().go(45, 120).go(0, 240).go(5, 15).go(0, 240).go(5, 15))
    for r in routes:
        pts = [{"t": p["tst"] * 1000, "lat": p["lat"], "lon": p["lon"], "spd": None if p["vel"] is None else p["vel"] / 3.6, "acc": p["acc"], "cog": p["cog"]}
               for p in r.pts]
        out = subprocess.run(["node", "-e", code], input=json.dumps(pts), capture_output=True, text=True, check=True)
        assert json.loads(out.stdout) == mv.label(r.pts)
