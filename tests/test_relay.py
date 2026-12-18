"""The connection service (clanradar.net), against a stand-in server: what it can reach, and what it gets to see."""
from __future__ import annotations

import asyncio
import base64
import json
import re

import aiohttp
import pytest
from aiohttp import web
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component

from custom_components.family_locator import config_flow, hub, relay
from custom_components.family_locator.const import DOMAIN
from custom_components.family_locator.crypto import decrypt_payload, encrypt_payload

CREDS = {"relay_enabled": True, "relay_installation_id": "ha-" + "a" * 24, "relay_token": "b" * 64}
HOME = ("41.1234", "82.5678")


class Service:
    """Plays clanradar.net: takes the connection, asks for pages and passes phones' messages on, and reads everything."""

    def __init__(self):
        self.ws, self.hooks, self.auth, self.seen, self.waiting, self.accounts = None, set(), None, [], {}, []
        self.up = asyncio.Event()
        self.down = False

    async def connect(self, request):
        if self.down:
            return web.Response(status=503)
        self.auth = request.headers.get("Authorization")
        self.ws = ws = web.WebSocketResponse()
        await ws.prepare(request)
        async for msg in ws:
            d = json.loads(msg.data)
            if d.get("type") == "sync_hooks":
                self.hooks = set(d["hooks"])
                await ws.send_json({"type": "sync_ack", "ok": True})
                self.up.set()
            else:
                d["body"] = base64.b64decode(d["body"]).decode()
                self.seen.append(d["body"])
                self.waiting.pop(d["id"]).set_result(d)
        return ws

    async def account(self, request):
        self.accounts.append(await request.json())
        return web.json_response({"installation_id": CREDS["relay_installation_id"], "tunnel_token": CREDS["relay_token"]}, status=201)

    async def ask(self, **req):
        rid = f"{len(self.seen):032x}"
        self.waiting[rid] = fut = asyncio.get_running_loop().create_future()
        body = req.pop("body", "")
        await self.ws.send_json({"id": rid, "body": base64.b64encode(body.encode()).decode(), "content_type": "application/json", **req})
        return await asyncio.wait_for(fut, 5)


@pytest.fixture
async def service(hass, aiohttp_server, monkeypatch, socket_enabled):
    s = Service()
    app = web.Application()
    app.router.add_get("/relay/v1/connect/{id}", s.connect)
    app.router.add_post("/relay/v1/households", s.account)
    app.router.add_post("/relay/v1/pair", s.account)
    srv = await aiohttp_server(app)
    origin = f"http://127.0.0.1:{srv.port}"
    for mod in (relay, hub, config_flow):
        monkeypatch.setattr(mod, "RELAY_ORIGIN", origin)
    s.origin = origin
    yield s
    for entry in hass.config_entries.async_entries(DOMAIN):
        await hass.config_entries.async_unload(entry.entry_id)
    if s.ws is not None:
        await s.ws.close()


async def _setup(hass, service, **data):
    assert await async_setup_component(hass, "http", {})
    await hass.config.async_update(latitude=float(HOME[0]), longitude=-float(HOME[1]))
    hass.states.async_set("zone.school", "0", {"friendly_name": "Secret School", "latitude": 41.9876, "longitude": -82.4321, "radius": 100})
    entry = MockConfigEntry(domain=DOMAIN, data={**CREDS, **data})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await asyncio.wait_for(service.up.wait(), 5)
    return entry, hass.data[DOMAIN]


def _hook(url):
    return re.search(r"/api/webhook/([^#]+)", url)[1]


