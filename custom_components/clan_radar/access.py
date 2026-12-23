"""Who can see what: per-login permissions that only an admin can change.

Admins always see everything. For every other Home Assistant login an admin can choose:
  - see:     "all", or a list of the people they can see on the map (person.* or a Clan Radar tracker)
  - history: "all" (trips of everyone they can see), "own" (only their own trips) or "none"
  - live:    whether tapping someone turns on live, high-accuracy tracking on that person's phone
  - other_homes: whether "all" trips also covers people from another home in the login's clans (clans.py).
             Off until an admin ticks it, also for logins that could already see everyone's trips here.

A login always sees itself. These rules are checked here, in Home Assistant, for every
Clan Radar request, not just hidden in the card.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from homeassistant.auth.models import User
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN

if TYPE_CHECKING:
    from .hub import ClanRadar

HISTORY_CHOICES = ("all", "own", "none")

# Everyone who already had a login when permissions arrived keeps doing what they could before.
FULL: dict[str, Any] = {"see": "all", "history": "all", "live": True, "other_homes": False}
ADMIN: dict[str, Any] = {**FULL, "other_homes": True}
# A person's login added after that starts here until an admin opens Permissions and allows more.
NEW_LOGIN: dict[str, Any] = {"see": "all", "history": "own", "live": False, "other_homes": False}
# A login with no phone of its own (a wall display, a kitchen tablet) is a family screen: it sees
# everything by default, like an admin would, but can't change anything. An admin can still limit it.
DISPLAY = FULL


def clean(perms: dict[str, Any] | None) -> dict[str, Any]:
    """Fill gaps and drop anything unexpected from a stored or submitted permission set."""
    p = dict(NEW_LOGIN)
    if not perms:
        return p
    see = perms.get("see", p["see"])
    if see == "all":
        p["see"] = "all"
    elif isinstance(see, list):
        p["see"] = sorted({str(x) for x in see if isinstance(x, str) and x})
    if perms.get("history") in HISTORY_CHOICES:
        p["history"] = perms["history"]
    if "live" in perms:
        p["live"] = bool(perms["live"])
    # Part of "all": it never outlives an admin turning a login's trips down.
    p["other_homes"] = p["history"] == "all" and bool(perms.get("other_homes"))
    return p


async def async_grandfather(fl: ClanRadar) -> None:
    """First start with permissions: every existing non-admin login keeps full access."""
    access: dict[str, Any] = fl.data.setdefault("access", {})
    for user in await fl.hass.auth.async_get_users():
        if user.system_generated or not user.is_active or user.is_admin:
            continue
        access.setdefault(user.id, dict(FULL))


def has_phone(fl: ClanRadar, user: User) -> bool:
    """True if this login belongs to a person with a phone: a tracker on their Home Assistant person, or someone in
    Clan Radar linked to that person. The link alone counts: the tracker can't always be put on the person (one set up
    in Home Assistant's files), and without it their login passed for a family screen that sees everyone's trips."""
    linked = {m.get("person") for m in fl.members.values()}
    for st in fl.hass.states.async_all("person"):
        if st.attributes.get("user_id") == user.id and (st.attributes.get("device_trackers") or st.entity_id in linked):
            return True
    return False


# Each person in the home is an Admin, an Adult (no admin) or a Kid, set by an admin in their profile. It decides what
# their login may do in all of Clan Radar; Home Assistant's own admin setting only gives the starting role.
ROLES = ("admin", "adult", "kid")


def role_of(fl: ClanRadar, mid: str, owner: User | None = None) -> str:
    """Their role: the one an admin set, or until then what they were before roles: a kid is a Kid, someone whose login
    is a Home Assistant administrator is an Admin (pass that login as owner), everyone else an Adult."""
    m = fl.members.get(mid) or {}
    if m.get("role") in ROLES:
        return m["role"]
    if fl.kid_marked(mid):
        return "kid"
    return "admin" if owner is not None and owner.is_admin else "adult"


def is_admin(fl: ClanRadar | None, user: User | None) -> bool:
    """A Clan Radar admin: their person's role is Admin. A login with no person in Clan Radar (a wall display, or an
    owner who isn't tracked) goes by Home Assistant's own admin setting."""
    if user is None or not user.is_active:
        return False
    if fl is None or user.system_generated:
        return user.is_admin
    from .checkin import owned_members  # noqa: PLC0415 - checkin imports this module

    own = owned_members(fl, user)
    if own:
        return any(role_of(fl, mid, user) == "admin" for mid in own)
    return user.is_admin


def perms_for(fl: ClanRadar, user: User | None) -> dict[str, Any]:
    if user is None or is_admin(fl, user):
        return dict(ADMIN)
    stored = fl.data.get("access", {}).get(user.id)
    if stored is None:
        return dict(NEW_LOGIN) if has_phone(fl, user) else dict(DISPLAY)
    return clean(stored)


def tracker_id(fl: ClanRadar, mid: str) -> str:
    ent = er.async_get(fl.hass).async_get_entity_id("device_tracker", DOMAIN, f"{DOMAIN}_{mid}")
    return ent or f"device_tracker.{DOMAIN}_{mid}"


def member_keys(fl: ClanRadar, mid: str) -> set[str]:
    """Every id the card might show this member under: their tracker and any person that uses it."""
    trk = tracker_id(fl, mid)
    keys = {trk}
    linked = fl.members.get(mid, {}).get("person")
    if linked:
        keys.add(linked)
    for st in fl.hass.states.async_all("person"):
        if trk in (st.attributes.get("device_trackers") or []):
            keys.add(st.entity_id)
    return keys


def is_own(fl: ClanRadar, user: User | None, mid: str) -> bool:
    if user is None:
        return False
    for key in member_keys(fl, mid):
        if key.startswith("person."):
            st = fl.hass.states.get(key)
            if st and st.attributes.get("user_id") == user.id:
                return True
    return False


def can_see(fl: ClanRadar, user: User | None, mid: str) -> bool:
    p = perms_for(fl, user)
    if p["see"] == "all" or is_own(fl, user, mid):
        return True
    return bool(member_keys(fl, mid) & set(p["see"]))


def can_history(fl: ClanRadar, user: User | None, mid: str) -> bool:
    p = perms_for(fl, user)
    if is_own(fl, user, mid):
        return p["history"] != "none"
    return p["history"] == "all" and can_see(fl, user, mid)


def can_watch(fl: ClanRadar, user: User | None, mid: str) -> bool:
    return perms_for(fl, user)["live"] and can_see(fl, user, mid)


async def async_list_logins(fl: ClanRadar) -> list[dict[str, Any]]:
    """Every login a person could use, with what it's allowed to do. For the admin's Permissions screen."""
    people: dict[str, list[str]] = {}
    for st in fl.hass.states.async_all("person"):
        uid = st.attributes.get("user_id")
        if uid:
            people.setdefault(uid, []).append(st.entity_id)
    stored = fl.data.get("access", {})
    out = []
    for user in await fl.hass.auth.async_get_users():
        if user.system_generated or not user.is_active:
            continue
        out.append({
            "id": user.id,
            "name": user.name or "",
            "admin": is_admin(fl, user),
            "persons": sorted(people.get(user.id, [])),
            "phone": has_phone(fl, user),
            "perms": perms_for(fl, user),
            "custom": user.id in stored,
        })
    return sorted(out, key=lambda u: u["name"].lower())
