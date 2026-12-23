"""Clans (clans.py, clan_wire.py): groups that see each other, also with people from another Home Assistant.

The other home is played here (Other: its own signing key and signed lists) by sealing messages with the link's key and
posting them to our webhooks, and by catching what we send it. tests/two_homes.py runs two real Home Assistants against
each other.
"""

from __future__ import annotations

import time

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.clan_radar import access, clan_wire
from custom_components.clan_radar.clans import FORGET_S, STALE_S, Refused, person_id
from custom_components.clan_radar.const import DOMAIN

CLIENT_ID = "https://example.com/app"
TRK = "device_tracker.clan_radar_{}"
HOOK = "a" * 48
KEY = "K" * 32


# ---------- clan_wire ----------
def test_invite_links_are_read_from_pasted_text():
    url = "https://abc.ui.nabu.casa/api/webhook/" + HOOK
    link = clan_wire.invite_link(url, KEY)
    assert clan_wire.parse_invite_link(link) == (url, KEY)
    assert clan_wire.parse_invite_link(f"Join my clan on Clan Radar: {link}.") == (url, KEY)
    assert clan_wire.parse_invite_link(f"({link})\nsee you") == (url, KEY)
    # Nabu Casa gives a cloudhook address with no /api/webhook/ in it (found when getting ready for a real home).
    cloud = "https://hooks.nabu.casa/gAAAAABnZ1x2_Abc-def0123456789xyzXYZ"
    assert clan_wire.parse_invite_link(f"Join my clan on Clan Radar: {clan_wire.invite_link(cloud, KEY)}") == (cloud, KEY)
    relay = "https://clanradar.net/api/webhook/" + HOOK
    assert clan_wire.parse_invite_link(clan_wire.invite_link(relay, KEY)) == (relay, KEY)
    for bad in ("", "hello", url, url + "#k=short", "ftp://x.example/a#k=" + KEY, "https://user:pw@x.example/a#k=" + KEY,
                "https://x.com/api/webhook/" + HOOK + "#x=" + KEY, "https:///nohost#k=" + KEY, None):
        with pytest.raises(ValueError):
            clan_wire.parse_invite_link(bad)


def test_sealed_messages_need_the_key():
    box = clan_wire.seal(KEY, {"t": "sync", "seq": 1})
    assert clan_wire.unseal(KEY, box) == {"t": "sync", "seq": 1}
    for key, text in ((("L" * 32), box), (KEY, "not base64"), (KEY, box[:-4]), (KEY, 5), (KEY, clan_wire.seal(KEY, {"a": 1})[:10])):
        with pytest.raises(ValueError):
            clan_wire.unseal(key, text)
    with pytest.raises(ValueError):
        clan_wire.seal(KEY, {"x": "y" * (clan_wire.MAX_BYTES + 1)})


def test_nothing_from_another_home_is_taken_as_it_comes():
    now = time.time()
    good = {"tst": int(now), "lat": 41.4, "lon": -82.2, "acc": 8, "vel": 40, "batt": 80, "bs": 1, "conn": "m", "trig": "p"}
    p = clan_wire.clean_point(good, now)
    assert p["lat"] == 41.4 and p["batt"] == 80 and p["backfilled"] == 0 and set(p) == set(clan_wire.POINT_FIELDS)
    assert clan_wire.clean_point({**good, "tst": True}, now) is None          # a bool isn't a time
    assert clan_wire.clean_point({**good, "tst": int(now) + 3600}, now) is None  # from the future
    assert clan_wire.clean_point({**good, "lat": 91}, now) is None
    assert clan_wire.clean_point({**good, "lat": float("nan")}, now) is None
    odd = clan_wire.clean_point({**good, "batt": 300, "conn": "x", "trig": "<b>", "acc": -1, "vel": True}, now)
    assert (odd["batt"], odd["conn"], odd["trig"], odd["acc"], odd["vel"]) == (None, None, None, None, None)
    assert clan_wire.clean_person({"rid": "clan_" + "1" * 12, "name": "  Ann\u0000\n ", "kid": "yes"}) == {
        "rid": "clan_" + "1" * 12, "name": "Ann", "kid": False}
    assert clan_wire.clean_person({"rid": "ryleigh", "name": "Ann"}) is None
    assert clan_wire.clean_person({"rid": "clan_" + "1" * 12, "name": "   "}) is None
    assert len(clan_wire.clean_person({"rid": "clan_" + "1" * 12, "name": "x" * 99})["name"]) == 60
    snap = clan_wire.clean_snap({"status": "hacked", "place": "<script>" + "x" * 99, "pin": {"lat": 1, "lon": 2, "acc": "a"}})
    assert snap["status"] is None and len(snap["place"]) == 80 and snap["pin"] == {"lat": 1, "lon": 2, "acc": None}
    assert clan_wire.clean_snap(None)["place"] == "not_home"


def test_a_home_list_counts_only_as_its_home_signed_it():
    a, b = Other("A"), Other("B")
    cid = "c" * 16
    doc = a.doc(cid, [{"rid": ANN, "name": "Ann", "snap": {"place": "home"}, "points": [{"tst": int(time.time()), "lat": 1, "lon": 2}]}])
    got = clan_wire.check_home(doc, cid)
    assert got["home"] == a.id and got["label"] == "A" and [p["name"] for p in got["people"]] == ["Ann"]
    assert got["people"][0]["snap"]["place"] == "home" and got["people"][0]["last"]["lat"] == 1
    assert clan_wire.check_home(doc, "d" * 16) is None                                         # another clan
    assert clan_wire.check_home({**doc, "ver": doc["ver"] + 1}, cid) is None                    # changed on the way
    assert clan_wire.check_home({**doc, "people": []}, cid) is None                             # someone hidden
    assert clan_wire.check_home({**doc, "home": b.id}, cid) is None                             # claims another home
    assert clan_wire.check_home(clan_wire.sign_home(a.seed, {**doc, "home": b.id}), cid) is None  # signed, wrong key for it
    assert clan_wire.check_home({**doc, "sig": "x"}, cid) is None and clan_wire.check_home("x", cid) is None
    many = a.doc(cid, [{"rid": f"clan_{i:012x}", "name": f"P{i}"} for i in range(80)])
    assert len(clan_wire.check_home(many, cid)["people"]) == clan_wire.MAX_PEOPLE


# ---------- one home ----------
async def _token(hass, user):
    return hass.auth.async_create_access_token(await hass.auth.async_create_refresh_token(user, CLIENT_ID))


def _person(hass, slug, user=None, kid=False):
    attrs = {"device_trackers": [TRK.format(slug)], "friendly_name": slug.title()}
    if user is not None:
        attrs["user_id"] = user.id
    hass.states.async_set(f"person.{slug}", "home", attrs)


