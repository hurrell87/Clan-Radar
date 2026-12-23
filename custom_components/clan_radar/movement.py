"""Driving, walking or stopped, from a run of location points, with stop-and-go traffic kept as Driving.

Speed alone can't tell a traffic jam from a walk: both have minutes at 0-5 mph. What a jam has, and a
walk after parking doesn't, is:

* bursts of vehicle speed (7+ mph) every few minutes as the queue moves, and
* staying on the road the car was on: any movement keeps the heading the car had, or barely moves at all.

A walk away from a parked car usually comes after a minute or more standing still, and leaves the line of
the road (into a car park, a building, across the street). A walk along the same road shows steady walking
pace for minutes, with no vehicle-speed bursts at all.

So once someone is driving they stay "driving" (or "drive_stopped": in the car, not moving) until one of:

1. they leave the road at walking pace, either after standing still (parked, got out; 30+ seconds off the
   road) or for 90+ seconds;
2. steady walking pace for 4 minutes with nothing faster (walking along the road they parked on);
3. parked: 5 minutes without moving more than 25 m (good GPS readings only), however the phone's speed jitters.
   A queue creeps forward; a car in a car park, outside a restaurant or at a store doesn't. A jam frozen
   solid for over 5 minutes shows Stopped until the queue moves, which then starts a new drive;
4. 15 minutes without any vehicle-speed burst (a jam is rarely that solid; parked and sitting in the car);

and arriving at a saved place ends the drive where the caller checks zones (the status sensor does).

The card has the same rules in JavaScript (labelMotion), so the status sensor, the map and the colours of
"Show all movement" agree. Keep the two in step.
"""

from __future__ import annotations

import math
from typing import Any, Iterable

KMH_TO_MPH = 0.621371

VEHICLE_MPH = 10        # this fast is a vehicle: starts a drive
BURST_MPH = 7           # during a drive, a burst this fast is the queue moving
STILL_MPH = 1.5         # below this: standing still
WALK_MAX_MPH = 4.5      # steady walking pace tops out about here
HOLD_BURST_S = 4 * 60   # a burst this recent keeps it a drive, wherever they are
HOLD_ROAD_S = 15 * 60   # longest a drive holds on the same road without a burst
WALK_STEADY_S = 4 * 60  # steady walking this long without a burst: walking, even along the road
OFF_ROAD_S = 90         # off the road at walking pace this long: walking
STILL_BEFORE_WALK_S = 60  # standing still this long, then moving off the road: parked and got out
NEAR_M = 40             # within this of the last fast point: hasn't really moved (GPS wander)
CORRIDOR_DEG = 35       # heading this close to the car's: still on the same road
MAX_ACC_M = 100         # ignore poor GPS fixes
PARKED_S = 5 * 60       # this long without moving PARK_RADIUS_M: parked (Ryleigh at a restaurant showed Driving for 15 minutes)
PARK_RADIUS_M = 25      # GPS wander of a phone lying still, with room to spare
PARK_ACC_M = 50         # only readings this sure count for parking
REST_R_M = 15           # someone at rest is walking only once this far from where they rested (a still phone's
                        # speed blips of 2-3 km/h aren't a walk)
MOVING = ("drive", "drive_stopped")


