"""Admin, Adult (no admin) and Kid roles (0.9.9b15), and who may do what in clans, from the permissions Jonathan set on
Dec 22, 2026. Mom's login is a Home Assistant admin, Dad's and the Kid's aren't, the Kid is marked as a kid, Grandpa
has no login."""

from __future__ import annotations

import pytest

from custom_components.clan_radar import access, clan_wire
from custom_components.clan_radar.clans import Refused

from .test_clans import KEY, Other, _call, _welcome, _ws, home  # noqa: F401 - home is the fixture

pytestmark = pytest.mark.usefixtures("home")


async def _role(ws, member, role):
    return await _call(ws, type="clan_radar/role", member=member, role=role)


async def test_everyone_starts_as_before_and_admins_set_roles(hass, hass_ws_client, home):
    fl, mom, dad, kid, _sent = home
    mws, dws = await _ws(hass, hass_ws_client, mom), await _ws(hass, hass_ws_client, dad)
    roles = (await _call(mws, type="clan_radar/roles"))["result"]["roles"]
    assert roles == {"mom": "admin", "dad": "adult", "kid": "kid", "grandpa": "adult"}
    # Only an admin sees or changes roles.
    assert (await _call(dws, type="clan_radar/roles"))["error"]["code"] == "unauthorized"
    assert (await _role(dws, "dad", "admin"))["error"]["code"] == "unauthorized"
    # Dad made an Admin: he can now do what an admin does in Clan Radar, though Home Assistant still says he isn't one.
    assert (await _role(mws, "dad", "admin"))["result"]["roles"]["dad"] == "admin"
    assert not dad.is_admin and access.is_admin(fl, dad)
    assert (await _call(dws, type="clan_radar/roles"))["success"]
    assert (await _call(dws, type="clan_radar/members"))["result"]["admin"] is True
    # Mom made an Adult: no longer an admin anywhere in Clan Radar, and she keeps seeing what she saw.
    assert (await _role(dws, "mom", "adult"))["success"]
    assert mom.is_admin and not access.is_admin(fl, mom)
    assert (await _call(mws, type="clan_radar/roles"))["error"]["code"] == "unauthorized"
    assert access.perms_for(fl, mom) == access.FULL
    r = (await _call(mws, type="clan_radar/members"))["result"]
    assert r["admin"] is False and r["role"] == "adult"
    # Kid is Kid by role now, the old mark doesn't matter; making him an Adult takes it away.
    assert (await _role(dws, "kid", "adult"))["success"] and not fl.is_kid("kid")
    assert (await _role(dws, "grandpa", "kid"))["success"] and fl.is_kid("grandpa") and fl.members["grandpa"]["kid"]


async def test_the_home_always_keeps_an_admin(hass, hass_ws_client, home):
    fl, mom, dad, kid, _sent = home
    mws = await _ws(hass, hass_ws_client, mom)
    # Mom is the only admin: she can't make herself an Adult or a Kid.
    for role in ("adult", "kid"):
        r = await _role(mws, "mom", role)
        assert r["error"]["code"] == "last_admin"
    assert access.is_admin(fl, mom) and "role" not in fl.members["mom"]
    # With Dad an Admin too, she can.
    assert (await _role(mws, "dad", "admin"))["success"]
    assert (await _role(mws, "mom", "adult"))["success"]
    dws = await _ws(hass, hass_ws_client, dad)
    assert (await _role(dws, "dad", "kid"))["error"]["code"] == "last_admin"


