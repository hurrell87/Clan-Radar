"""Clan levels (0.9.9b18): which clan rules a home keeps, beside WIRE (how messages look). A home below MIN_LEVEL is told
to update when it joins, and sharing with one already linked pauses until it updates, without deleting anything. Also
clans joined before 0.9.9b15, which weren't marked as joined, so whoever pasted the link counted as having started them."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from custom_components.clan_radar import clan_wire
from custom_components.clan_radar.clans import Refused
from custom_components.clan_radar.const import DOMAIN

from .test_clans import ANN, KEY, LINKED, Other, _link_other_home, _pid, _sync, _welcome, home  # noqa: F401 - home is the fixture

pytestmark = pytest.mark.usefixtures("home")

APP = json.loads((Path(__file__).parents[1] / "custom_components/clan_radar/manifest.json").read_text())["version"]


def test_what_another_home_says_is_read_carefully():
    assert clan_wire.level_of({}) == 2                       # before levels
    assert clan_wire.level_of({"lv": 3}) == 3
    for bad in (True, "3", 1, 0, 100, 2.5, None):
        assert clan_wire.level_of({"lv": bad}) == 2, bad
    assert clan_wire.app_of({"app": "0.9.9b18"}) == "0.9.9b18" and clan_wire.app_of({"app": "0.10.1"}) == "0.10.1"
    for bad in ("<b>1</b>", "1", "x.y", "0.9.9b18 " * 3, 9, None):
        assert clan_wire.app_of({"app": bad}) == "", bad
    assert clan_wire.LEVEL_FROM[clan_wire.LEVEL] and clan_wire.MIN_LEVEL in clan_wire.LEVEL_FROM


async def test_hello_welcome_and_sync_say_the_level_and_version(hass, hass_client_no_auth, home, aioclient_mock):
    fl, mom, dad, kid, sent = home
    assert fl.clans.app == APP
    cid = await fl.clans.async_create(mom, "Cousins", None)
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, mom)
    c = fl.clans.clans[cid]
    assert (c["links"][lid]["lv"], c["links"][lid]["app"]) == (2, "")   # the test's other home says neither
    await fl.clans._send_one(cid, c, lid, c["links"][lid])
    msg = sent[-1][1]
    assert (msg["t"], msg["v"], msg["lv"], msg["app"]) == ("sync", 2, clan_wire.LEVEL, APP)
    # Joining another home's clan: the hello says it, and the link keeps what the welcome said.
    other = "https://home-c.example/api/webhook/" + "c" * 48
    their = "https://home-c.example/api/webhook/" + "d" * 48
    welcome = _welcome("0123456789abcdef", Other("C"), their)
    body = clan_wire.unseal(KEY, welcome["d"])
    aioclient_mock.post(other, json={"d": clan_wire.seal(KEY, {**body, "lv": 3, "app": "0.9.9b19"})})
    j = await fl.clans.async_join(mom, other + "#k=" + KEY, "grandpa")
    (link,) = fl.clans.clans[j]["links"].values()
    assert (link["lv"], link["app"]) == (3, "0.9.9b19")
    hello = clan_wire.unseal(KEY, aioclient_mock.mock_calls[-1][2]["d"])
    assert (hello["t"], hello["lv"], hello["app"]) == ("hello", clan_wire.LEVEL, APP)
    info = {k["id"]: k for k in next(x for x in fl.clans.card_info(mom)["clans"] if x["id"] == j)["links"]}
    assert info[next(iter(fl.clans.clans[j]["links"]))]["app"] == "0.9.9b19"


async def test_a_home_below_the_minimum_is_told_to_update(hass, hass_client_no_auth, home, aioclient_mock, monkeypatch):
    monkeypatch.setattr(clan_wire, "MIN_LEVEL", 3)
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(mom, "Cousins", None)
    inv = await fl.clans.async_invite(mom, cid)
    url, secret = clan_wire.parse_invite_link(inv["link"])
    client = await hass_client_no_auth()
    hello = {"t": "hello", "v": 2, "home": Other().id, "url": "https://home-b.example/api/webhook/" + "b" * 48, "key": KEY}
    r = await client.post(url.split("home-a.example")[1], json={"d": clan_wire.seal(secret, hello)})
    assert r.status == 426 and (await r.json())["min"] == clan_wire.LEVEL_FROM[3]
    assert not fl.clans.clans[cid]["links"] and fl.clans.clans[cid]["invites"]   # the invite stays for after they update
    # Joining a home below the minimum: refused, and that home is told to drop the link it made.
    other = "https://home-c.example/api/webhook/" + "c" * 48
    their = "https://home-c.example/api/webhook/" + "d" * 48
    aioclient_mock.post(other, json=_welcome("0123456789abcdef", Other("C"), their))
    with pytest.raises(Refused) as err:
        await fl.clans.async_join(mom, other + "#k=" + KEY, "grandpa")
    assert err.value.code == "update_needed"
    assert [m["t"] for u, m in sent if u == their] == ["bye"]


async def test_sharing_with_a_home_below_the_minimum_pauses_until_it_updates(hass, hass_client_no_auth, home, monkeypatch):
    """A later version raises MIN_LEVEL: a home already linked that's still older isn't cut off or deleted. Nothing goes
    either way until it updates, and then everything goes again."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(mom, "Cousins", "mom")
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, mom)
    c = fl.clans.clans[cid]
    assert await _sync(client, path, 1, [{"rid": ANN, "name": "Ann"}]) == 200
    assert _pid(path, ANN) in fl.clans.people
    monkeypatch.setattr(clan_wire, "MIN_LEVEL", 3)
    bob = "clan_" + "b0" * 6
    assert await _sync(client, path, 2, [{"rid": ANN, "name": "Ann"}, {"rid": bob, "name": "Bob"}]) == 200
    assert c["links"][lid]["paused"] and lid in c["links"]
    assert _pid(path, ANN) in fl.clans.people and _pid(path, bob) not in fl.clans.people   # kept; nothing new taken
    n = len(sent)
    await fl.clans._send_one(cid, c, lid, c["links"][lid])
    assert len(sent) == n, "nothing goes to a home below the minimum"
    (link,) = next(x for x in fl.clans.card_info(mom)["clans"] if x["id"] == cid)["links"]
    assert link["paused"] and link["need"] == clan_wire.LEVEL_FROM[3]
    # It updates: its next sync says level 3, and sharing goes on both ways, our list in full under a new version.
    ver = fl.clans._my_doc(cid, c)["ver"]
    cid_, other = LINKED[path]
    msg = {**other.sync(cid, 3, [{"rid": ANN, "name": "Ann"}, {"rid": bob, "name": "Bob"}]), "lv": 3, "app": "0.9.9b18"}
    r = await client.post(path, json={"d": clan_wire.seal(KEY, msg)})
    assert r.status == 200
    assert not c["links"][lid].get("paused") and c["links"][lid]["app"] == "0.9.9b18"
    assert _pid(path, bob) in fl.clans.people
    await fl.clans._send_one(cid, c, lid, c["links"][lid])
    out = sent[-1][1]
    assert out["t"] == "sync" and "sig" in out["homes"][0] and out["homes"][0]["ver"] > ver