def _meters(a: dict[str, Any], b: dict[str, Any]) -> float:
    la1, la2 = math.radians(a["lat"]), math.radians(b["lat"])
    dla, dlo = la2 - la1, math.radians(b["lon"] - a["lon"])
    h = math.sin(dla / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin(dlo / 2) ** 2
    return 2 * 6371000 * math.asin(min(1.0, math.sqrt(h)))


def _bearing(a: dict[str, Any], b: dict[str, Any]) -> float:
    la1, la2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlo = math.radians(b["lon"] - a["lon"])
    y = math.sin(dlo) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(dlo)
    return (math.degrees(math.atan2(y, x)) + 360) % 360


def _turn(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return 360 - d if d > 180 else d


def _mph(p: dict[str, Any], prev: dict[str, Any] | None) -> float:
    if p.get("vel") is not None and p["vel"] >= 0:
        return p["vel"] * KMH_TO_MPH
    if prev is not None:
        dt = p["tst"] - prev["tst"]
        if 3 <= dt <= 300:
            return _meters(prev, p) / dt * 2.23694
    return 0.0


class Motion:
    """Feed points in time order; read .kind after each one."""

    def __init__(self) -> None:
        self.kind: str | None = None
        self.in_drive = False
        self.fast: dict[str, Any] | None = None      # last point at burst speed or faster
        self.heading: float | None = None            # the car's heading at that point
        self.prev: dict[str, Any] | None = None
        self.still_since: float | None = None
        self.was_still = False                       # stood still long enough to have parked
        self.slow_since: float | None = None         # walking pace since, with nothing faster
        self.slow_max = 0.0
        self.off_since: float | None = None
        self.relabel_from: float | None = None       # when a drive ends, points since then were really this
        self.relabel_stop = False                    # ...and all of them a stop: the car was parked
        self.park_at: dict[str, Any] | None = None   # where the car came to rest (sure readings only)
        self.park_since: float | None = None
        self.rest_at: dict[str, Any] | None = None   # where they're at rest, out of a drive

    def step(self, p: dict[str, Any]) -> str:
        self.relabel_from, self.relabel_stop = None, False
        if (p.get("acc") or 0) > MAX_ACC_M:
            return self.kind or "stop"
        mph = _mph(p, self.prev)
        t = p["tst"]
        if mph >= VEHICLE_MPH or (self.in_drive and mph >= BURST_MPH):
            if self.fast is not None and _meters(self.fast, p) >= 30:
                self.heading = _bearing(self.fast, p)
            elif p.get("cog") is not None:
                self.heading = float(p["cog"])
            self.in_drive, self.fast = True, p
            self.still_since = self.slow_since = self.off_since = None
            self.park_at, self.park_since, self.rest_at = p, t, None
            self.was_still, self.slow_max = False, 0.0
            self.kind = "drive"
        elif self.in_drive:
            self._hold(p, mph, t)
        else:
            self.kind = self._afoot(p, mph)
        self.prev = p
        return self.kind

    def _afoot(self, p: dict[str, Any], mph: float) -> str:
        """Out of a drive: walking, or at rest. At rest stays at rest until they've really moved away."""
        sure = (p.get("acc") or 0) <= PARK_ACC_M
        if self.rest_at is not None and sure and _meters(self.rest_at, p) > REST_R_M:
            self.rest_at = None
        if mph >= STILL_MPH and self.rest_at is None:
            return "walk"
        if self.rest_at is None and sure:
            self.rest_at = p
        return "stop"

    def _hold(self, p: dict[str, Any], mph: float, t: float) -> None:
        fast = self.fast or p
        if (p.get("acc") or 0) <= PARK_ACC_M and (self.park_at is None or _meters(self.park_at, p) > PARK_RADIUS_M):
            self.park_at, self.park_since = p, t   # moved on: the clock starts again here
        moved = _meters(fast, p)
        on_road = moved <= NEAR_M or self.heading is None or _turn(_bearing(fast, p), self.heading) <= CORRIDOR_DEG
        if mph < STILL_MPH:
            self.still_since = self.still_since or t
            if t - self.still_since >= STILL_BEFORE_WALK_S:
                self.was_still = True
            self.slow_since, self.slow_max = None, 0.0
        else:
            self.slow_since = self.slow_since or t
            self.slow_max = max(self.slow_max, mph)
        self.off_since = None if on_road else (self.off_since or t)
        walking = self.slow_since is not None and STILL_MPH <= mph <= WALK_MAX_MPH
        end = None
        off_for = 0 if self.off_since is None else t - self.off_since
        if walking and not on_road and ((self.was_still and off_for >= 30) or off_for >= OFF_ROAD_S):
            end = self.still_since if self.was_still and self.still_since else self.off_since
        elif walking and t - self.slow_since >= WALK_STEADY_S and self.slow_max <= WALK_MAX_MPH:
            end = self.slow_since
        elif self.park_since is not None and t - self.park_since >= PARKED_S:
            end = self.park_since + 1
        elif t - fast["tst"] > HOLD_ROAD_S:
            end = fast["tst"] + 1
        if end is not None and t - fast["tst"] > 20:
            parked = self.park_since is not None and t - self.park_since >= PARKED_S
            self.in_drive, self.fast, self.heading = False, None, None
            self.rest_at = self.park_at if parked else None
            self.park_at = self.park_since = None
            self.relabel_from, self.relabel_stop = end, parked
            self.kind = self._afoot(p, mph)
        else:
            self.kind = "drive" if mph >= STILL_MPH else "drive_stopped"


def label(points: Iterable[dict[str, Any]]) -> list[str]:
    """A kind for every point: drive, drive_stopped, walk or stop. Ended drives are corrected backwards."""
    pts = list(points)
    out: list[str] = []
    m = Motion()
    for i, p in enumerate(pts):
        out.append(m.step(p))
        if m.relabel_from is not None:
            j = i - 1
            while j >= 0 and pts[j]["tst"] >= m.relabel_from and out[j] in MOVING:
                out[j] = "stop" if out[j] == "drive_stopped" or m.relabel_stop else "walk"
                j -= 1
    return out


def current(points: Iterable[dict[str, Any]], now: float) -> str | None:
    """How they're moving right now: drive, drive_stopped, walk, stop, or None with nothing recent."""
    pts = sorted(points, key=lambda q: q["tst"])
    if not pts:
        return None
    m = Motion()
    for p in pts:
        m.step(p)
    age = now - pts[-1]["tst"]
    if m.in_drive and m.fast is not None:
        if now - m.fast["tst"] > HOLD_ROAD_S:
            return "stop"
        # Parked, also when the phone goes quiet after stopping and sends no more readings to end it with.
        if m.park_since is not None and now - m.park_since >= PARKED_S and _meters(m.park_at, pts[-1]) <= PARK_RADIUS_M:
            return "stop"
        if m.kind == "drive" and age > 120:
            return "drive_stopped"  # no new position for a while: sitting in the queue
        return m.kind
    if age > 300:
        return "stop"
    return m.kind