async def test_a_phone_is_set_up_and_reports_without_the_service_reading_anything(hass, service):
    entry, fl = await _setup(hass, service)
    assert service.auth == "Bearer " + CREDS["relay_token"]
    other = await fl.async_add_member("Relay Leo")
    fl.last[other["id"]] = {"tst": 1_900_000_000, "lat": 43.21098, "lon": -80.12345, "acc": 5, "batt": 50, "vel": 0}
    m = await fl.async_add_member("Relay Ava")
    await hass.async_add_executor_job(fl.db.delete_member, m["id"])  # the test database is kept between runs
    inv = await fl.async_create_invite(m["id"])
    assert inv["url"].startswith(service.origin + "/api/webhook/fljoin_") and inv["url"].endswith("#k=" + m["enc_key"])

    page = await service.ask(hook=_hook(inv["url"]), method="GET")
    assert page["status"] == 200 and "Relay" in page["body"]
    assert service.origin + "/api/webhook/" + m["webhook_id"] in page["body"].replace("\\/", "/")

    loc = {"_type": "location", "lat": 44.55667, "lon": -81.77889, "tst": 1_900_000_100, "acc": 5}
    send = {"_type": "encrypted", "data": encrypt_payload(m["enc_key"], json.dumps(loc))}
    r = await service.ask(hook=m["webhook_id"], method="POST", body=json.dumps(send), user_agent="OwnTracks iOS")
    assert fl.last[m["id"]]["lat"] == 44.55667
    got = json.loads(decrypt_payload(m["enc_key"], json.loads(r["body"])["data"]))
    places = next(c for c in got if c.get("action") == "setWaypoints")["waypoints"]["waypoints"]
    assert {"Secret School", "+follow"} <= {p["desc"] for p in places}
    assert any(c.get("lat") == 43.21098 for c in got)  # the family's positions, for the phone only

    # Everything the service ever received, also with the setup link's hidden part decoded:
    everything = "\n".join(service.seen)
    for b in re.findall(r"inline=([A-Za-z0-9%+/=]+)", everything):
        from urllib.parse import unquote
        everything += base64.b64decode(unquote(b)).decode()
    for secret in (m["enc_key"], *HOME, "41.9876", "Secret School", "43.21098", "44.55667"):
        assert secret not in everything
    for mid in (m["id"], other["id"]):
        await fl.async_remove_member(mid)


async def test_unencrypted_phones_are_refused(hass, service):
    _, fl = await _setup(hass, service)
    other = await fl.async_add_member("Plain Leo")
    fl.last[other["id"]] = {"tst": 1_900_000_000, "lat": 43.21098, "lon": -80.12345, "acc": 5, "batt": 50, "vel": 0}
    m = await fl.async_add_member("Plain Ava")
    await fl.async_create_invite(m["id"])
    r = await service.ask(hook=m["webhook_id"], method="POST", body=json.dumps({"_type": "location", "lat": 1, "lon": 2, "tst": 1_900_000_000}))
    assert (r["status"], r["body"]) == (200, "[]")
    assert m["id"] not in fl.last and not m["connected"]
    r = await service.ask(hook=m["webhook_id"], method="POST", body=json.dumps({"_type": "status"}))
    assert "43.21098" not in r["body"]
    for mid in (m["id"], other["id"]):
        await fl.async_remove_member(mid)


async def test_the_service_reaches_nothing_else(hass, service):
    from homeassistant.components import webhook

    _, fl = await _setup(hass, service)
    called = []
    webhook.async_register(hass, "test", "x", "other_hook", lambda *a: called.append(1))
    webhook.async_register(hass, "test", "x", "flfm_secret", lambda *a: called.append(1))
    m = await fl.async_add_member("Reach Ava")
    for req in ({"hook": "other_hook", "method": "POST"}, {"hook": "flfm_secret", "method": "GET"}, {"hook": "../../api/states", "method": "GET"},
                {"hook": m["webhook_id"], "method": "GET"}, {"hook": m["webhook_id"], "method": "DELETE"}, {}):
        assert (await service.ask(**req))["status"] == 403
    for kind in ("web_snapshot", "web_card", "web_track", "web_driving"):
        r = await service.ask(type=kind, member=m["id"])
        assert json.loads(r["body"]) == {"enabled": False, "history": False, "members": []}
    assert not called
    await fl.async_remove_member(m["id"])
    await asyncio.sleep(1.5)
    assert m["webhook_id"] not in service.hooks