@pytest.fixture
async def home(hass: HomeAssistant, hass_admin_user):
    """Mom is an admin. Dad and Kid have their own logins; Kid is marked as a kid. Grandpa has no login."""
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, data={}, options={"public_url": "https://home-a.example"})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    fl = hass.data[DOMAIN]
    for name in ("Mom", "Dad", "Kid", "Grandpa"):
        await fl.async_add_member(name, kid=name == "Kid")
    dad = await hass.auth.async_create_user("Dad", group_ids=["system-users"])
    kid = await hass.auth.async_create_user("Kid", group_ids=["system-users"])
    _person(hass, "mom", hass_admin_user)
    _person(hass, "dad", dad)
    _person(hass, "kid", kid)
    await hass.async_block_till_done()
    sent: list[tuple[str, dict]] = []

    async def fake_post(link, msg, quiet=False):
        link["seq_out"] = link.get("seq_out", 0) + 1
        sent.append((link["url"], {**msg, "seq": link["seq_out"]}))
        return True

    fl.clans._post = fake_post
    fl.clans._unsub()  # the tests send themselves, one step at a time
    fl.clans._unsub = None
    return fl, hass_admin_user, dad, kid, sent


async def _ws(hass, hass_ws_client, user):
    return await hass_ws_client(hass, await _token(hass, user))


async def _call(ws, **msg):
    await ws.send_json_auto_id(msg)
    return await ws.receive_json()


class Other:
    """Another home: its own signing key, and the signed list of its people it sends."""

    def __init__(self, label="Cousins' house"):
        self.seed = clan_wire.new_home_key()
        self.pub = clan_wire.home_pub(self.seed)
        self.id = clan_wire.home_id(self.pub)
        self.label = label
        self.ver = 0

    def doc(self, cid, people, left=False):
        self.ver += 1
        listed = []
        for p in people:
            d = {"rid": p["rid"], "name": p["name"], "kid": p.get("kid", False), "snap": p.get("snap") or {}}
            if p.get("points"):
                d["last"] = max(p["points"], key=lambda q: q["tst"])
            listed.append(d)
        return clan_wire.sign_home(self.seed, {"home": self.id, "pub": self.pub, "cid": cid, "ver": self.ver, "label": self.label,
                                               "left": left, "people": listed})

    def sync(self, cid, seq, people, name="Cousins", named_at=1, more=()):
        return {"t": "sync", "v": 2, "home": self.id, "seq": seq, "name": name, "named_at": named_at,
                "homes": [self.doc(cid, people), *more],
                "points": [{"home": self.id, "rid": p["rid"], "points": p["points"]} for p in people if p.get("points")]}


LINKED: dict[str, tuple[str, Other]] = {}   # our webhook path for a link -> (clan, the home at the other end)


async def _link_other_home(hass, hass_client_no_auth, fl, cid, user, other=None):
    """What the other home does with an invite: say hello with its own address, a new key and its home id."""
    other = other or Other()
    before = set(fl.clans.clans[cid]["links"])
    if not access.is_admin(fl, user):
        # Only an admin invites another home (roles, 0.9.9b15): tests that start from someone else's clan have Mom do it.
        user = next(u for u in await hass.auth.async_get_users() if u.is_admin and not u.system_generated and access.is_admin(fl, u))
    inv = await fl.clans.async_invite(user, cid)
    url, secret = clan_wire.parse_invite_link(inv["link"])
    client = await hass_client_no_auth()
    path = url.split("home-a.example")[1]
    hello = {"t": "hello", "v": 2, "home": other.id, "url": "https://home-b.example/api/webhook/" + "b" * 48, "key": KEY}
    r = await client.post(path, json={"d": clan_wire.seal(secret, hello)})
    assert r.status == 200
    welcome = clan_wire.unseal(secret, (await r.json())["d"])
    assert welcome["t"] == "welcome" and welcome["cid"] == cid and welcome["v"] == 2 and welcome["home"] == fl.clans.home["id"]
    # One use only.
    again = await client.post(path, json={"d": clan_wire.seal(secret, {**hello, "url": "https://evil.example/x"})})
    assert again.status in (404, 410, 200) and "d" not in (await again.json(content_type=None) or {})
    (lid,) = set(fl.clans.clans[cid]["links"]) - before
    their_path = welcome["url"].split("home-a.example")[1]
    LINKED[their_path] = (cid, other)
    return client, lid, their_path


async def _sync(client, path, seq, people, name="Cousins", named_at=1, more=(), key=KEY):
    cid, other = LINKED[path]
    r = await client.post(path, json={"d": clan_wire.seal(key, other.sync(cid, seq, people, name, named_at, more))})
    return r.status


def _pid(path, rid):
    cid, other = LINKED[path]
    return person_id(cid, other.id, rid)


def _ours(msg):
    """Our own list in a sync we sent: (its people by name, points by rid)."""
    doc = msg["homes"][0]
    assert "sig" in doc, "our list only named, not sent"
    return {p["name"]: p for p in doc["people"]}, {e["rid"]: e["points"] for e in msg["points"]}


ANN = "clan_" + "a1" * 6


async def test_nothing_about_clans_until_one_is_made(hass, hass_ws_client, home):
    fl, mom, dad, kid, _sent = home
    ws = await _ws(hass, hass_ws_client, dad)
    r = (await _call(ws, type="clan_radar/members"))["result"]
    assert r["clans"] == [] and r["clan_states"] == []
    # An Adult may put anyone in the home in a clan he's in (roles, 0.9.9b15); a kid only themselves.
    assert {p["id"] for p in r["clan_pick"]} == {"mom", "dad", "kid", "grandpa"}
    kr = (await _call(await _ws(hass, hass_ws_client, kid), type="clan_radar/members"))["result"]
    assert [p["id"] for p in kr["clan_pick"]] == ["kid"]


