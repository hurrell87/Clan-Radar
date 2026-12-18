"""The optional Clan Radar connection service (clanradar.net), for families without their own remote access.

Home Assistant keeps one outgoing connection open, and the service passes phones' requests through it, so nothing has
to be opened on the family's router. By Albert Taylor (github.com/Tasumin), adapted for Clan Radar.

What the service can and can't do:
  - It only reaches the phones' own secret addresses and open setup links, nothing else in Home Assistant.
  - Locations, saved places and the family's positions sent back to phones are always encrypted between the phone and
    Home Assistant. Anything that isn't is refused here (see `via_relay` in hub.py).
  - The encryption key is in the setup link after the "#", which browsers never send to a server.
  - Apple sign-ins for Find My never go through it.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import secrets
import time
from typing import TYPE_CHECKING, Any

import aiohttp

from homeassistant.components import webhook
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.util.aiohttp import MockRequest

from .const import CONF_RELAY_ENABLED, CONF_RELAY_ID, CONF_RELAY_TOKEN, RELAY_ORIGIN

if TYPE_CHECKING:
    from .hub import FamilyLocator

_LOGGER = logging.getLogger(__name__)

SOURCE = "clan_radar_relay"
MAX_BODY = 65536
RETRY_MAX = 60
_ID = re.compile(r"ha-[a-f0-9]{24}")
_TOKEN = re.compile(r"[a-f0-9]{64}")
_CODE = re.compile(r"[a-f0-9]{24}")
_MEMBER_HOOK = re.compile(r"[a-f0-9]{48}")


class RelayError(HomeAssistantError):
    """The service said no, or gave an answer that makes no sense."""


# ---------- signing up ----------
async def _identity(hass: HomeAssistant) -> dict[str, str]:
    """This Home Assistant's own id for the service. Kept apart, so adding Clan Radar again finds the same account."""
    store: Store[dict[str, str]] = Store(hass, 1, "family_locator.relay_identity", private=True)
    if not (ident := await store.async_load()):
        ident = {"uid": secrets.token_hex(16), "secret": secrets.token_hex(32)}
        await store.async_save(ident)
    return ident


async def _post(hass: HomeAssistant, path: str, data: dict[str, Any]) -> dict[str, Any]:
    async with async_get_clientsession(hass).post(
        f"{RELAY_ORIGIN}/relay/v1/{path}", json={**data, **await _identity(hass)},
        timeout=aiohttp.ClientTimeout(total=20), allow_redirects=False,
    ) as r:
        if r.status not in (200, 201):
            raise RelayError(f"The connection service answered {r.status}")
        got = await r.json()
    iid, token = str(got.get("installation_id", "")), str(got.get("tunnel_token", ""))
    if not _ID.fullmatch(iid) or not _TOKEN.fullmatch(token):
        raise RelayError("The connection service gave an answer that makes no sense")
    return {CONF_RELAY_ENABLED: True, CONF_RELAY_ID: iid, CONF_RELAY_TOKEN: token}


async def async_register(hass: HomeAssistant, name: str, email: str, password: str) -> dict[str, Any]:
    """Make a household account. The password goes to the service once and isn't kept in Home Assistant."""
    return await _post(hass, "households", {"name": name.strip(), "email": email.strip(), "password": password})


async def async_pair(hass: HomeAssistant, code: str) -> dict[str, Any]:
    """Connect to an account made earlier, with a one-time code (or none, if this Home Assistant was connected before)."""
    code = code.strip().lower()
    if code and not _CODE.fullmatch(code):
        raise RelayError("That isn't a connection code")
    return await _post(hass, "pair", {"code": code})


# ---------- the connection ----------
def relay_settings(entry: Any) -> dict[str, Any] | None:
    s = {**entry.data, **entry.options}
    if not s.get(CONF_RELAY_ENABLED):
        return None
    if not _ID.fullmatch(str(s.get(CONF_RELAY_ID, ""))) or not _TOKEN.fullmatch(str(s.get(CONF_RELAY_TOKEN, ""))):
        _LOGGER.error("Clan Radar's connection details are damaged. Connect again in its settings")
        return None
    return s