async def test_apple_sign_ins_never_use_the_service(hass, service):
    _, fl = await _setup(hass, service)
    with pytest.raises(HomeAssistantError, match="Find My needs"):
        await fl.async_check_relay(findmy=True)
    hass.config_entries.async_update_entry(fl.entry, options={"public_url": "https://own.example.com"})
    await hass.async_block_till_done()
    service.up.clear()
    fl = hass.data[DOMAIN]
    await fl.relay.async_ready()
    m = await fl.async_add_member("Apple Ava")
    inv = await fl.async_create_invite(m["id"], findmy_backup=True)
    assert inv["findmy_url"].startswith("https://own.example.com/api/webhook/flfm_")
    page = await service.ask(hook=_hook(inv["url"]), method="GET")
    assert "flfm_" not in page["body"]
    await fl.async_remove_member(m["id"])


async def test_links_wait_for_the_service(hass, service, monkeypatch):
    _, fl = await _setup(hass, service)
    await fl.relay.async_ready()
    service.down = True
    await service.ws.close()
    async with asyncio.timeout(5):
        while fl.relay.connected:
            await asyncio.sleep(0.01)
    monkeypatch.setattr(relay.asyncio, "timeout", lambda _s, t=asyncio.timeout: t(0.05))
    m = await fl.async_add_member("Wait Ava")
    key = m.get("enc_key")
    with pytest.raises(HomeAssistantError, match="can't be reached"):
        await fl.async_create_invite(m["id"])
    assert m.get("enc_key") == key  # nothing changed for a phone that's already set up
    await fl.async_remove_member(m["id"])


async def test_it_connects_again_after_a_drop(hass, service):
    _, fl = await _setup(hass, service)
    service.up.clear()
    await service.ws.close()
    await asyncio.wait_for(service.up.wait(), 6)
    await fl.relay.async_ready()


async def test_setting_up_an_account(hass, service):
    start = lambda: hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})  # noqa: E731
    r = await start()
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"next_step_id": "relay_new"})
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"name": "Us", "email": "a@b.c", "password": "short"})
    assert r["errors"] == {"base": "bad_registration"} and not service.accounts
    r = await hass.config_entries.flow.async_configure(r["flow_id"], {"name": "Us", "email": "a@b.c", "password": "long-enough-pass"})
    assert r["type"] == "create_entry" and r["data"] == CREDS  # no email or password kept
    sent = service.accounts[0]
    assert (sent["name"], sent["email"], sent["password"]) == ("Us", "a@b.c", "long-enough-pass")
    await hass.async_block_till_done()

    # Turn it off for your own address, then on again: the account is kept, and so are the other settings.
    entry = r["result"]
    async def choose(*steps, data=None):
        f = await hass.config_entries.options.async_init(entry.entry_id)
        for s in steps:
            f = await hass.config_entries.options.async_configure(f["flow_id"], {"next_step_id": s})
        if data is not None:
            f = await hass.config_entries.options.async_configure(f["flow_id"], data)
        await hass.async_block_till_done()
        return f
    await choose("connection", "direct", data={"public_url": "https://own.example.com"})
    assert hass.data[DOMAIN].relay is None
    assert (await hass.data[DOMAIN].async_public_url("x")).startswith("https://own.example.com/")
    await choose("connection", "relay_on")
    assert hass.data[DOMAIN].relay is not None and len(service.accounts) == 1
    await choose("settings", data={"retention_days": 30, "move_speed_mph": 15, "crash_check": True, "speeding_mph": 80, "sidebar": True})
    assert hass.data[DOMAIN].relay is not None and entry.options["retention_days"] == 30


def test_only_our_own_server():
    from custom_components.family_locator.const import RELAY_ORIGIN
    assert RELAY_ORIGIN == "https://clanradar.net"