async def test_who_can_make_join_and_leave(hass, hass_ws_client, home):
    fl, mom, dad, kid, _sent = home
    dws, kws, mws = [await _ws(hass, hass_ws_client, u) for u in (dad, kid, mom)]
    made = await _call(dws, type="clan_radar/clans", action="create", name="  Cousins ")
    cid = made["result"]["clan"]
    c = fl.clans.clans[cid]
    assert c["name"] == "Cousins" and set(c["people"]) == {"dad"} and c["people"]["dad"]["ok"]
    # The kid can't take Dad out; nobody can do anything with an empty name. Dad, an Adult, may put anyone in the home
    # in a clan he's in (roles, 0.9.9b15): Grandpa, already OK.
    assert (await _call(kws, type="clan_radar/clans", action="remove", clan=cid, member="dad"))["error"]["code"] == "not_allowed"
    assert (await _call(dws, type="clan_radar/clans", action="rename", clan=cid, name="   "))["error"]["code"] == "name"
    assert (await _call(dws, type="clan_radar/clans", action="add", clan=cid, member="grandpa"))["success"]
    assert c["people"]["grandpa"]["ok"] is True
    # The kid joins themselves and waits for an admin.
    assert (await _call(kws, type="clan_radar/clans", action="add", clan=cid, member="kid"))["success"]
    assert c["people"]["kid"]["ok"] is False
    assert (await _call(kws, type="clan_radar/clans", action="approve", clan=cid, member="kid"))["error"]["code"] == "not_allowed"
    assert (await _call(dws, type="clan_radar/clans", action="approve", clan=cid, member="kid"))["error"]["code"] == "not_allowed"
    # Mom (admin, not in it) sees it to manage; the kid sees it too, as waiting; Dad can't delete what's not... he made it.
    info = {x["id"]: x for x in fl.clans.card_info(mom)["clans"]}
    assert info[cid]["mine"] is False and info[cid]["can_delete"] is True
    kinfo = fl.clans.card_info(kid)["clans"][0]
    assert kinfo["mine"] is True and kinfo["seen"] is False and kinfo["can_delete"] is False
    assert (await _call(kws, type="clan_radar/clans", action="delete", clan=cid))["error"]["code"] == "not_allowed"
    assert (await _call(mws, type="clan_radar/clans", action="approve", clan=cid, member="kid"))["success"]
    assert c["people"]["kid"]["ok"] is True
    # Renaming: only whoever started it (Dad) or an admin; then the kid leaves.
    assert (await _call(kws, type="clan_radar/clans", action="rename", clan=cid, name="Fam"))["error"]["code"] == "not_allowed"
    assert (await _call(dws, type="clan_radar/clans", action="rename", clan=cid, name="Fam"))["success"] and c["name"] == "Fam"
    assert (await _call(kws, type="clan_radar/clans", action="remove", clan=cid, member="kid"))["success"]
    assert "kid" not in c["people"]
    assert (await _call(dws, type="clan_radar/clans", action="delete", clan=cid))["success"]
    assert cid not in fl.clans.clans