async def test_who_can_do_what_in_a_clan(hass, hass_ws_client, home, aioclient_mock):
    """The table: Start, Add, Allow, Leave, Remove someone else, Rename, Invite, Cancel invites, Join with a link, Remove
    another home, Delete, Name this home."""
    fl, mom, dad, kid, _sent = home
    mws, dws, kws = [await _ws(hass, hass_ws_client, u) for u in (mom, dad, kid)]

    async def act(ws, **msg):
        return await _call(ws, type="clan_radar/clans", **msg)

    def code(r):
        return r["result"] if r.get("success") else r["error"]["code"]

    # Start a clan: an admin for anyone (or nobody yet); an adult and a kid only with themselves, the kid waiting for an OK.
    a = (await act(mws, action="create", name="Mom's", member="grandpa"))["result"]["clan"]
    assert set(fl.clans.clans[a]["people"]) == {"grandpa"}
    assert code(await act(dws, action="create", name="X", member="grandpa")) == "not_allowed"
    d = (await act(dws, action="create", name="Dad's"))["result"]["clan"]
    assert fl.clans.clans[d]["people"]["dad"]["ok"] is True
    k = (await act(kws, action="create", name="Kid's"))["result"]["clan"]
    assert fl.clans.clans[k]["people"]["kid"]["ok"] is False

    # Add someone: an admin anyone; an adult anyone in the home (to a clan he's in); a kid only themselves, waiting.
    assert (await act(dws, action="add", clan=d, member="grandpa"))["success"]
    assert code(await act(dws, action="add", clan=a, member="kid")) == "not_allowed"   # others only into a clan he's in
    assert (await act(dws, action="add", clan=d, member="kid"))["success"]
    assert fl.clans.clans[d]["people"]["kid"]["ok"] is False                           # a kid still waits for an admin
    assert code(await act(kws, action="add", clan=d, member="grandpa")) == "not_allowed"

    # OK a waiting kid: admins only.
    assert code(await act(dws, action="approve", clan=d, member="kid")) == "not_allowed"
    assert code(await act(kws, action="approve", clan=d, member="kid")) == "not_allowed"
    assert (await act(mws, action="approve", clan=d, member="kid"))["success"]

    # Remove someone else: admins only.
    assert code(await act(dws, action="remove", clan=d, member="grandpa")) == "not_allowed"
    assert code(await act(kws, action="remove", clan=d, member="grandpa")) == "not_allowed"
    assert (await act(mws, action="remove", clan=d, member="grandpa"))["success"]

    # Rename: an admin, or whoever started it.
    assert code(await act(kws, action="rename", clan=d, name="Mine")) == "not_allowed"
    assert (await act(dws, action="rename", clan=d, name="Dad's crew"))["success"]
    assert (await act(mws, action="rename", clan=d, name="Our crew"))["success"]
    assert (await act(kws, action="rename", clan=k, name="Kid's crew"))["success"]     # he started that one

    # Invite another home and cancel invites: admins only.
    for ws in (dws, kws):
        assert code(await act(ws, action="invite", clan=d)) == "not_allowed"
    assert (await act(mws, action="invite", clan=d))["success"]
    assert code(await act(dws, action="cancel_invites", clan=d)) == "not_allowed"
    assert (await act(mws, action="cancel_invites", clan=d))["success"] and not fl.clans.clans[d]["invites"]
    info = {c["id"]: c for c in fl.clans.card_info(dad)["clans"]}
    assert info[d]["can_invite"] is False and info[d]["can_rename"] is True and info[d]["started"] is True

    # Name this home for other homes: admins only.
    assert code(await act(dws, action="home_name", name="The Carters")) == "not_allowed"
    assert (await act(mws, action="home_name", name="The Carters"))["success"]

    # Join another home's clan with a link: an admin for anyone; an adult or a kid only themselves, waiting for an OK.
    other, their = "https://home-b.example/api/webhook/" + "b" * 48, "https://home-b.example/api/webhook/" + "c" * 48
    j = "0123456789abcdef"
    aioclient_mock.post(other, json=_welcome(j, Other("B"), their))
    link = other + "#k=" + KEY
    with pytest.raises(Refused, match="not_allowed"):
        await fl.clans.async_join(dad, link, "grandpa")
    assert await fl.clans.async_join(dad, link, None) == j
    jc = fl.clans.clans[j]
    assert jc["people"]["dad"]["ok"] is False and jc.get("joined") is True
    assert fl.clans._shared(jc) == []                                                   # nothing goes out until an admin OKs
    assert (await act(mws, action="approve", clan=j, member="dad"))["success"]
    assert fl.clans._shared(jc) == ["dad"]
    # Joining isn't starting: Dad can't rename, delete or remove a home of a clan another home started.
    assert code(await act(dws, action="rename", clan=j, name="Ours")) == "not_allowed"
    assert code(await act(dws, action="delete", clan=j)) == "not_allowed"
    (lid,) = jc["links"]
    assert code(await act(dws, action="end_link", clan=j, link=lid)) == "not_allowed"
    assert (await act(mws, action="end_link", clan=j, link=lid))["success"]

    # Delete the clan: an admin, or whoever started it.
    assert code(await act(kws, action="delete", clan=d)) == "not_allowed"
    assert (await act(dws, action="delete", clan=d))["success"] and d not in fl.clans.clans
    assert (await act(kws, action="delete", clan=k))["success"] and k not in fl.clans.clans

    # Leave: everyone can take themselves out.
    assert (await act(kws, action="remove", clan=a, member="grandpa"))["error"]["code"] == "not_allowed"
    assert (await act(mws, action="add", clan=a, member="kid"))["success"]
    assert (await act(kws, action="remove", clan=a, member="kid"))["success"]


