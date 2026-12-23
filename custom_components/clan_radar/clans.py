"""Clans: groups of people who see each other on the map, also with people from another home.

Inside one home, a clan is a group of the family's people, picked from the map's clan switcher. Admin permissions
still decide what each login sees there.

A person in another home (another Home Assistant) joins with a link that someone in the clan sends them. Each pair of
homes then has a "link": one webhook on each side and a key only those two know. Every few seconds each side sends the
other the people it shares (with the clan's name), what's new in their location history and how they are right now, as
one sealed message (clan_wire.py). Nothing goes through anyone else's server.

A clan is made of homes, and each home's people are nested under it (version 2). Every home has its own signing key and
signs its own list of people, numbered with a version only it raises. A home passes the lists it holds on to its other
links unchanged, so everyone in a clan sees everyone, whatever shape the links make (a chain, a triangle, more): a list
that comes round a second way is the same home with the same version, not new people. A home nobody lists any more, or
that hasn't been heard of for a week, is dropped; one that left sends a signed last list saying so.

Who can do what:
- Anyone can start a clan. They join it themselves; an admin can add anyone in the home.
- Anyone else joins a clan themselves, and leaves it themselves. An admin can add and remove anyone.
- A kid shares with another home only after an admin says OK ("ok" on their place in the clan).
- People from another home are seen only by logins whose own person is in that clan, never by the rest of the
  home, and never as Home Assistant entities (every login can read those).
- Leaving, removing someone or ending a link deletes what the other side had of them.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from homeassistant.auth.models import User
from homeassistant.components import webhook
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.loader import async_get_integration

from . import access, checkin, clan_wire
from .const import DOMAIN
from .db import FIELDS as DB_FIELDS
from .driving import KMH_TO_MPH

if TYPE_CHECKING:
    from .hub import ClanRadar

_LOGGER = logging.getLogger(__name__)

INVITE_HOURS = 24
MAX_CLANS = 20            # per home
MAX_LINKS = 20            # other homes per clan
MAX_HOMES = 20            # other homes per clan, however they're linked
POINTS_PER_SEND = 800     # keeps one message well under clan_wire.MAX_BYTES
HEARTBEAT_S = 300         # tell the other side we're here even when nobody moved
BACKOFF_MAX_S = 900
CONNECTING_S = 600  # a new link says "Connecting" this long at most
FAILING_AFTER_S = 1800
STALE_S = FAILING_AFTER_S  # a home not heard of this long isn't passed on, and the map says so
FORGET_S = 30 * 86400      # and after this long it's dropped (a home that left: its last list is kept this long)
TICK_S = 5
ACK = "clan_radar"  # in our own replies, so an empty answer from Home Assistant isn't taken for one
INVITE_PAGE = ("This is an invite to a clan in Clan Radar. To join, open Clan Radar in your own Home Assistant, tap ⋮ → Clans → "
               "Join with a link, and paste this whole link there.")
INVITE_GONE = "This clan invite was already used or has run out. Ask for a new one."    # the card says a link isn't getting through after this long


class Refused(Exception):
    """Something a login may not do, or a link that didn't work. The code goes to the card, which says it in words."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def person_id(cid: str, home: str, rid: str) -> str:
    """Our own id for someone from another home: the same whichever way their home's list came, and only their home
    (which holds the key its id is made from) can list them."""
    return "clan_" + hashlib.sha256(f"{cid}:{home}:{rid}".encode()).hexdigest()[:12]


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