async def test_a_home_that_updated_hears_our_version_at_once(hass, hass_client_no_auth, home):
    """Nothing new goes until the next heartbeat (5 minutes). A home that comes back updated sends at once, and is
    answered at once: otherwise it showed the version from before, and a pause there lasted up to the heartbeat."""
    fl, mom, dad, kid, sent = home
    cid = await fl.clans.async_create(mom, "Cousins", "mom")
    client, lid, path = await _link_other_home(hass, hass_client_no_auth, fl, cid, mom)
    c = fl.clans.clans[cid]
    assert await _sync(client, path, 1, [{"rid": ANN, "name": "Ann"}]) == 200
    await fl.clans._send_one(cid, c, lid, c["links"][lid])
    assert await _sync(client, path, 2, [{"rid": ANN, "name": "Ann"}]) == 200
    n = len(sent)
    await fl.clans._send_one(cid, c, lid, c["links"][lid])
    assert len(sent) == n, "nothing new: nothing goes before the heartbeat"
    _cid, other = LINKED[path]
    msg = {**other.sync(cid, 3, [{"rid": ANN, "name": "Ann"}]), "lv": 3, "app": "0.9.9b18"}
    assert (await client.post(path, json={"d": clan_wire.seal(KEY, msg)})).status == 200
    await fl.clans._send_one(cid, c, lid, c["links"][lid])
    assert len(sent) == n + 1 and sent[-1][1]["app"] == APP


async def test_clans_joined_before_roles_are_marked_joined_on_update(hass, home, aioclient_mock):
    """0.9.9b14 and older didn't mark a clan joined with a link. After updating, whoever pasted the link counted as having
    started it: an Adult could rename or delete it for the whole home, and their leaving closed it here."""
    fl, mom, dad, kid, sent = home
    other = "https://home-b.example/api/webhook/" + "b" * 48
    their = "https://home-b.example/api/webhook/" + "c" * 48
    j = "0123456789abcdef"
    aioclient_mock.post(other, json=_welcome(j, Other("B"), their))
    assert await fl.clans.async_join(dad, other + "#k=" + KEY, None) == j
    mine = await fl.clans.async_create(dad, "Dad's", None)
    fl.clans.clans[mine]["links"]["x" * 16] = {**next(iter(fl.clans.clans[j]["links"].values())), "by": dad.id,
                                               "at": int(time.time()) + 600, "hook": "e" * 48}
    for c in fl.clans.clans.values():   # as 0.9.9b14 left them
        c.pop("joined", None)
    fl.data["clan_level"] = 2
    await fl.async_save()
    assert await hass.config_entries.async_reload(fl.entry.entry_id)
    await hass.async_block_till_done()
    fl2 = hass.data[DOMAIN]
    assert fl2.clans.clans[j]["joined"] is True and fl2.clans.clans[mine]["joined"] is False
    assert fl2.data["clan_level"] == 3
    assert not fl2.clans._started(dad, fl2.clans.clans[j]) and fl2.clans._started(dad, fl2.clans.clans[mine])
    with pytest.raises(Refused, match="not_allowed"):
        await fl2.clans.async_rename(dad, j, "Ours")
    # Only once: a clan started here later isn't looked at again.
    fl2.clans.clans[mine].pop("joined")
    await fl2.async_save()
    assert await hass.config_entries.async_reload(fl2.entry.entry_id)
    await hass.async_block_till_done()
    assert "joined" not in hass.data[DOMAIN].clans.clans[mine]


def test_paused_texts_are_in_every_language():
    root = Path(__file__).parents[1] / "custom_components/clan_radar/frontend"
    src = (root / "clan-radar.js").read_text(encoding="utf-8")
    keys = ["{home} needs a newer Clan Radar",
            "Sharing with that home in {clan} is paused until it updates to Clan Radar {need} or newer. Nothing is deleted."]
    for k in keys:
        assert f"tr('{k}'" in src, k
    for f in (root / "i18n").glob("*.json"):
        d = json.loads(f.read_text(encoding="utf-8"))
        for k in keys:
            assert d.get(k), (f.stem, k)