async def test_the_clan_closes_when_whoever_started_it_leaves(hass, hass_ws_client, home):
    fl, mom, dad, kid, _sent = home
    dws, mws = await _ws(hass, hass_ws_client, dad), await _ws(hass, hass_ws_client, mom)
    cid = (await _call(dws, type="clan_radar/clans", action="create", name="Dad's"))["result"]["clan"]
    for who in ("mom", "grandpa"):
        assert (await _call(mws, type="clan_radar/clans", action="add", clan=cid, member=who))["success"]
    # Someone else leaving keeps it; Dad leaving closes it for everyone.
    assert (await _call(mws, type="clan_radar/clans", action="remove", clan=cid, member="grandpa"))["success"]
    assert cid in fl.clans.clans
    assert (await _call(dws, type="clan_radar/clans", action="remove", clan=cid, member="dad"))["success"]
    assert cid not in fl.clans.clans
    # Also when an admin takes him out, or he's removed from Clan Radar.
    cid = (await _call(dws, type="clan_radar/clans", action="create", name="Again"))["result"]["clan"]
    await fl.clans.async_add(mom, cid, "mom")
    await fl.clans.async_member_removed("dad")
    assert cid not in fl.clans.clans


async def test_role_decides_the_admin_only_commands(hass, hass_ws_client, home):
    """Not only clans: every admin-only command goes by the role (Phones, Permissions, settings)."""
    fl, mom, dad, kid, _sent = home
    mws, dws = await _ws(hass, hass_ws_client, mom), await _ws(hass, hass_ws_client, dad)
    assert (await _call(dws, type="clan_radar/access/list"))["error"]["code"] == "unauthorized"
    assert (await _role(mws, "dad", "admin"))["success"]
    assert (await _call(dws, type="clan_radar/access/list"))["success"]
    assert (await _role(dws, "mom", "kid"))["success"]
    assert (await _call(mws, type="clan_radar/access/list"))["error"]["code"] == "unauthorized"
    assert clan_wire  # the import is used by the fixtures' module


def test_role_texts_are_in_every_language():
    import json
    from pathlib import Path

    root = Path(__file__).parents[1] / "custom_components/clan_radar/frontend"
    src = (root / "clan-radar.js").read_text(encoding="utf-8")
    keys = ["Role", "Admin", "Adult (no admin)", "Kid", "{name} is now an Admin.", "{name} is now a Kid.",
            "{name} is now an Adult (no admin).", "The home needs at least one Admin. Make someone else an Admin first.",
            "{name} is waiting for your OK in {clan}", "Waiting for an admin's OK",
            "You join for yourself. An admin OKs it before the other homes see you."]
    for k in keys:
        assert f"tr('{k}'" in src or f'tr("{k}"' in src, k
    for f in (root / "i18n").glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        for k in keys:
            assert d.get(k), (f.stem, k)


async def test_a_refused_start_leaves_no_clan(hass, hass_ws_client, home):
    """Found by the live two-home tests on 0.9.9b19: the clan was saved before checking whom it was for, so an Adult starting
    one for someone else got not_allowed and an empty clan he counted as having started."""
    fl, mom, dad, kid, _sent = home
    dws = await _ws(hass, hass_ws_client, dad)
    for member in ("grandpa", "nobody-like-this"):
        r = await _call(dws, type="clan_radar/clans", action="create", name="Dad's", member=member)
        assert not r["success"]
    assert fl.clans.clans == {}