class Clans:
    def __init__(self, fl: ClanRadar) -> None:
        self.fl = fl
        self.hass: HomeAssistant = fl.hass
        self._busy: set[str] = set()       # links being sent to right now
        self._unsub = None
        self._locks: dict[str, asyncio.Lock] = {}
        self.app = ""                      # this Clan Radar's version, told to other homes (async_load)

    # ---------- stored data ----------
    @property
    def clans(self) -> dict[str, dict[str, Any]]:
        return self.fl.data.setdefault("clans", {})

    @property
    def people(self) -> dict[str, dict[str, Any]]:
        """People from other homes, by our own id for them (person_id)."""
        return self.fl.data.setdefault("clan_people", {})

    @property
    def home(self) -> dict[str, str]:
        """This home's signing key and the id made from it. Made once; other homes know us by it."""
        h = self.fl.data.setdefault("clan_home", {})
        if "seed" not in h:
            h["seed"] = clan_wire.new_home_key()
            h["pub"] = clan_wire.home_pub(h["seed"])
            h["id"] = clan_wire.home_id(h["pub"])
        return h

    @staticmethod
    def _room(c: dict[str, Any]) -> None:
        """Other homes take at most clan_wire.MAX_PEOPLE from one home's list: one more would be left out without a word."""
        if len(c["people"]) >= clan_wire.MAX_PEOPLE:
            raise Refused("too_many_people")

    def home_label(self) -> str:
        """The name other homes see for this home: what an admin set in Clans, or Home Assistant's own."""
        return clan_wire.clean_name(self.fl.data.get("clan_home", {}).get("label")) or clan_wire.clean_name(self.hass.config.location_name) or ""

    async def async_home_name(self, user: User, name: str) -> None:
        """An admin names this home for the other homes in its clans. Empty goes back to Home Assistant's name."""
        if not self._admin(user):
            raise Refused("not_allowed")
        label = clan_wire.clean_name(name) if name and name.strip() else ""
        if name and name.strip() and not label:
            raise Refused("name")
        h = self.home
        if label:
            h["label"] = label
        else:
            h.pop("label", None)
        await self.fl.async_save()
        self.kick()   # a new list goes out with the new name

    def _lock(self, cid: str) -> asyncio.Lock:
        """One per clan: a message on one link and a change from the card can't both change its homes at once."""
        return self._locks.setdefault(cid, asyncio.Lock())

    def _rid_of(self, mid: str) -> str:
        """The id other homes know one of our people by. Not their member id: that's made from their name."""
        rids = self.fl.data.setdefault("clan_rids", {})
        if mid not in rids:
            rids[mid] = clan_wire.new_rid()
        return rids[mid]

    def _links(self):
        for cid, c in self.clans.items():
            for lid, link in c.get("links", {}).items():
                yield cid, c, lid, link

    def is_remote(self, mid: str) -> bool:
        return mid in self.people

    # ---------- start and stop ----------
    async def async_load(self) -> None:
        now = time.time()
        if self.fl.data.get("clan_wire") != clan_wire.WIRE:
            # Clans from the 0.9.9b test builds can't talk to this version: start over (they were never in a release).
            for pid in list(self.people):
                await self.hass.async_add_executor_job(self.fl.db.delete_member, pid)
            self.fl.data["clans"], self.fl.data["clan_people"] = {}, {}
            self.fl.data["clan_wire"] = clan_wire.WIRE
            await self.fl.async_save()
        try:
            self.app = str((await async_get_integration(self.hass, DOMAIN)).version or "")
        except Exception:  # noqa: BLE001 - no integration loader (a bare start): the version just isn't told
            self.app = ""
        if self.fl.data.get("clan_level", 2) < 3:
            self._mark_joined()
            self.fl.data["clan_level"] = 3
            await self.fl.async_save()
        _ = self.home
        for cid, c in self.clans.items():
            c.setdefault("people", {})
            c.setdefault("links", {})
            c.setdefault("homes", {})
            for hook, inv in list(c.setdefault("invites", {}).items()):
                if inv.get("expires", 0) > now:
                    self._register_invite(hook)
                else:
                    c["invites"].pop(hook)
            for mid in [m for m in c["people"] if m not in self.fl.members]:
                c["people"].pop(mid)  # removed while Clan Radar wasn't running
        for _cid, _c, lid, link in self._links():
            self._register_link(lid, link)
            # Say hello right away after a restart: the other home hears we're back and sends what it held back.
            link["next"], link["fail"] = 0, 0
            link.pop("roster", None)
            link["sent_ver"] = {}   # send every list in full once: the other side may have lost what it held
        for pid, p in list(self.people.items()):
            c = self.clans.get(p.get("clan"))
            if not c or p.get("home") not in c["homes"] or c["homes"][p["home"]].get("left"):
                self.people.pop(pid)
        # Every few seconds, not a loop that never ends: Home Assistant (and its tests) can wait for every task to finish.
        self._unsub = async_track_time_interval(self.hass, self._tick, timedelta(seconds=TICK_S))

    async def async_unload(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None
        for c in self.clans.values():
            for hook in c.get("invites", {}):
                webhook.async_unregister(self.hass, hook)
            for link in c.get("links", {}).values():
                webhook.async_unregister(self.hass, link["hook"])

    def hooks(self) -> set[str]:
        """Our webhooks, for the clanradar.net relay to pass on (trailvyu_relay.hooks)."""
        out = set()
        for c in self.clans.values():
            out |= set(c.get("invites", {}))
            out |= {link["hook"] for link in c.get("links", {}).values()}
        return out

    def hook_kind(self, hook: str) -> str | None:
        for c in self.clans.values():
            if hook in c.get("invites", {}):
                return "invite"
            if any(link["hook"] == hook for link in c.get("links", {}).values()):
                return "link"
        return None

    async def handle(self, hook: str, request: Any) -> web.Response | None:
        """A clan webhook that came through the clanradar.net relay."""
        kind = self.hook_kind(hook)
        if kind == "invite":
            return await self._handle_invite(self.hass, hook, request)
        if kind == "link":
            return await self._handle_link(self.hass, hook, request)
        return None

    @callback
    def _register_link(self, lid: str, link: dict[str, Any]) -> None:
        webhook.async_register(self.hass, DOMAIN, "Clan Radar: clan link", link["hook"], self._handle_link,
                               local_only=False, allowed_methods=("POST",))

    @callback
    def _register_invite(self, hook: str) -> None:
        webhook.async_register(self.hass, DOMAIN, "Clan Radar: clan invite", hook, self._handle_invite,
                               local_only=False, allowed_methods=("GET", "HEAD", "POST"))

    async def _drop_hook(self, hook: str) -> None:
        webhook.async_unregister(self.hass, hook)
        await self.fl._delete_cloudhook(hook)  # noqa: SLF001 - the hub owns Nabu Casa's cloudhooks

    @callback
    def _save_later(self) -> None:
        self.fl._store.async_delay_save(lambda: self.fl.data, 30)  # noqa: SLF001

    def kick(self) -> None:
        """Something changed: send now instead of on the next round."""
        if self._unsub:
            self.hass.async_create_task(self._tick())

    # ---------- who's who ----------
    def _own(self, user: User | None) -> list[str]:
        return checkin.owned_members(self.fl, user)

    def _admin(self, user: User | None) -> bool:
        """An admin of this home: their person's role is Admin (access.role_of)."""
        return access.is_admin(self.fl, user)

    def _mark_joined(self) -> None:
        """Clans joined with a link before 0.9.9b15 weren't marked, so whoever pasted the link counted as having started
        them. Joining makes the clan and its first link in the same moment, by the same login; a clan started here gets
        its first link only once another home takes an invite. A joined clan whose links all ended can't be told apart."""
        for c in self.clans.values():
            if "joined" in c or not c.get("by"):
                continue
            first = min(c.get("links", {}).values(), key=lambda k: k.get("at", 0), default=None)
            c["joined"] = bool(first and first.get("by") == c["by"] and abs(first.get("at", 0) - c.get("at", 0)) <= 2)

    @staticmethod
    def _started(user: User | None, c: dict[str, Any]) -> bool:
        """This login started the clan here. A clan joined from another home's link was started there."""
        return user is not None and c.get("by") == user.id and not c.get("joined")

    def _in(self, user: User | None, c: dict[str, Any], shared_only: bool = True) -> bool:
        """This login's own person is in the clan (and, with shared_only, not still waiting for a parent's OK)."""
        return any(mid in c["people"] and (c["people"][mid].get("ok") or not shared_only) for mid in self._own(user))

    def _shared(self, c: dict[str, Any]) -> list[str]:
        """Our people the clan's other homes may see: kids only once an admin said OK."""
        return [mid for mid, e in c["people"].items() if mid in self.fl.members and e.get("ok")]

    def can_view(self, user: User | None, pid: str) -> bool:
        """Someone from another home, seen by a login whose own person is in that clan."""
        p = self.people.get(pid)
        c = p and self.clans.get(p["clan"])
        return bool(c) and self._in(user, c)

    def can_history(self, user: User | None, pid: str) -> bool:
        """Their trips, for the same logins, once an admin allowed that login other homes' trips. Being allowed everyone's
        trips at home isn't enough: that was given before there were other homes."""
        p = access.perms_for(self.fl, user)
        return self.can_view(user, pid) and p["history"] == "all" and p["other_homes"]

    # ---------- what the card gets ----------
    def card_info(self, user: User | None) -> dict[str, Any]:
        admin = self._admin(user)
        adult = self._adult(user)
        own = set(self._own(user))
        now = time.time()
        out = []
        for cid, c in self.clans.items():
            mine = self._in(user, c, shared_only=False)
            if not (mine or admin):
                continue
            seen = self._in(user, c)
            links = c["links"]
            out.append({
                "id": cid, "name": c["name"], "mine": mine, "seen": seen,
                "can_delete": admin or self._started(user, c),
                "can_rename": admin or self._started(user, c),
                "started": self._started(user, c),
                "can_invite": self._can_invite(user, c),
                "people": [{
                    "id": mid, "name": self.fl.members[mid]["name"], "ok": bool(e.get("ok")), "own": mid in own,
                    "kid": self.fl.is_kid(mid),
                } for mid, e in c["people"].items() if mid in self.fl.members],
                # Names of people from other homes, for whoever may manage the clan; where they are only for its members.
                "remote": [{"id": pid, "name": p["name"], "kid": p.get("kid", False), "link": p.get("link"),
                            "home": c["homes"].get(p["home"], {}).get("label", "")}
                           for pid, p in self.people.items() if p["clan"] == cid],
                "links": [{
                    "id": lid, "can_remove": self._can_unlink(user, c, lid),
                    "ok": bool(link.get("ok_at")) and now - link.get("ok_at", 0) < FAILING_AFTER_S,
                    # Just joined: nothing has come from their home yet, so their people aren't here either.
                    "waiting": not link.get("heard_at") and now - link.get("at", 0) < CONNECTING_S,
                    "since": int(link.get("at", 0)), "last_ok": int(link["ok_at"]) if link.get("ok_at") else None,
                    # Its home's Clan Radar, and whether sharing with it waits until it updates to `need` or newer.
                    "home": c["homes"].get(link.get("home"), {}).get("label", ""), "app": link.get("app", ""),
                    "paused": bool(link.get("paused")), "need": clan_wire.LEVEL_FROM[clan_wire.MIN_LEVEL],
                } for lid, link in links.items()],
                "invites": [{"link": inv["link"], "expires": int(inv["expires"])}
                            for inv in c.get("invites", {}).values() if inv["expires"] > now and (admin or mine)],
            })
        out.sort(key=lambda x: x["name"].lower())
        return {
            "clans": out,
            # Who this login may put in a clan: anyone for an admin, otherwise their own person.
            "home_name": self.home_label() if admin else None,
            "home_name_ha": (clan_wire.clean_name(self.hass.config.location_name) or "") if admin else None,
            # Whom this login may put in a clan: an admin or an adult anyone in the home, a kid only themselves.
            "clan_pick": [{"id": mid, "name": m["name"]} for mid, m in self.fl.members.items() if admin or adult or mid in own],
            "clan_states": [self._state(pid, p) for pid, p in self.people.items() if self.can_view(user, pid)],
        }

    def _state(self, pid: str, p: dict[str, Any]) -> dict[str, Any]:
        """Someone from another home as the card sees a Clan Radar tracker. Never a real entity: those every login can read."""
        snap, last = p.get("snap") or {}, p.get("last") or {}
        pin = snap.get("pin") or ({"lat": last["lat"], "lon": last["lon"], "acc": last.get("acc")} if last else None)
        a: dict[str, Any] = {
            "friendly_name": p["name"], "source_type": "gps", "member_id": pid, "fl_clan": p["clan"], "fl_remote": True,
            "status": snap.get("status") or "waiting_for_phone", "motion": snap.get("motion"),
        }
        held = (self.clans.get(p["clan"]) or {}).get("homes", {}).get(p.get("home")) or {}
        if held:
            a["fl_home"] = held.get("label", "")
            if time.time() - held.get("fresh_at", 0) > STALE_S:
                a["fl_unreachable"] = True   # their home hasn't been heard of for a while: this is where they were
        if pin:
            a.update(latitude=pin["lat"], longitude=pin["lon"], gps_accuracy=pin.get("acc") or 0)
        if last:
            a["last_seen"] = _iso(last["tst"])
            if last.get("batt") is not None:
                a["battery_level"] = last["batt"]
            if last.get("vel") is not None:
                a["speed_mph"] = round(max(0.0, last["vel"]) * KMH_TO_MPH, 1)
                a["speed"] = round(max(0.0, last["vel"]) / 3.6, 2)
            if last.get("cog") is not None:
                a["heading"] = last["cog"]
        for key in ("quiet", "charging", "drive_home_miles", "drive_home_minutes"):
            if snap.get(key) is not None:
                a[key] = snap[key]
        if snap.get("since"):
            a["since"] = _iso(snap["since"])
        changed = _iso(p.get("changed") or (last or {}).get("tst") or p.get("at"))
        return {
            "entity_id": f"device_tracker.{DOMAIN}_{pid}", "state": (snap.get("place") or "not_home") if pin else "unknown",
            "attributes": a, "last_changed": changed, "last_updated": _iso((last or {}).get("tst") or p.get("at")),
        }

    # ---------- changes from the card ----------
    async def async_create(self, user: User, name: str, mid: str | None = None, nobody: bool = False) -> str:
        """A new clan. Whoever makes it is in it, unless an admin picked someone else or, on purpose, nobody yet."""
        name = clan_wire.clean_name(name)
        if not name:
            raise Refused("name")
        if len(self.clans) >= MAX_CLANS:
            raise Refused("too_many")
        if nobody and not self._admin(user):
            raise Refused("not_allowed")
        if mid is None and not nobody:
            own = self._own(user)
            mid = own[0] if own else None
        if mid is not None:
            self._check_pick(user, mid)  # before the clan exists: a refusal leaves no empty clan behind
        cid = secrets.token_hex(8)
        self.clans[cid] = {"name": name, "by": user.id, "at": int(time.time()), "people": {}, "links": {}, "invites": {},
                           "homes": {}}
        if mid is not None:
            self.clans[cid]["people"][mid] = self._entry(user, mid)
        await self.fl.async_save()
        return cid

    def _get(self, cid: str) -> dict[str, Any]:
        if cid not in self.clans:
            raise Refused("not_found")
        return self.clans[cid]

    def _check_pick(self, user: User, mid: str, others: bool = False) -> None:
        """Whom this login may put in a clan: an admin anyone, an adult also others in the home when adding them to a clan
        (others=True), everyone else only themselves."""
        if mid not in self.fl.members:
            raise Refused("not_found")
        if self._admin(user) or mid in self._own(user):
            return
        if others and self._adult(user):
            return
        raise Refused("not_allowed")

    def _adult(self, user: User | None) -> bool:
        """An Adult (no admin): their own person's role."""
        own = self._own(user)
        return bool(own) and all(access.role_of(self.fl, mid, user) == "adult" for mid in own)

    def _entry(self, user: User, mid: str, by_link: bool = False) -> dict[str, Any]:
        """Their place in the clan. A kid waits for an admin's OK unless an admin put them in; anyone who joins another
        home's clan with a link waits too, unless an admin did it."""
        admin = self._admin(user)
        ok = admin or not (self.fl.is_kid(mid) or by_link)
        return {"ok": bool(ok), "by": user.id, "at": int(time.time())}

    def _manage(self, user: User, c: dict[str, Any]) -> None:
        """Changing the clan itself (its name): an admin, or whoever started it here."""
        if not (self._admin(user) or self._started(user, c)):
            raise Refused("not_allowed")

    async def async_rename(self, user: User, cid: str, name: str) -> None:
        c = self._get(cid)
        self._manage(user, c)
        if not (name := clan_wire.clean_name(name)):
            raise Refused("name")
        c["name"] = name
        c["named_at"] = time.time()
        await self.fl.async_save()
        self.kick()

    async def async_add(self, user: User, cid: str, mid: str) -> None:
        c = self._get(cid)
        admin = self._admin(user)
        self._check_pick(user, mid, others=True)
        if not admin and not c["people"] and not self._started(user, c):
            raise Refused("not_allowed")  # an empty clan someone else started: only they or an admin fill it
        if not admin and mid not in self._own(user) and not self._in(user, c, shared_only=False):
            raise Refused("not_allowed")  # an adult adds others only to a clan they're in
        if mid not in c["people"]:
            self._room(c)
            c["people"][mid] = self._entry(user, mid)
        elif admin:
            c["people"][mid]["ok"] = True
        await self.fl.async_save()
        self.kick()

    async def async_approve(self, user: User, cid: str, mid: str) -> None:
        if not self._admin(user):
            raise Refused("not_allowed")
        c = self._get(cid)
        if mid not in c["people"]:
            raise Refused("not_found")
        c["people"][mid]["ok"] = True
        await self.fl.async_save()
        self.kick()

    async def async_remove(self, user: User, cid: str, mid: str) -> None:
        """Take one of our people out. Other homes drop them (and their history) when our next list comes."""
        c = self._get(cid)
        if not (self._admin(user) or mid in self._own(user)):
            raise Refused("not_allowed")
        async with self._lock(cid):
            c["people"].pop(mid, None)
            if self._starter_left(c, mid):
                await self._leave(cid, c)  # whoever started it left: the whole clan closes
            else:
                await self._leave_if_empty(cid, c)
        await self.fl.async_save()
        self.kick()

    def _starter_left(self, c: dict[str, Any], mid: str) -> bool:
        """The person who started the clan here is the one who left (their own person, by the login that started it)."""
        if c.get("joined") or not c.get("by"):
            return False
        from .checkin import owner_user_id  # noqa: PLC0415

        return owner_user_id(self.fl, mid) == c["by"]

    async def _leave_if_empty(self, cid: str, c: dict[str, Any]) -> None:
        """Nobody here is in a clan with other homes any more: this home leaves it, so they stop sending."""
        if not c["people"] and c["links"]:
            await self._leave(cid, c)

    async def _leave(self, cid: str, c: dict[str, Any]) -> None:
        """This home is out of the clan. Every link is told, with a signed last list saying so, which the other homes pass
        on: a home that hears of us the long way round knows we left and doesn't take an older list for news."""
        last = self._my_doc(cid, c, left=True)
        for lid in list(c["links"]):
            await self._end_link(cid, lid, left=last)
        for hook in list(c.get("invites", {})):
            c["invites"].pop(hook)
            await self._drop_hook(hook)
        await self._drop_people(lambda p: p["clan"] == cid)
        self.clans.pop(cid, None)

    async def async_remove_remote(self, user: User, pid: str) -> None:
        """Stop seeing someone from another home: an admin, or anyone in that clan, can end the link they come through."""
        p = self.people.get(pid)
        if not p or not p.get("link"):
            raise Refused("not_found")
        await self.async_end_link(user, p["clan"], p["link"])

    async def async_end_link(self, user: User | None, cid: str, lid: str, tell: bool = True) -> None:
        c = self._get(cid)
        if user is not None and not self._can_unlink(user, c, lid):
            raise Refused("not_allowed")
        async with self._lock(cid):
            await self._end_link(cid, lid, tell)

    async def _end_link(self, cid: str, lid: str, tell: bool = True, left: dict[str, Any] | None = None) -> None:
        """With the clan's lock held. Homes only that link brought go, with their people and history."""
        c = self.clans.get(cid)
        link = c and c["links"].pop(lid, None)
        if not link:
            return
        await self._drop_hook(link["hook"])
        for h in c["homes"].values():
            if lid in h.get("via", []):
                h["via"].remove(lid)
        await self._forget(cid, c)
        await self.fl.async_save()
        if tell:
            self.hass.async_create_task(self._post(link, {"t": "bye", **({"left": left} if left else {})}, quiet=True))
        self.kick()  # the other links of this clan stop hearing of the homes that went

    async def async_delete(self, user: User, cid: str) -> None:
        c = self._get(cid)
        if not (self._admin(user) or self._started(user, c)):
            raise Refused("not_allowed")
        async with self._lock(cid):
            if cid in self.clans:
                await self._leave(cid, c)
            self.clans.pop(cid, None)
        await self.fl.async_save()

    async def async_member_removed(self, mid: str) -> None:
        """Someone was taken out of Clan Radar: out of every clan too."""
        changed = False
        for cid, c in list(self.clans.items()):
            async with self._lock(cid):
                starter = self._starter_left(c, mid)
                if c["people"].pop(mid, None) is not None:
                    changed = True
                    if starter:
                        await self._leave(cid, c)
                    else:
                        await self._leave_if_empty(cid, c)
        self.fl.data.get("clan_rids", {}).pop(mid, None)
        if changed:
            await self.fl.async_save()
            self.kick()

    async def _forget(self, cid: str, c: dict[str, Any]) -> None:
        """Drop homes no link lists any more, or not heard of for a week, with their people; say which link each comes by."""
        now = time.time()
        homes, gone = c["homes"], c.setdefault("gone", {})
        for hid, h in list(homes.items()):
            if now - h.get("fresh_at", 0) > FORGET_S or (not h.get("via") and not h.get("left")):
                homes.pop(hid)
                if not h.get("left"):
                    # A copy of its list may still be going round the other homes: only a newer one brings it back.
                    gone[hid] = {"ver": h["ver"], "at": now}
        for hid in [hid for hid, g in gone.items() if now - g["at"] > FORGET_S]:
            gone.pop(hid)
        live = {hid for hid, h in homes.items() if not h.get("left")}
        await self._drop_people(lambda p: p["clan"] == cid and p.get("home") not in live)
        for p in self.people.values():
            if p["clan"] == cid and p["home"] in homes:
                p["link"] = self._route(c, p["home"])

    @staticmethod
    def _new_way(c: dict[str, Any]) -> None:
        """A new link in the clan: homes dropped before may really be reachable again, with lists that haven't changed. Forget
        which were dropped, and sign our own list again now, so the homes that dropped us take it as new."""
        c["gone"] = {}
        c.setdefault("me", {})["at"] = 0
        c["me"].pop("hash", None)

    @staticmethod
    def _route(c: dict[str, Any], hid: str) -> str | None:
        """The link a home's list comes by: straight from that home when we're linked to it, otherwise the first that names it."""
        via = (c["homes"].get(hid) or {}).get("via", [])
        direct = [lid for lid in via if c["links"].get(lid, {}).get("home") == hid]
        return (direct or via or [None])[0]

    async def _drop_people(self, which) -> None:
        for pid in [pid for pid, p in self.people.items() if which(p)]:
            # While the last delete was waiting, a sync or a delete of the clan may have dropped this one already.
            if self.people.pop(pid, None) is not None:
                await self.hass.async_add_executor_job(self.fl.db.delete_member, pid)

    # ---------- inviting another home ----------
    def _can_invite(self, user: User | None, c: dict[str, Any]) -> bool:
        """Another home sees everyone the clan shares: only an admin brings one in."""
        return self._admin(user)

    def _can_unlink(self, user: User | None, c: dict[str, Any], lid: str | None = None) -> bool:
        """Removing a home removes it for everyone here: an admin, or whoever started the clan here."""
        return self._admin(user) or self._started(user, c)

    async def async_invite(self, user: User, cid: str) -> dict[str, Any]:
        c = self._get(cid)
        if not self._can_invite(user, c):
            raise Refused("not_allowed")
        if len(c["links"]) >= MAX_LINKS:
            raise Refused("too_many")
        hook, secret = clan_wire.new_hook_id(), clan_wire.new_secret()
        url = await self.fl.async_public_url(hook)
        expires = int(time.time() + INVITE_HOURS * 3600)
        inv = {"secret": secret, "expires": expires, "by": user.id, "link": clan_wire.invite_link(url, secret)}
        c.setdefault("invites", {})[hook] = inv
        self._register_invite(hook)
        await self.fl.async_save()
        return {"link": inv["link"], "expires": expires}

    async def async_cancel_invites(self, user: User, cid: str) -> None:
        c = self._get(cid)
        if not self._admin(user):
            raise Refused("not_allowed")
        for hook in list(c.get("invites", {})):
            c["invites"].pop(hook)
            await self._drop_hook(hook)
        await self.fl.async_save()

    async def _handle_invite(self, hass: HomeAssistant, hook: str, request: web.Request) -> web.Response:
        found = next(((cid, c) for cid, c in self.clans.items() if hook in c.get("invites", {})), None)
        inv = found and found[1]["invites"][hook]
        if request.method != "POST":
            # Opened in a browser: say what to do with it. The key after # never reaches us, so nothing is used up.
            from .i18n import from_accept_language  # noqa: PLC0415

            lang = from_accept_language(request.headers.get("Accept-Language"))
            return web.Response(text=self._invite_page(bool(inv and inv["expires"] > time.time()), lang),
                                content_type="text/html", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
        if not inv or inv["expires"] <= time.time():
            return web.json_response({"error": "expired"}, status=410)
        cid, c = found
        try:
            body = await request.json()
            hello = clan_wire.unseal(inv["secret"], body.get("d"))
        except Exception:  # noqa: BLE001 - not from someone with the link
            return web.json_response({"error": "bad"}, status=400)
        if hello.get("t") == "hello" and (hello.get("v") != clan_wire.WIRE or clan_wire.level_of(hello) < clan_wire.MIN_LEVEL):
            # The invite stays: they can update and try again.
            return web.json_response({"error": "update_needed", "min": clan_wire.LEVEL_FROM[clan_wire.MIN_LEVEL]}, status=426)
        url, key, their_home = hello.get("url"), hello.get("key"), hello.get("home")
        if hello.get("t") != "hello" or not isinstance(their_home, str) or not clan_wire.HOME_RE.fullmatch(their_home) or not isinstance(url, str) or not url.startswith(("https://", "http://")) or len(url) > 500 \
                or not isinstance(key, str) or len(key) != 32 or not key.isalnum():
            return web.json_response({"error": "bad"}, status=400)
        # One use: whoever opened it first is in, and the link is gone.
        c["invites"].pop(hook)
        webhook.async_unregister(self.hass, hook)
        lid, my_hook = secrets.token_hex(8), clan_wire.new_hook_id()
        link = {"hook": my_hook, "url": url, "key": key, "at": int(time.time()), "by": inv["by"], "seq_out": 0, "seq_in": 0,
                "home": their_home, "sent": {}, "sent_ver": {}, "next": 0, "fail": 0,
                "lv": clan_wire.level_of(hello), "app": clan_wire.app_of(hello)}
        c["links"][lid] = link
        self._new_way(c)
        self._register_link(lid, link)
        my_url = await self.fl.async_public_url(my_hook)
        await self.fl.async_save()
        self.hass.async_create_task(self.fl._delete_cloudhook(hook))  # noqa: SLF001
        self.kick()
        return web.json_response({"d": clan_wire.seal(inv["secret"], {
            "t": "welcome", **self._hi(), "home": self.home["id"], "cid": cid, "name": c["name"], "url": my_url})})

    def _hi(self) -> dict[str, Any]:
        """What hello, welcome and every sync say about this home's version."""
        return {"v": clan_wire.WIRE, "lv": clan_wire.LEVEL, "app": self.app}

    def _invite_page(self, valid: bool, lang: str) -> str:
        from .i18n import tr  # noqa: PLC0415

        text = html.escape(tr(INVITE_PAGE if valid else INVITE_GONE, lang))
        return ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                "<title>Clan Radar</title><body style='font-family:system-ui;background:#07101d;color:#e8f1ff;max-width:520px;"
                f"margin:40px auto;padding:0 18px;line-height:1.5'><h2 style='color:#22d3ee'>Clan Radar</h2><p>{text}</p></body>")

    async def async_join(self, user: User, text: str, mid: str | None) -> str:
        """Join a clan in another home with the link someone sent. Returns the clan's id here."""
        try:
            url, secret = clan_wire.parse_invite_link(text)
        except ValueError as err:
            raise Refused("not_a_clan_link") from err
        if mid is None:
            own = self._own(user)
            if not own:
                raise Refused("no_phone")
            mid = own[0]
        self._check_pick(user, mid)
        if any(inv["link"].split("#")[0] == url for c in self.clans.values() for inv in c.get("invites", {}).values()):
            raise Refused("own_link")  # a link from this home: add people here instead
        key, my_hook = clan_wire.new_secret(), clan_wire.new_hook_id()
        my_url = await self.fl.async_public_url(my_hook)
        try:
            async with async_get_clientsession(self.hass).post(
                url, json={"d": clan_wire.seal(secret, {"t": "hello", **self._hi(), "home": self.home["id"], "url": my_url, "key": key})},
                timeout=aiohttp.ClientTimeout(total=25),
            ) as r:
                if r.status == 410:
                    raise Refused("link_used")
                if r.status == 426:
                    raise Refused("update_needed")
                if r.status != 200:
                    raise Refused("link_used" if r.status in (400, 404) else "unreachable")
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    body = None
                # Home Assistant answers a webhook that's gone with an empty 200: the invite was used or cancelled.
                if not isinstance(body, dict) or "d" not in body:
                    raise Refused("link_used")
                welcome = clan_wire.unseal(secret, body["d"])
        except Refused:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, AttributeError) as err:
            _LOGGER.debug("Clan link didn't work: %s", err)
            raise Refused("unreachable") from err
        cid, name, their_url = welcome.get("cid"), clan_wire.clean_name(welcome.get("name")), welcome.get("url")
        if welcome.get("t") != "welcome" or not isinstance(cid, str) or not (len(cid) == 16 and cid.isalnum()) \
                or not name or not isinstance(their_url, str) or not their_url.startswith(("https://", "http://")):
            raise Refused("unreachable")
        their_home = welcome.get("home")
        if welcome.get("v") != clan_wire.WIRE or clan_wire.level_of(welcome) < clan_wire.MIN_LEVEL \
                or not isinstance(their_home, str) or not clan_wire.HOME_RE.fullmatch(their_home):
            # Their home has made the link already: tell it to drop it.
            await self._post({"url": their_url, "key": key, "seq_out": 0}, {"t": "bye"}, quiet=True)
            raise Refused("update_needed")
        if their_home == self.home["id"]:
            await self._post({"url": their_url, "key": key, "seq_out": 0}, {"t": "bye"}, quiet=True)
            raise Refused("own_link")
        # Already in this clan (through another home, or cut off from it): join it again, keeping who's in it here. Each
        # home's list is signed and numbered, so a second way round brings nobody twice.
        c = self.clans.get(cid)
        if c is None:
            if len(self.clans) >= MAX_CLANS:
                await self._post({"url": their_url, "key": key, "seq_out": 0}, {"t": "bye"}, quiet=True)
                raise Refused("too_many")
            c = self.clans[cid] = {"name": name, "by": user.id, "at": int(time.time()), "people": {}, "links": {}, "invites": {},
                                   "homes": {}, "joined": True}
        async with self._lock(cid):
            if mid not in c["people"]:
                if len(c["people"]) >= clan_wire.MAX_PEOPLE:
                    await self._post({"url": their_url, "key": key, "seq_out": 0}, {"t": "bye"}, quiet=True)
                    raise Refused("too_many_people")
                c["people"][mid] = self._entry(user, mid, by_link=True)
            lid = secrets.token_hex(8)
            link = {"hook": my_hook, "url": their_url, "key": key, "at": int(time.time()), "by": user.id, "seq_out": 0,
                    "seq_in": 0, "home": their_home, "sent": {}, "sent_ver": {}, "next": 0, "fail": 0,
                    "lv": clan_wire.level_of(welcome), "app": clan_wire.app_of(welcome)}
            c["links"][lid] = link
            self._new_way(c)
            self._register_link(lid, link)
        await self.fl.async_save()
        self.kick()
        return cid

    # ---------- messages from the other home ----------
    async def _handle_link(self, hass: HomeAssistant, hook: str, request: web.Request) -> web.Response:
        found = next(((cid, c, lid, link) for cid, c, lid, link in self._links() if link["hook"] == hook), None)
        if not found:
            return web.json_response({"error": "gone"}, status=410)
        cid, c, lid, link = found
        try:
            body = await request.json()
            msg = clan_wire.unseal(link["key"], body.get("d"))
        except Exception:  # noqa: BLE001
            return web.json_response({"error": "bad"}, status=400)
        seq = msg.get("seq")
        need: list[str] = []
        async with self._lock(cid):
            if lid not in c["links"]:
                return web.json_response({"error": "gone"}, status=410)
            if not isinstance(seq, int) or isinstance(seq, bool) or seq <= link.get("seq_in", 0):
                return web.json_response({"ok": True, "l": ACK})  # an old or repeated message: already have it
            link["seq_in"] = seq
            link["heard_at"] = time.time()
            if link.get("fail"):
                # They're back after we couldn't reach them: send what's waiting now, not after the next wait.
                link["fail"], link["next"] = 0, 0
                self.kick()
            if msg.get("t") == "bye":
                # A home leaving says so in a signed last list, which goes on to the homes that hear of it through us.
                last = clan_wire.check_home(msg.get("left"), cid)
                if last and last["left"] and last["home"] == link.get("home"):
                    await self._take_home(cid, c, last, msg["left"])
                await self._end_link(cid, lid, tell=False)
                return web.json_response({"ok": True, "l": ACK})
            if msg.get("t") == "sync" and msg.get("v") == clan_wire.WIRE:
                if clan_wire.app_of(msg) != link.get("app"):
                    # Their home was updated: tell them ours now, not at the next heartbeat, so a pause there lifts.
                    link.pop("roster", None)
                    self.kick()
                link["lv"], link["app"] = clan_wire.level_of(msg), clan_wire.app_of(msg)
                if link["lv"] < clan_wire.MIN_LEVEL:
                    # Too old for the rules here: sharing pauses both ways, the link and everything else stay.
                    link["paused"] = True
                else:
                    if link.pop("paused", None):
                        link["sent_ver"] = {}   # updated: everything goes again, under a new version of our list
                        self._new_way(c)
                    need = await self._take_sync(cid, c, lid, msg)
        return web.json_response({"ok": True, "l": ACK, **({"need": need} if need else {})})

    async def _take_sync(self, cid: str, c: dict[str, Any], lid: str, msg: dict[str, Any]) -> list[str]:
        """With the clan's lock held. Returns the homes they only named whose list we don't have: they send it in full."""
        name, named_at = clan_wire.clean_name(msg.get("name")), msg.get("named_at")
        if name and name != c["name"] and isinstance(named_at, (int, float)) and named_at > c.get("named_at", 0):
            c["name"], c["named_at"] = name, named_at
        listed = msg.get("homes")
        if not isinstance(listed, list):
            return []
        now = time.time()
        me, homes = self.home["id"], c["homes"]
        named: set[str] = set()
        need: list[str] = []
        changed = False
        for raw in listed[: MAX_HOMES + 1]:
            if isinstance(raw, dict) and "sig" not in raw:
                # Only named, with the version: unchanged since they last sent it to us.
                hid, ver = raw.get("home"), raw.get("ver")
                if not isinstance(hid, str) or hid == me or not clan_wire._int(ver):  # noqa: SLF001
                    continue
                if hid in homes:
                    named.add(hid)
                if hid not in homes or homes[hid]["ver"] < ver:
                    if clan_wire.HOME_RE.fullmatch(hid):
                        need.append(hid)
                continue
            doc = clan_wire.check_home(raw, cid, now)
            if not doc or doc["home"] == me:
                continue   # not signed by the home it names, or our own list come back round
            if doc["ver"] <= c.get("gone", {}).get(doc["home"], {}).get("ver", 0):
                continue   # dropped, and this is an old copy still going round: it doesn't bring the home back
            named.add(doc["home"])
            c.get("gone", {}).pop(doc["home"], None)
            held = homes.get(doc["home"])
            if held and doc["ver"] <= held["ver"]:
                continue   # the same list, or an older one, the long way round
            if not held and sum(1 for h in homes.values() if not h.get("left")) >= MAX_HOMES:
                continue   # homes that left are kept a while so an old copy can't bring them back, but don't take a place
            await self._take_home(cid, c, doc, raw)
            changed = True
        for hid, h in homes.items():
            via = set(h.get("via", []))
            if hid in named and not h.get("left"):
                via.add(lid)
            else:
                via.discard(lid)
            if sorted(via) != h.get("via"):
                h["via"] = sorted(via)
                changed = True
        await self._take_points(cid, homes, msg.get("points"), now)
        before = len(self.people)
        await self._forget(cid, c)
        if changed or len(self.people) != before:
            await self.fl.async_save()
        else:
            self._save_later()  # where people are changes every few seconds: no need to write the file each time
        return need

    async def _take_home(self, cid: str, c: dict[str, Any], doc: dict[str, Any], raw: dict[str, Any]) -> None:
        """A newer list from one home: its people now, as it signed them. Whoever it no longer lists is gone, history too."""
        hid, now = doc["home"], time.time()
        held = c["homes"].get(hid) or {}
        c["homes"][hid] = {"doc": raw, "ver": doc["ver"], "label": doc["label"], "left": doc["left"], "fresh_at": now,
                           "via": [] if doc["left"] else held.get("via", [])}
        keep: set[str] = set()
        for person in [] if doc["left"] else doc["people"]:
            pid = person_id(cid, hid, person["rid"])
            keep.add(pid)
            p = self.people.setdefault(pid, {"clan": cid, "home": hid, "rid": person["rid"], "at": int(now)})
            p["name"], p["kid"] = person["name"], person["kid"]
            snap = person["snap"]
            if snap.get("place") != (p.get("snap") or {}).get("place"):
                p["changed"] = now
            p["snap"] = snap
            last = person.get("last")
            if last and last["tst"] >= (p.get("last") or {}).get("tst", 0):
                p["last"] = last
        await self._drop_people(lambda p: p["clan"] == cid and p.get("home") == hid and p_id(p) not in keep)

    async def _take_points(self, cid: str, homes: dict[str, Any], entries: object, now: float) -> None:
        """History for people their home lists. Not signed: a home in between could change it, but not who's in the clan."""
        if not isinstance(entries, list):
            return
        budget = POINTS_PER_SEND
        for e in entries:
            if budget <= 0 or not isinstance(e, dict):
                break
            hid, rid = e.get("home"), e.get("rid")
            if not isinstance(hid, str) or not isinstance(rid, str) or hid not in homes or homes[hid].get("left"):
                continue
            pid = person_id(cid, hid, rid)
            p = self.people.get(pid)
            raw = e.get("points")
            if not p or not isinstance(raw, list):
                continue
            pts = [q for q in (clan_wire.clean_point(x, now) for x in raw[:budget]) if q]
            budget -= len(pts)
            if pts:
                # Their newest reading first, then the history: the map can ask in between, and must never see them
                # without a battery or a last-seen time.
                newest = max(pts, key=lambda q: q["tst"])
                if newest["tst"] >= (p.get("last") or {}).get("tst", 0):
                    p["last"] = newest
                await self.hass.async_add_executor_job(self.fl.db.add_many, pid, [{**q, "received": int(now)} for q in pts])

    # ---------- sending ----------
    async def _tick(self, _now: Any = None) -> None:
        now = time.time()
        for cid, c, lid, link in list(self._links()):
            if lid in self._busy or link.get("next", 0) > now:
                continue
            self._busy.add(lid)
            self.hass.async_create_task(self._send_one(cid, c, lid, link), eager_start=False)

    def _my_doc(self, cid: str, c: dict[str, Any], left: bool = False) -> dict[str, Any]:
        """Our own list for this clan, signed. A new version when anything in it changes, and at least every HEARTBEAT_S,
        so the other homes know we're still here. Versions are seconds (or one more than the last), so a home that left
        and joined again still counts up."""
        h, now = self.home, time.time()
        people = []
        for mid in [] if left else self._shared(c):
            last = self.fl.last.get(mid)
            people.append({"rid": self._rid_of(mid), "name": self._name(mid), "kid": self._kid(mid), "snap": self._snap(mid),
                           "last": clan_wire.clean_point(last, now) if isinstance(last, dict) else None})
        body = {"home": h["id"], "pub": h["pub"], "cid": cid, "label": self.home_label(),
                "left": left, "people": people}
        mine = c.setdefault("me", {})
        digest = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
        if left or digest != mine.get("hash") or now - mine.get("at", 0) >= HEARTBEAT_S:
            ver = max(mine.get("ver", 0) + 1, int(now))
            mine.update(ver=ver, hash=digest, at=now, doc=clan_wire.sign_home(h["seed"], {**body, "ver": ver}))
        return mine["doc"]

    def _outgoing(self, cid: str, c: dict[str, Any], peer: str | None, now: float) -> list[tuple[str, str, str]]:
        """(who, home, rid) for everyone whose history this link should get: our shared people, and people of the clan's
        other homes we hear of, except the home at the other end of the link (it has its own)."""
        me = self.home["id"]
        out = [(mid, me, self._rid_of(mid)) for mid in self._shared(c)]
        for pid, p in self.people.items():
            h = c["homes"].get(p.get("home")) if p["clan"] == cid else None
            if h and p["home"] != peer and not h.get("left") and now - h.get("fresh_at", 0) <= STALE_S:
                out.append((pid, p["home"], p["rid"]))
        return out

    def _snap(self, mid: str) -> dict[str, Any]:
        fl = self.fl
        info = fl.member_info(mid)
        st = self.hass.states.get(access.tracker_id(fl, mid))
        place = st.state if st and st.state not in ("unknown", "unavailable") else "not_home"
        dh = fl.drive.get(mid) or {}
        return {
            "status": info.get("status"), "motion": info.get("motion"), "quiet": info.get("quiet"), "since": info.get("since"),
            "place": place, "charging": fl.battery(mid)[1] if mid in fl.last else None,
            "drive_home_miles": dh.get("miles"), "drive_home_minutes": dh.get("minutes"), "pin": fl.pin(mid),
        }

    async def _send_one(self, cid: str, c: dict[str, Any], lid: str, link: dict[str, Any]) -> None:
        try:
            if link.get("paused"):
                return  # their home is too old for the rules here: nothing goes until it updates
            now = time.time()
            peer = link.get("home")
            sent_ver = link.setdefault("sent_ver", {})
            for hid in link.pop("need", None) or []:
                sent_ver.pop(hid, None)
            # Every home's list we hold goes on (not theirs back to them, nor one not heard of for a while), in full only
            # when this link hasn't had that version yet. The other side drops a home nobody names any more.
            docs = [self._my_doc(cid, c)]
            # Nor one we hear of by this link: named back, each side would keep it alive for the other after it's gone.
            docs += [h["doc"] for hid, h in c["homes"].items()
                     if hid != peer and (h.get("left") or (now - h.get("fresh_at", 0) <= STALE_S and self._route(c, hid) != lid))]
            out = [{"home": d["home"], "ver": d["ver"]} if sent_ver.get(d["home"]) == d["ver"] else d for d in docs]
            # A home not heard of for a while is still named (its version only, never its list again): without that, a home
            # further away dropped it, and its history, half an hour after it went quiet, not after FORGET_S.
            quiet = [{"home": hid, "ver": h["ver"]} for hid, h in c["homes"].items()
                     if hid != peer and not h.get("left") and now - h.get("fresh_at", 0) > STALE_S and self._route(c, hid) != lid]
            out += quiet
            changed = any("sig" in d for d in out)
            points, sent_to = [], {}
            budget = POINTS_PER_SEND
            for who, hid, rid in self._outgoing(cid, c, peer, now):
                since = link["sent"].get(who)
                if since is None:
                    # Someone new to this link: where they are now (with their battery), then everything from here on.
                    # Their history from before stays home.
                    newest = (self.fl.last.get(who) if who in self.fl.members else (self.people.get(who) or {}).get("last")) or {}
                    since = min(link["at"], newest.get("tst", link["at"]) - 1)
                if budget <= 0:
                    break
                rows = await self.hass.async_add_executor_job(self.fl.db.track, who, int(since) + 1, int(now) + 60, budget)
                pts = [dict(zip(DB_FIELDS, r)) for r in rows]
                budget -= len(pts)
                if pts:
                    points.append({"home": hid, "rid": rid, "points": [{k: q[k] for k in clan_wire.POINT_FIELDS} for q in pts]})
                    sent_to[who] = pts[-1]["tst"]
                    changed = True
            roster = repr(sorted((d["home"], d["ver"]) for d in docs + quiet)) + c["name"]
            if not changed and roster == link.get("roster") and now - link.get("ok_at", 0) < HEARTBEAT_S:
                return
            ok = await self._post(link, {"t": "sync", **self._hi(), "home": self.home["id"], "name": c["name"],
                                         "named_at": c.get("named_at", c.get("at", 0)), "homes": out, "points": points})
            if lid not in c["links"]:
                return
            if ok:
                # Only someone whose points went out counts as sent. Otherwise their newest point, still being saved when
                # this went, would be skipped for good.
                now_in = {who for who, _h, _r in self._outgoing(cid, c, peer, now)}
                link["sent"] = {who: sent_to.get(who, link["sent"].get(who)) for who in now_in if who in sent_to or who in link["sent"]}
                link["sent_ver"] = {d["home"]: d["ver"] for d in docs}
                link["roster"] = roster
                link["fail"], link["next"], link["ok_at"] = 0, 0, now
                if budget <= 0:
                    self.kick()  # more history waiting
            else:
                link["fail"] = link.get("fail", 0) + 1
                link["next"] = now + min(BACKOFF_MAX_S, 10 * 2 ** min(link["fail"], 7))
            self._save_later()
        except Exception:  # noqa: BLE001 - one home's trouble never stops the others
            _LOGGER.exception("Clan link %s: sending failed", lid)
            link["next"] = time.time() + 60
        finally:
            self._busy.discard(lid)

    def _name(self, who: str) -> str:
        return self.fl.members[who]["name"] if who in self.fl.members else self.people[who]["name"]

    def _kid(self, who: str) -> bool:
        return self.fl.is_kid(who) if who in self.fl.members else bool(self.people[who].get("kid"))

    async def _post(self, link: dict[str, Any], msg: dict[str, Any], quiet: bool = False) -> bool:
        link["seq_out"] = link.get("seq_out", 0) + 1
        try:
            body = {"d": clan_wire.seal(link["key"], {**msg, "seq": link["seq_out"]})}
            async with async_get_clientsession(self.hass).post(link["url"], json=body, timeout=aiohttp.ClientTimeout(total=30)) as r:
                if r.status == 410 and msg.get("t") != "bye":
                    # The other home ended it (or deleted the clan): end it here too.
                    for cid, c, lid, other in list(self._links()):
                        if other is link:
                            await self.async_end_link(None, cid, lid, tell=False)
                    return False
                if r.status != 200:
                    return False
                # Only our own answer counts. A Home Assistant still starting (or one that no longer has this link)
                # answers every webhook with an empty 200, and what was sent would be lost without anyone knowing.
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    return False
                ok = isinstance(body, dict) and body.get("ok") is True and body.get("l") == ACK
                if ok and isinstance(body.get("need"), list):
                    link["need"] = [h for h in body["need"][:MAX_HOMES + 1] if isinstance(h, str)]
                return ok
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            if not quiet:
                _LOGGER.debug("Clan link not reached: %s", err)
            return False


def p_id(p: dict[str, Any]) -> str:
    return person_id(p["clan"], p["home"], p["rid"])