async def test_another_home_joins_and_shares(hass, hass_ws_client, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    await fl.clans.async_add(kid, cid, "kid")   # waiting for a parent: not shared, doesn't see the other home
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    now = int(time.time())
    pts = [{"tst": now - 120 + i * 30, "lat": 41.0 + i * 0.001, "lon": -82.0, "acc": 10, "vel": 30, "batt": 77} for i in range(4)]
    snap = {"status": "online", "motion": "drive", "place": "not_home", "pin": {"lat": 41.003, "lon": -82.0, "acc": 10}}
    assert await _sync(client, path, 1, [{"rid": ANN, "name": "Ann", "kid": False, "snap": snap, "points": pts}]) == 200
    await hass.async_block_till_done()
    pid = _pid(path, ANN)
    assert fl.clans.people[pid]["name"] == "Ann" and fl.clans.people[pid]["last"]["tst"] == pts[-1]["tst"]
    # Seen by Dad only: not the kid still waiting, not Mom (admin, not in it). Dad may see everyone's trips at home, and an
    # admin ticked other homes too.
    fl.data.setdefault("access", {})[dad.id] = {"see": "all", "history": "all", "live": False, "other_homes": True}
    for user, sees in ((dad, True), (kid, False), (mom, False)):
        ws = await _ws(hass, hass_ws_client, user)
        r = (await _call(ws, type="clan_radar/members"))["result"]
        states = {s["entity_id"]: s for s in r["clan_states"]}
        assert (TRK.format(pid) in states) is sees
        if sees:
            st = states[TRK.format(pid)]
            assert st["attributes"]["latitude"] == 41.003 and st["attributes"]["fl_remote"] and st["attributes"]["battery_level"] == 77
            assert st["attributes"]["member_id"] == pid and st["state"] == "not_home"
        track = await _call(ws, type="clan_radar/track", member=pid, start=now - 3600)
        assert track["success"] is sees
        if sees:
            assert len(track["result"]["points"]) == 4
            assert (await _call(ws, type="clan_radar/driving_report", member=pid))["success"]
    # Everyone's trips at home, from before there were other homes, isn't a yes to theirs. Where Ann is still shows.
    fl.data["access"][dad.id] = {"see": "all", "history": "all", "live": False}
    dws = await _ws(hass, hass_ws_client, dad)
    for kind, extra in (("track", {"start": now - 3600}), ("driving_report", {})):
        assert not (await _call(dws, type=f"clan_radar/{kind}", member=pid, **extra))["success"], kind
    r = (await _call(dws, type="clan_radar/members"))["result"]
    assert r["me"]["other_homes"] is False and TRK.format(pid) in {s["entity_id"] for s in r["clan_states"]}
    # A parent who limited a login's trips doesn't give them back through a clan.
    fl.data.setdefault("access", {})[dad.id] = {"see": "all", "history": "own", "live": False, "other_homes": True}
    dws = await _ws(hass, hass_ws_client, dad)
    assert not (await _call(dws, type="clan_radar/track", member=pid, start=now - 3600))["success"]
    assert not (await _call(dws, type="clan_radar/driving_report", member=pid))["success"]
    assert TRK.format(pid) in {s["entity_id"] for s in (await _call(dws, type="clan_radar/members"))["result"]["clan_states"]}
    fl.data["access"][dad.id]["history"] = "all"
    # Never an entity: every login could read it.
    assert hass.states.get(TRK.format(pid)) is None
    # What we send them: Dad, not the kid still waiting. Only points from after the link was made.
    fl.clans.clans[cid]["links"][lid]["at"] = now - 60
    fl.clans.clans[cid]["links"][lid]["sent"] = {}  # as if nothing had gone out yet
    fl.last["dad"] = {"tst": now - 30, "lat": 41.4, "lon": -82.2, "acc": 9}
    await hass.async_add_executor_job(fl.db.add_many, "dad", [
        {"tst": now - 600, "lat": 41.39, "lon": -82.2, "acc": 9, "received": now, "backfilled": 0},   # before the link: stays home
        {"tst": now - 30, "lat": 41.4, "lon": -82.2, "acc": 9, "received": now, "backfilled": 0}])
    link = fl.clans.clans[cid]["links"][lid]
    await fl.clans._send_one(cid, fl.clans.clans[cid], lid, link)
    out = [m for _u, m in sent if m["t"] == "sync"][-1]
    names, pts = _ours(out)
    assert set(names) == {"Dad"} and [q["tst"] for q in pts[names["Dad"]["rid"]]] == [now - 30]
    assert names["Dad"]["rid"].startswith("clan_") and "snap" in names["Dad"] and names["Dad"]["last"]["tst"] == now - 30
    assert out["homes"][0]["home"] == fl.clans.home["id"] and clan_wire.check_home(out["homes"][0], cid)
    assert {d["home"] for d in out["homes"]} == {fl.clans.home["id"]}   # theirs isn't sent back to them
    # Nothing new: no message until the heartbeat.
    n = len(sent)
    await fl.clans._send_one(cid, fl.clans.clans[cid], lid, link)
    assert len(sent) == n
    # An admin says OK for the kid: now shared too.
    await fl.clans.async_approve(mom, cid, "kid")
    await fl.clans._send_one(cid, fl.clans.clans[cid], lid, link)
    assert set(_ours(sent[-1][1])[0]) == {"Dad", "Kid"}


async def test_replays_and_strangers_are_ignored(hass, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    assert await _sync(client, path, 5, [{"rid": ANN, "name": "Ann"}]) == 200
    assert await _sync(client, path, 5, [{"rid": ANN, "name": "Renamed"}]) == 200   # same number again: ignored
    assert await _sync(client, path, 3, []) == 200                                  # older: ignored
    assert fl.clans.people[_pid(path, ANN)]["name"] == "Ann"
    r = await client.post(path, json={"d": clan_wire.seal("Z" * 32, {"t": "bye", "seq": 9})})
    assert r.status == 400 and fl.clans.clans[cid]["links"]
    # They can't speak for this home, or for a home they don't hold the key of, or slip in more than allowed.
    cid_, other = LINKED[path]
    me = fl.clans.home["id"]
    fake_us = clan_wire.sign_home(other.seed, {"home": me, "pub": other.pub, "cid": cid, "ver": 9, "label": "x", "left": False,
                                               "people": [{"rid": fl.clans._rid_of("dad"), "name": "Fake Dad"}]})
    stranger = Other()
    claims = clan_wire.sign_home(other.seed, {**stranger.doc(cid, [{"rid": ANN, "name": "Fake Stranger"}]), "pub": other.pub})
    many = [{"rid": f"clan_{i:012x}", "name": f"P{i}"} for i in range(80)]
    assert await _sync(client, path, 6, many, more=(fake_us, claims)) == 200
    assert not any(p["name"].startswith("Fake") for p in fl.clans.people.values())
    assert set(fl.clans.clans[cid]["homes"]) == {other.id}
    assert len(fl.clans.people) == clan_wire.MAX_PEOPLE


async def test_leaving_deletes_what_the_other_home_sent(hass, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    now = int(time.time())
    pt = {"tst": now - 10, "lat": 41.0, "lon": -82.0}
    bob = "clan_" + "b2" * 6
    assert await _sync(client, path, 1, [{"rid": ANN, "name": "Ann", "points": [pt]}, {"rid": bob, "name": "Bob", "points": [pt]}]) == 200
    ann, bobid = _pid(path, ANN), _pid(path, bob)
    # They take Bob out: he and his history go.
    assert await _sync(client, path, 2, [{"rid": ANN, "name": "Ann"}]) == 200
    assert bobid not in fl.clans.people and await hass.async_add_executor_job(fl.db.latest, bobid) is None
    assert await hass.async_add_executor_job(fl.db.latest, ann) is not None
    # Dad, the only one here, leaves: this home is out of the clan, the other home is told, Ann's history is gone.
    await fl.clans.async_remove(dad, cid, "dad")
    await hass.async_block_till_done()
    assert cid not in fl.clans.clans and not fl.clans.people
    assert await hass.async_add_executor_job(fl.db.latest, ann) is None
    assert sent[-1][1]["t"] == "bye"
    last = clan_wire.check_home(sent[-1][1]["left"], cid)   # signed, saying we left, for the homes that hear of us through them
    assert last["left"] and last["home"] == fl.clans.home["id"] and last["people"] == []
    # Their webhook is gone too.
    r = await client.post(path, json={"d": clan_wire.seal(KEY, LINKED[path][1].sync(cid, 3, []))})
    assert r.status == 200 and not fl.clans.people   # Home Assistant answers unknown webhooks without saying so


async def test_they_say_bye(hass, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    assert await _sync(client, path, 1, [{"rid": ANN, "name": "Ann"}]) == 200
    r = await client.post(path, json={"d": clan_wire.seal(KEY, {"t": "bye", "seq": 2})})
    assert r.status == 200
    assert not fl.clans.clans[cid]["links"] and not fl.clans.people
    assert "dad" in fl.clans.clans[cid]["people"]   # the clan stays here


async def test_people_from_one_home_are_passed_to_the_other(hass, hass_client_no_auth, home):
    """Home A links to B and to C: B sees C's people through A, and A never sends C's people back to C."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid_b, path_b = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    _client2, lid_c, _path_c = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    fl.clans.clans[cid]["links"][lid_c]["url"] = "https://home-c.example/x"
    assert await _sync(client, path_b, 1, [{"rid": ANN, "name": "Ann", "snap": {"place": "home"}}]) == 200
    c = fl.clans.clans[cid]
    await fl.clans._send_one(cid, c, lid_c, c["links"][lid_c])
    to_c = sent[-1][1]["homes"]
    b = LINKED[path_b][1]
    assert {d["home"] for d in to_c} == {fl.clans.home["id"], b.id}
    assert {p["name"] for d in to_c for p in d["people"]} == {"Dad", "Ann"}
    assert next(d for d in to_c if d["home"] == b.id)["sig"]   # B's list as B signed it, unchanged
    c["links"][lid_b]["sent_ver"] = {}   # so something goes out
    c["links"][lid_b]["roster"] = None
    await fl.clans._send_one(cid, c, lid_b, c["links"][lid_b])
    assert sent[-1][0].startswith("https://home-b.example")
    assert {d["home"] for d in sent[-1][1]["homes"]} == {fl.clans.home["id"]}


async def test_a_home_heard_of_through_a_link_isnt_named_back_on_it(hass, hass_client_no_auth, home):
    """Found testing three homes on 0.9.9b5: B knew C only through A. When A's link to C ended, B still named C back to A,
    so A and B kept C alive for each other. A doesn't name a home back on the link it hears of it by, and an old copy of a
    dropped home's list doesn't bring it back."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid_b, path_b = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    _c2, lid_e, _pe = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    d = Other("D")
    d_list = d.doc(cid, [{"rid": ANN, "name": "Ann"}])
    assert await _sync(client, path_b, 1, [], more=(d_list,)) == 200
    c = fl.clans.clans[cid]
    await fl.clans._send_one(cid, c, lid_b, c["links"][lid_b])
    assert d.id not in {x["home"] for x in sent[-1][1]["homes"]}          # not back to B
    await fl.clans._send_one(cid, c, lid_e, c["links"][lid_e])
    assert d.id in {x["home"] for x in sent[-1][1]["homes"]}              # on to E
    # B stops naming D: D goes. B's old copy of D's list, come round again, doesn't bring D back; a newer one does.
    assert await _sync(client, path_b, 2, []) == 200
    assert d.id not in c["homes"] and not fl.clans.people
    assert await _sync(client, path_b, 3, [], more=(d_list,)) == 200
    assert d.id not in c["homes"] and not fl.clans.people
    assert await _sync(client, path_b, 4, [], more=(d.doc(cid, [{"rid": ANN, "name": "Ann"}]),)) == 200
    assert [p["name"] for p in fl.clans.people.values()] == ["Ann"]


async def test_a_new_link_brings_back_a_dropped_home(hass, hass_client_no_auth, home):
    """Found testing three homes on 0.9.9b5: home C, cut off, joined again, but its list hadn't changed, so the homes that
    had dropped it took it for an old copy until its next re-sign. A new link forgets which homes were dropped, and our own
    list goes out with a new version."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid_b, path_b = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    d = Other("D")
    d_list = d.doc(cid, [{"rid": ANN, "name": "Ann"}])
    assert await _sync(client, path_b, 1, [], more=(d_list,)) == 200
    c = fl.clans.clans[cid]
    await fl.clans._send_one(cid, c, lid_b, c["links"][lid_b])
    ver = sent[-1][1]["homes"][0]["ver"]
    assert await _sync(client, path_b, 2, []) == 200
    assert d.id in c["gone"]
    _c2, lid_e, _pe = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    assert c["gone"] == {}
    assert await _sync(client, path_b, 3, [], more=(d_list,)) == 200
    assert [p["name"] for p in fl.clans.people.values()] == ["Ann"]
    await fl.clans._send_one(cid, c, lid_e, c["links"][lid_e])
    assert sent[-1][1]["homes"][0]["ver"] > ver


async def test_removing_someone_from_clan_radar_takes_them_out_of_clans(hass, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    await fl.async_remove_member("dad")
    await hass.async_block_till_done()
    assert cid not in fl.clans.clans and "dad" not in fl.data.get("clan_rids", {})
    assert sent[-1][1]["t"] == "bye"


async def test_clans_come_back_after_a_restart(hass, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    assert await _sync(client, path, 1, [{"rid": ANN, "name": "Ann", "points": [{"tst": int(time.time()), "lat": 41.0, "lon": -82.0}]}]) == 200
    await fl.async_save()
    entry = fl.entry
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    fl2 = hass.data[DOMAIN]
    assert fl2 is not fl and fl2.clans.clans[cid]["links"][lid]["seq_in"] == 1
    assert fl2.clans.people[_pid(path, ANN)]["name"] == "Ann"
    # The webhook works again after the restart.
    assert await _sync(client, path, 2, [{"rid": ANN, "name": "Ann B"}]) == 200
    assert fl2.clans.people[_pid(path, ANN)]["name"] == "Ann B"


async def test_relay_passes_clan_hooks(hass, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    inv = await fl.clans.async_invite(mom, cid)
    hook = clan_wire.parse_invite_link(inv["link"])[0].rsplit("/", 1)[1]
    assert hook in fl.clans.hooks() and fl.clans.hook_kind(hook) == "invite"
    from custom_components.clan_radar.trailvyu_relay import RelayClient

    rc = RelayClient(fl, {})
    assert hook in rc.hooks()


async def test_joining_with_a_bad_or_own_link(hass, home):
    fl, mom, dad, kid, sent = home
    with pytest.raises(Refused) as err:
        await fl.clans.async_join(dad, "hello there", None)
    assert err.value.code == "not_a_clan_link"
    cid = await fl.clans.async_create(dad, "Cousins", None)
    inv = await fl.clans.async_invite(mom, cid)
    with pytest.raises(Refused) as err:
        await fl.clans.async_join(dad, inv["link"], None)
    assert err.value.code == "own_link"
    grandpa_login = await hass.auth.async_create_user("Display", group_ids=["system-users"])
    with pytest.raises(Refused) as err:
        await fl.clans.async_join(grandpa_login, "https://x.example/api/webhook/" + HOOK + "#k=" + KEY, None)
    assert err.value.code == "no_phone"


async def test_whoever_makes_a_clan_is_in_it(hass, hass_ws_client, home):
    """Found on two real homes: an admin's new clan had nobody in it, not even them, so they never saw anyone."""
    fl, mom, dad, kid, _sent = home
    _person(hass, "mom", mom)
    mws, dws = await _ws(hass, hass_ws_client, mom), await _ws(hass, hass_ws_client, dad)
    r = await _call(mws, type="clan_radar/clans", action="create", name="Mine")
    assert set(fl.clans.clans[r["result"]["clan"]]["people"]) == {"mom"}
    r = await _call(mws, type="clan_radar/clans", action="create", name="Empty", member=None)
    assert fl.clans.clans[r["result"]["clan"]]["people"] == {}
    r = await _call(mws, type="clan_radar/clans", action="create", name="Grandpa's", member="grandpa")
    assert set(fl.clans.clans[r["result"]["clan"]]["people"]) == {"grandpa"}
    assert (await _call(dws, type="clan_radar/clans", action="create", name="X", member=None))["error"]["code"] == "not_allowed"
    assert (await _call(dws, type="clan_radar/clans", action="create", name="Y", member="grandpa"))["error"]["code"] == "not_allowed"


async def test_only_our_own_answer_counts_as_delivered(hass, home, aioclient_mock):
    """Found on two real homes: a Home Assistant that's still starting answers every webhook with an empty 200, and the
    points sent then were lost. Only Clan Radar's own answer counts."""
    from custom_components.clan_radar.clans import Clans

    fl, mom, dad, kid, _sent = home
    real = Clans._post.__get__(fl.clans)
    link = {"url": "https://home-b.example/api/webhook/" + "b" * 48, "key": KEY, "seq_out": 0}
    aioclient_mock.post(link["url"], text="")
    assert await real(link, {"t": "sync", "people": []}) is False
    aioclient_mock.clear_requests()
    aioclient_mock.post(link["url"], json={"ok": True})
    assert await real(link, {"t": "sync", "people": []}) is False
    aioclient_mock.clear_requests()
    aioclient_mock.post(link["url"], json={"ok": True, "l": "clan_radar"})
    assert await real(link, {"t": "sync", "people": []}) is True
    assert link["seq_out"] == 3


async def test_someone_new_brings_where_they_are_now(hass, home):
    """Their current spot (with the battery) goes along when they join, even if it's from before the link. Older history doesn't."""
    fl, mom, dad, kid, sent = home
    now = int(time.time())
    await hass.async_add_executor_job(fl.db.add_many, "dad", [
        {"tst": now - 900, "lat": 41.39, "lon": -82.2, "acc": 9, "batt": 50, "received": now, "backfilled": 0},
        {"tst": now - 600, "lat": 41.40, "lon": -82.2, "acc": 9, "batt": 55, "received": now, "backfilled": 0}])
    fl.last["dad"] = {"tst": now - 600, "lat": 41.40, "lon": -82.2, "acc": 9, "batt": 55}
    cid = await fl.clans.async_create(dad, "Cousins")
    c = fl.clans.clans[cid]
    c["links"]["L1"] = {"hook": "c" * 48, "url": "https://home-b.example/x", "key": KEY, "at": now, "seq_out": 0, "seq_in": 0,
                        "sent": {}, "sigs": {}, "next": 0, "fail": 0}
    await fl.clans._send_one(cid, c, "L1", c["links"]["L1"])
    (pts,) = _ours(sent[-1][1])[1].values()
    assert [q["tst"] for q in pts] == [now - 600] and pts[0]["batt"] == 55


async def test_a_spot_saved_just_after_the_first_message_still_goes(hass, home):
    """Seen once in three runs on two real homes: the first message went before the phone's newest point was saved, and
    that point (with the battery) was then never sent."""
    fl, mom, dad, kid, sent = home
    now = int(time.time())
    cid = await fl.clans.async_create(dad, "Cousins")
    c = fl.clans.clans[cid]
    c["links"]["L1"] = {"hook": "c" * 48, "url": "https://home-b.example/x", "key": KEY, "at": now, "seq_out": 0, "seq_in": 0,
                        "sent": {}, "sigs": {}, "next": 0, "fail": 0}
    await fl.clans._send_one(cid, c, "L1", c["links"]["L1"])
    assert sent[-1][1]["points"] == []
    await hass.async_add_executor_job(fl.db.add, "dad", {"tst": now - 120, "lat": 41.4, "lon": -82.2, "acc": 9, "batt": 61, "received": now, "backfilled": 0})
    fl.last["dad"] = {"tst": now - 120, "lat": 41.4, "lon": -82.2, "acc": 9, "batt": 61}
    c["links"]["L1"]["ok_at"] = 0  # due again
    await fl.clans._send_one(cid, c, "L1", c["links"]["L1"])
    assert [q["batt"] for q in sent[-1][1]["points"][0]["points"]] == [61]


async def test_a_kid_cant_bring_in_or_remove_another_home(hass, hass_ws_client, hass_client_no_auth, home):
    """Another home sees everyone the clan shares: only an admin invites one (roles, 0.9.9b15), and only an admin or whoever
    started the clan can remove it for everyone."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins")
    await fl.clans.async_add(kid, cid, "kid")
    kws = await _ws(hass, hass_ws_client, kid)
    assert (await _call(kws, type="clan_radar/clans", action="invite", clan=cid))["error"]["code"] == "not_allowed"
    assert fl.clans.card_info(kid)["clans"][0]["can_invite"] is False
    assert fl.clans.card_info(dad)["clans"][0]["can_invite"] is False   # an Adult doesn't invite another home
    assert fl.clans.card_info(mom)["clans"][0]["can_invite"] is True
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    assert await _sync(client, path, 1, [{"rid": ANN, "name": "Ann"}]) == 200
    assert (await _call(kws, type="clan_radar/clans", action="end_link", clan=cid, link=lid))["error"]["code"] == "not_allowed"
    assert (await _call(kws, type="clan_radar/clans", action="remove_remote", person=_pid(path, ANN)))["error"]["code"] == "not_allowed"
    assert fl.clans.card_info(kid)["clans"][0]["links"][0]["can_remove"] is False
    assert fl.clans.card_info(dad)["clans"][0]["links"][0]["can_remove"] is True
    assert fl.clans.clans[cid]["links"]
    dws = await _ws(hass, hass_ws_client, dad)
    assert (await _call(dws, type="clan_radar/clans", action="remove_remote", person=_pid(path, ANN)))["success"]
    assert not fl.clans.clans[cid]["links"] and not fl.clans.people


async def test_newest_reading_is_there_before_the_history_is_saved(hass, hass_client_no_auth, home):
    """Seen on two real homes: the map asked while the points were being saved, and showed someone without a battery."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins")
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    seen_at_write = []
    real = fl.db.add_many

    def spy(member, rows):
        seen_at_write.append((fl.clans.people.get(member) or {}).get("last", {}).get("batt"))
        return real(member, rows)

    fl.db.add_many = spy
    assert await _sync(client, path, 1, [{"rid": ANN, "name": "Ann", "snap": {"place": "home"},
                                          "points": [{"tst": int(time.time()) - 5, "lat": 41.0, "lon": -82.0, "batt": 64}]}]) == 200
    assert seen_at_write == [64]


async def test_a_new_link_says_connecting_until_the_other_home_is_heard(hass, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    link = fl.clans.clans[cid]["links"][lid]

    def waiting():
        return next(c for c in fl.clans.card_info(dad)["clans"] if c["id"] == cid)["links"][0]["waiting"]

    link["ok_at"] = time.time()   # ours getting through doesn't bring their people here
    assert waiting() is True
    link["at"] = time.time() - 3600
    assert waiting() is False     # never heard: it doesn't say Connecting for ever
    link["at"] = time.time()
    assert await _sync(client, path, 1, []) == 200   # their home shares nobody yet, but it's connected
    assert waiting() is False


def _welcome(cid, other, their, v=2):
    return {"d": clan_wire.seal(KEY, {"t": "welcome", "v": v, "home": other.id, "cid": cid, "name": "Cousins", "url": their})}


async def _post_on(client, link, msg):
    """What a home we joined sends us on that link."""
    r = await client.post("/api/webhook/" + link["hook"], json={"d": clan_wire.seal(link["key"], msg)})
    return r.status


async def test_a_clan_can_be_a_triangle(hass, hass_client_no_auth, home, aioclient_mock):
    """Found testing three homes on 0.9.9b2: a home in the clan through one home also joined through another, and everyone
    passed around the loop came back as a new copy each time. With signed, numbered lists, each person is here once
    whichever way their home's list comes, and a home that goes is gone."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid_b, path_b = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    b, cc = LINKED[path_b][1], Other("C")
    other = "https://home-c.example/api/webhook/" + "c" * 48
    their = "https://home-c.example/api/webhook/" + "d" * 48
    aioclient_mock.post(other, json=_welcome(cid, cc, their))
    assert await fl.clans.async_join(dad, other + "#k=" + KEY, None) == cid
    c = fl.clans.clans[cid]
    (lid_c,) = set(c["links"]) - {lid_b}
    link_c = c["links"][lid_c]
    assert link_c["home"] == cc.id and set(c["people"]) == {"dad"}
    ann, cat = {"rid": ANN, "name": "Ann"}, {"rid": "clan_" + "c3" * 6, "name": "Cat"}
    c_list = cc.doc(cid, [cat])
    # B sends its own list and C's (B is linked to C too); C sends its own and B's.
    assert await _sync(client, path_b, 1, [ann], more=(c_list,)) == 200
    b_list = b.doc(cid, [ann])
    assert await _post_on(client, link_c, {"t": "sync", "v": 2, "home": cc.id, "seq": 1, "name": "Cousins", "named_at": 1,
                                           "homes": [c_list, b_list], "points": []}) == 200
    names = sorted(p["name"] for p in fl.clans.people.values())
    assert names == ["Ann", "Cat"]
    assert sorted(c["homes"][cc.id]["via"]) == sorted([lid_b, lid_c])
    assert fl.clans.people[person_id(cid, cc.id, cat["rid"])]["link"] == lid_c   # straight from their home when we can
    # Our own list, come back round, is never taken for someone else's.
    await fl.clans._send_one(cid, c, lid_b, c["links"][lid_b])
    ours = sent[-1][1]["homes"][0]
    assert await _sync(client, path_b, 2, [ann], more=(c_list, ours)) == 200
    assert sorted(p["name"] for p in fl.clans.people.values()) == ["Ann", "Cat"]
    # An older copy of C's list that comes the long way round doesn't undo a newer one.
    newer = cc.doc(cid, [cat, {"rid": "clan_" + "c4" * 6, "name": "Cody"}])
    assert await _post_on(client, link_c, {"t": "sync", "v": 2, "home": cc.id, "seq": 2, "name": "Cousins", "named_at": 1,
                                           "homes": [newer], "points": []}) == 200
    assert await _sync(client, path_b, 3, [ann], more=(c_list,)) == 200
    assert sorted(p["name"] for p in fl.clans.people.values()) == ["Ann", "Cat", "Cody"]
    # B stops naming C: C still comes straight. Then C's link ends: nobody names C any more, so C and its people go.
    assert await _sync(client, path_b, 4, [ann]) == 200
    assert c["homes"][cc.id]["via"] == [lid_c] and len(fl.clans.people) == 3
    await fl.clans.async_end_link(None, cid, lid_c)
    assert cc.id not in c["homes"] and sorted(p["name"] for p in fl.clans.people.values()) == ["Ann"]


async def test_a_home_that_left_stays_gone(hass, hass_client_no_auth, home):
    """A home that left says so in a signed last list. An older list of it, still going round, doesn't bring it back."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid_b, path_b = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    cc = Other("C")
    old = cc.doc(cid, [{"rid": ANN, "name": "Ann"}])
    assert await _sync(client, path_b, 1, [], more=(old,)) == 200
    assert [p["name"] for p in fl.clans.people.values()] == ["Ann"]
    assert await _sync(client, path_b, 2, [], more=(cc.doc(cid, [], left=True),)) == 200
    assert not fl.clans.people and fl.clans.clans[cid]["homes"][cc.id]["left"]
    assert await _sync(client, path_b, 3, [], more=(old,)) == 200
    assert not fl.clans.people
    # The last list is passed on, so the homes linked through us know too.
    _c2, lid_d, _p = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    c = fl.clans.clans[cid]
    await fl.clans._send_one(cid, c, lid_d, c["links"][lid_d])
    assert any(d["home"] == cc.id and d["left"] for d in sent[-1][1]["homes"])


async def test_a_home_not_heard_of_goes_quiet_then_goes(hass, hass_client_no_auth, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid_b, path_b = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    _c2, lid_d, _p = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    cc = Other("C")
    assert await _sync(client, path_b, 1, [], more=(cc.doc(cid, [{"rid": ANN, "name": "Ann", "snap": {"place": "home",
                                                                                                    "pin": {"lat": 1, "lon": 2}}}]),)) == 200
    c, pid = fl.clans.clans[cid], person_id(cid, cc.id, ANN)
    held = c["homes"][cc.id]
    held["fresh_at"] = time.time() - STALE_S - 60
    st = next(s for s in fl.clans.card_info(dad)["clan_states"] if s["attributes"]["member_id"] == pid)
    assert st["attributes"]["fl_unreachable"] and st["attributes"]["fl_home"] == "C"
    await fl.clans._send_one(cid, c, lid_d, c["links"][lid_d])
    # Still named, by its version only: a home further away keeps it (marked can't be reached) until FORGET_S, instead of
    # dropping it and its history half an hour after it went quiet. Its list isn't sent again.
    named = [d for d in sent[-1][1]["homes"] if d["home"] == cc.id]
    assert named == [{"home": cc.id, "ver": held["ver"]}]
    held["fresh_at"] = time.time() - FORGET_S - 60
    assert await _sync(client, path_b, 2, []) == 200
    assert cc.id not in c["homes"] and pid not in fl.clans.people


async def test_a_home_on_another_version_is_told_to_update(hass, hass_client_no_auth, home, aioclient_mock):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    inv = await fl.clans.async_invite(mom, cid)
    url, secret = clan_wire.parse_invite_link(inv["link"])
    client = await hass_client_no_auth()
    old_hello = {"t": "hello", "url": "https://home-b.example/api/webhook/" + "b" * 48, "key": KEY}
    r = await client.post(url.split("home-a.example")[1], json={"d": clan_wire.seal(secret, old_hello)})
    assert r.status == 426 and not fl.clans.clans[cid]["links"]
    assert fl.clans.clans[cid]["invites"]   # still there: they can update and use it
    other = "https://home-c.example/api/webhook/" + "c" * 48
    their = "https://home-c.example/api/webhook/" + "d" * 48
    aioclient_mock.post(other, json=_welcome(cid, Other(), their, v=None))
    with pytest.raises(Refused) as err:
        await fl.clans.async_join(dad, other + "#k=" + KEY, None)
    assert err.value.code == "update_needed"
    assert [m["t"] for u, m in sent if u == their] == ["bye"]


async def test_clans_from_the_test_builds_are_cleared(hass, home):
    """0.9.9b clans can't talk to this version, and were never in a release: they're deleted on the first start."""
    fl, mom, dad, kid, sent = home
    fl.data["clans"] = {"0" * 16: {"name": "Old", "people": {}, "links": {}, "invites": {}}}
    fl.data["clan_people"] = {"clan_" + "1" * 12: {"clan": "0" * 16, "link": "x", "rid": ANN, "name": "Ann"}}
    fl.data.pop("clan_wire")
    home_id = fl.clans.home["id"]
    await fl.async_save()
    assert await hass.config_entries.async_reload(fl.entry.entry_id)
    await hass.async_block_till_done()
    fl2 = hass.data[DOMAIN]
    assert fl2.clans.clans == {} and fl2.clans.people == {} and fl2.data["clan_wire"] == 2
    assert fl2.clans.home["id"] == home_id   # the home's key stays


async def test_a_home_cut_off_from_its_clan_can_join_it_again(hass, hass_client_no_auth, home, aioclient_mock):
    """Found testing 0.9.9b3: a home whose only link ended keeps the clan with no links, and was refused as already in it.
    Then 0.9.9b4 let it join, but replaced the clan with a new one holding only the person who joined: everyone else in it
    here, kids' OKs and open invites were lost."""
    from homeassistant.components import webhook

    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    await fl.clans.async_add(mom, cid, "grandpa")
    await fl.clans.async_add(kid, cid, "kid")
    await fl.clans.async_approve(mom, cid, "kid")
    client, lid, _path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    inv = await fl.clans.async_invite(mom, cid)
    hook = clan_wire.parse_invite_link(inv["link"])[0].rsplit("/", 1)[1]
    await fl.clans.async_end_link(None, cid, lid)
    before = fl.clans.clans[cid]
    assert before["links"] == {} and set(before["people"]) == {"dad", "grandpa", "kid"}
    other = "https://home-c.example/api/webhook/" + "c" * 48
    their = "https://home-c.example/api/webhook/" + "d" * 48
    aioclient_mock.post(other, json=_welcome(cid, Other(), their))
    assert await fl.clans.async_join(dad, other + "#k=" + KEY, None) == cid
    c = fl.clans.clans[cid]
    (new,) = c["links"].values()
    assert new["url"] == their
    assert c is before and set(c["people"]) == {"dad", "grandpa", "kid"}   # everyone here is still in it
    assert c["people"]["kid"]["ok"] is True and c["people"]["grandpa"]["ok"] is True
    assert hook in c["invites"] and hook in hass.data[webhook.DOMAIN]     # the open invite still works
    assert not [m for u, m in sent if u == their and m["t"] == "bye"]


async def test_a_person_dropped_twice_at_once_is_no_error(hass, hass_client_no_auth, home):
    """Found testing 0.9.9b2: deleting a clan while a sync dropped the same person failed with a KeyError."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    bob = "clan_" + "b2" * 6
    people = [{"rid": r, "name": n, "kid": False} for r, n in ((ANN, "Ann"), (bob, "Bob"))]
    assert await _sync(client, path, 1, people) == 200
    assert len(fl.clans.people) == 2
    real = fl.db.delete_member
    def meanwhile(pid):   # while the first delete waits, a sync drops everyone too
        for other in list(fl.clans.people):
            fl.clans.people.pop(other, None)
        return real(pid)
    fl.db.delete_member = meanwhile
    try:
        await fl.clans.async_delete(dad, cid)
    finally:
        fl.db.delete_member = real
    assert cid not in fl.clans.clans and fl.clans.people == {}


async def test_a_quiet_home_two_links_away_is_kept_until_it_is_forgotten(hass, hass_client_no_auth, home):
    """Found reviewing v2: a home that went quiet wasn't passed on, so a home two links away dropped it with its history after
    30 minutes, not after FORGET_S. Here we're that far home: B names C by version only once C is quiet."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid_b, path_b = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    cc = Other("C")
    first = cc.doc(cid, [{"rid": ANN, "name": "Ann", "snap": {"place": "home", "pin": {"lat": 1, "lon": 2}}}])
    assert await _sync(client, path_b, 1, [], more=(first,)) == 200
    pid = person_id(cid, cc.id, ANN)
    c = fl.clans.clans[cid]
    c["homes"][cc.id]["fresh_at"] = time.time() - STALE_S - 60
    assert await _sync(client, path_b, 2, [], more=({"home": cc.id, "ver": first["ver"]},)) == 200
    assert pid in fl.clans.people and cc.id in c["homes"]           # kept, and the map says they can't be reached
    st = next(s for s in fl.clans.card_info(dad)["clan_states"] if s["attributes"]["member_id"] == pid)
    assert st["attributes"]["fl_unreachable"]
    c["homes"][cc.id]["fresh_at"] = time.time() - FORGET_S - 60
    assert await _sync(client, path_b, 3, [], more=({"home": cc.id, "ver": first["ver"]},)) == 200
    assert pid not in fl.clans.people and cc.id not in c["homes"]   # forgotten after FORGET_S
    assert FORGET_S == 30 * 86400


async def test_homes_that_left_dont_take_a_place(hass, hass_client_no_auth, home, monkeypatch):
    """Homes that left are kept for FORGET_S so an old copy can't bring them back, but a new home can still come in."""
    from custom_components.clan_radar import clans as clans_mod

    monkeypatch.setattr(clans_mod, "MAX_HOMES", 2)
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    client, lid_b, path_b = await _link_other_home(hass, hass_client_no_auth, fl, cid, dad)
    c1, c2 = Other("C1"), Other("C2")
    gone = c1.doc(cid, [], left=True)
    assert await _sync(client, path_b, 1, [], more=(gone,)) == 200
    assert await _sync(client, path_b, 2, [], more=(gone, c2.doc(cid, [{"rid": ANN, "name": "Ann"}]))) == 200
    homes = fl.clans.clans[cid]["homes"]
    assert homes[c1.id]["left"] and c2.id in homes   # B, and C2 next to the one that left


async def test_a_home_shares_at_most_thirty_people_in_one_clan(hass, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    c = fl.clans.clans[cid]
    for i in range(clan_wire.MAX_PEOPLE - len(c["people"])):
        c["people"][f"filler{i}"] = {"ok": True}
    with pytest.raises(Refused) as err:
        await fl.clans.async_add(mom, cid, "grandpa")
    assert err.value.code == "too_many_people" and clan_wire.MAX_PEOPLE == 30


async def test_an_admin_names_this_home_for_other_homes(hass, hass_ws_client, hass_admin_user, home):
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(dad, "Cousins", None)
    c = fl.clans.clans[cid]
    ha_name = hass.config.location_name
    assert fl.clans.home_label() == clan_wire.clean_name(ha_name)
    with pytest.raises(Refused):
        await fl.clans.async_home_name(dad, "Dad's")           # not an admin
    await fl.clans.async_home_name(mom, "  The Smiths  ")
    assert fl.clans._my_doc(cid, c)["label"] == "The Smiths"   # the signed list carries it: a new version goes out
    assert fl.clans.card_info(mom)["home_name"] == "The Smiths" and fl.clans.card_info(dad)["home_name"] is None
    await fl.clans.async_home_name(mom, "")
    assert fl.clans._my_doc(cid, c)["label"] == clan_wire.clean_name(ha_name)   # back to Home Assistant's name
    ws = await hass_ws_client(hass)
    await ws.send_json({"id": 1, "type": "clan_radar/clans", "action": "home_name", "name": "Grandma's"})
    r = await ws.receive_json()
    assert r["success"] and r["result"]["home_name"] == "Grandma's"


def test_the_card_shows_the_other_homes_name():
    """#167: the name an admin sets reached the other home but the card still said "Another home"."""
    from pathlib import Path

    card = (Path(__file__).parents[1] / "custom_components/clan_radar/frontend/clan-radar.js").read_text(encoding="utf-8")
    assert "return homeName(s && s.attributes.fl_home);" in card   # "Another home" when empty or just "Home" (b12)
    chip = card[card.index("if (remote) chips.unshift("):][:200]
    assert "this._homeLabel(id)" in chip and "tr('Another home')" not in chip
    row = card[card.index("for (const lid of [...new Set(c.remote.map((r) => r.link))])"):][:700]
    assert "homeName(r.home)" in row