class RelayClient:
    def __init__(self, fl: FamilyLocator, settings: dict[str, Any]) -> None:
        self.fl = fl
        self._url = f"ws{RELAY_ORIGIN[4:]}/relay/v1/connect/{settings[CONF_RELAY_ID]}"
        self._token = settings[CONF_RELAY_TOKEN]
        self.connected = False
        self._known: set[str] = set()
        self._changed = asyncio.Event()

    def start(self) -> None:
        self.fl.entry.async_create_background_task(self.fl.hass, self._run(), "clan_radar_relay")

    def hooks(self) -> set[str]:
        """The only addresses the service may reach: each phone's own, and setup links that still work."""
        now = time.time()
        return {m["webhook_id"] for m in self.fl.members.values() if _MEMBER_HOOK.fullmatch(m.get("webhook_id", ""))} | {
            f"fljoin_{t}" for t, inv in self.fl.data["invites"].items()
            if inv["expires"] > now and not inv.get("used") and inv["member"] in self.fl.members
        }

    async def async_ready(self, *hooks: str) -> None:
        """Wait until the service knows these addresses, so a new setup link works the moment it's sent."""
        try:
            async with asyncio.timeout(10):
                while not (self.connected and self._known.issuperset(hooks)):
                    self._changed.clear()
                    await self._changed.wait()
        except TimeoutError:
            raise HomeAssistantError(
                "Clan Radar's connection service can't be reached right now. Check your internet connection and try again."
            ) from None

    async def _run(self) -> None:
        delay, warned = 1, False
        session = async_get_clientsession(self.fl.hass)
        while True:
            try:
                async with session.ws_connect(
                    self._url, headers={"Authorization": f"Bearer {self._token}"}, heartbeat=20, max_msg_size=MAX_BODY * 4,
                ) as ws:
                    if await self._serve(ws):
                        delay, warned = 1, False
            except asyncio.CancelledError:
                raise
            except Exception as err:  # noqa: BLE001 - whatever went wrong, keep trying: phones depend on it
                if not warned:
                    warned = True
                    _LOGGER.warning("Clan Radar's connection service can't be reached (%s %s). Trying again",
                                    type(err).__name__, getattr(err, "status", ""))
            finally:
                self.connected = False
                self._known = set()
            await asyncio.sleep(delay + secrets.randbelow(1000) / 1000)
            delay = min(RETRY_MAX, delay * 2)

    async def _serve(self, ws: aiohttp.ClientWebSocketResponse) -> bool:
        """Answer requests until the connection closes. True if it ever worked."""
        sent: set[str] | None = None
        worked = False
        while not ws.closed:
            if (hooks := self.hooks()) != sent:
                await ws.send_json({"type": "sync_hooks", "hooks": sorted(hooks)})
                sent = hooks
            try:
                msg = await ws.receive(timeout=1)
            except TimeoutError:
                continue
            if msg.type is not aiohttp.WSMsgType.TEXT:
                break
            try:
                req = json.loads(msg.data)
            except ValueError:
                continue
            if not isinstance(req, dict):
                continue
            if req.get("type") == "sync_ack":
                if not req.get("ok"):
                    raise RelayError("The connection service refused this Home Assistant")
                worked = self.connected = True
                self._known = set(sent)
                self._changed.set()
                continue
            status, body, ctype = await self._answer(req)
            await ws.send_json({"id": req.get("id"), "status": status, "content_type": ctype,
                                "body": base64.b64encode(body).decode()})
        return worked

    async def _answer(self, req: dict[str, Any]) -> tuple[int, bytes, str]:
        if str(req.get("type", "")).startswith("web_"):
            # The service's web page asks for names and locations it could read. Clan Radar never gives those out.
            return 200, b'{"enabled":false,"history":false,"members":[]}', "application/json"
        hook, method = str(req.get("hook", "")), str(req.get("method", ""))
        allowed = ("GET", "HEAD") if hook.startswith("fljoin_") else ("POST", "PUT")
        if hook not in self.hooks() or method not in allowed:
            return 403, b"", "text/plain"
        try:
            content = base64.b64decode(req.get("body") or "", validate=True)
        except (binascii.Error, TypeError, ValueError):
            return 400, b"", "text/plain"
        if len(content) > MAX_BODY:
            return 413, b"", "text/plain"
        headers = {"Content-Type": req.get("content_type"), "User-Agent": req.get("user_agent"),
                   "Accept-Language": req.get("accept_language")}
        request = MockRequest(content=content, mock_source=SOURCE, method=method, query_string=str(req.get("query") or ""),
                              headers={k: str(v) for k, v in headers.items() if v})
        try:
            r = await webhook.async_handle_webhook(self.fl.hass, hook, request)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Clan Radar couldn't answer a phone")
            return 500, b"", "text/plain"
        body = r.body if isinstance(r.body, bytes) else (r.text or "").encode() if r.body is not None else b""
        return r.status, body, r.content_type


def via_relay(request: Any) -> bool:
    return getattr(request, "mock_source", None) == SOURCE
