"""Member photos: who may change them, what they're stored as, and the icon on notifications."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from homeassistant.components import webhook
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.clan_radar.const import DOMAIN
from custom_components.clan_radar.hub import ICON_HOOK_ID

CLIENT_ID = "https://example.com/app"
TRK = "device_tracker.clan_radar_{}"
GRANDMA = (51.5000, -0.1000)

IMG_A = "a" * 32
IMG_B = "b" * 32
PIC_A = f"/api/image/serve/{IMG_A}/512x512"
PIC_B = f"/api/image/serve/{IMG_B}/512x512"


# ---------- the family ----------
async def _setup(hass: HomeAssistant):
    assert await async_setup_component(hass, "http", {})
    entry = MockConfigEntry(domain=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    fl = hass.data[DOMAIN]
    return fl


def _person(hass: HomeAssistant, slug: str, user=None, trackers: list[str] | None = None, picture: str | None = None) -> None:
    attrs = {"device_trackers": trackers if trackers is not None else [TRK.format(slug)], "friendly_name": slug.title()}
    if user is not None:
        attrs["user_id"] = user.id
    if picture:
        attrs["entity_picture"] = picture
    hass.states.async_set(f"person.{slug}", "home", attrs)


def _images(hass: HomeAssistant, *ids: str):
    """The native image store, the bits Clan Radar reads."""
    store = SimpleNamespace(data={i: {"id": i} for i in ids}, deleted=[])
    async def _delete(image_id):
        store.data.pop(image_id, None)
        store.deleted.append(image_id)
    store.async_delete_item = _delete
    hass.data["image_upload"] = store
    return store


def _phone(hass: HomeAssistant, user, name: str):
    """A Home Assistant app on a phone that can get notifications."""
    slug = name.lower().replace(" ", "_")
    svc = f"mobile_app_{slug}"
    hook = f"hook_{slug}_{user.id[:6]}"
    MockConfigEntry(
        domain="mobile_app", title=name,
        data={"user_id": user.id, "webhook_id": hook, "device_name": name,
              "app_data": {"push_token": "t", "push_url": "https://example.com/push"}},
    ).add_to_hass(hass)
    notify = hass.data.setdefault("mobile_app", {}).setdefault("notify", SimpleNamespace(registered_targets={}))
    notify.registered_targets[svc] = hook
    return svc, async_mock_service(hass, "notify", svc)


@pytest.fixture
async def family(hass: HomeAssistant, hass_admin_user):
    """Mom is an admin. Dad and Kid are ordinary logins. Nana has no login at all."""
    fl = await _setup(hass)
    dad = await hass.auth.async_create_user("Dad", group_ids=["system-users"])
    kid = await hass.auth.async_create_user("Kid", group_ids=["system-users"])
    for name in ("Mom", "Dad", "Kid"):
        await fl.async_add_member(name, person=f"person.{name.lower()}")
    await fl.async_add_member("Nana")
    await hass.async_block_till_done()
    _person(hass, "mom", hass_admin_user)
    _person(hass, "dad", dad)
    _person(hass, "kid", kid)
    return SimpleNamespace(fl=fl, mom=hass_admin_user, dad=dad, kid=kid)


async def _ws(hass, hass_ws_client, user):
    refresh = await hass.auth.async_create_refresh_token(user, CLIENT_ID)
    return await hass_ws_client(hass, hass.auth.async_create_access_token(refresh))


async def _call(ws, **msg):
    await ws.send_json_auto_id(msg)
    return await ws.receive_json()


def _person_store(hass: HomeAssistant, *slugs: str):
    """The person storage collection, the bits Clan Radar reads: editable people with ids."""
    items = {s: {"id": s, "name": s.title(), "user_id": None, "device_trackers": [], "picture": None} for s in slugs}
    store = SimpleNamespace(items=items)
    store.async_items = lambda: list(items.values())

    async def _update(item_id, updates):
        # Home Assistant's update schema fills in an empty device_trackers list when the key is
        # missing, so a faithful mock does the same: updates must carry the list along.
        items[item_id].update({**updates, "device_trackers": updates.get("device_trackers", [])})
        return items[item_id]

    store.async_update_item = _update
    hass.data["person"] = SimpleNamespace(storage_collection=store)
    for s in slugs:
        st = hass.states.get(f"person.{s}")
        attrs = dict(st.attributes) if st else {}
        attrs.update({"id": s, "editable": True})
        hass.states.async_set(f"person.{s}", st.state if st else "home", attrs)
    return store


# ---------- write-through to the linked person ----------

async def test_setting_a_photo_keeps_the_persons_trackers(hass, hass_ws_client, family):
    """The person schema resets device_trackers missing from an update: the write must carry them."""
    _images(hass, IMG_A)
    store = _person_store(hass, "dad")
    store.items["dad"]["device_trackers"] = ["device_tracker.dads_pixel"]
    ws = await _ws(hass, hass_ws_client, family.dad)
    r = await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert r["success"], r
    assert store.items["dad"]["device_trackers"] == ["device_tracker.dads_pixel"]


# ---------- setting and clearing ----------

async def test_a_member_sets_their_own_photo(hass, hass_ws_client, family):
    _images(hass, IMG_A)
    ws = await _ws(hass, hass_ws_client, family.dad)
    r = await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert r["success"], r
    assert r["result"]["picture"] == PIC_A
    assert family.fl.members["dad"]["picture"] == PIC_A


async def test_a_photo_can_be_cleared(hass, hass_ws_client, family):
    store = _images(hass, IMG_A)
    ws = await _ws(hass, hass_ws_client, family.dad)
    assert (await _call(ws, type="clan_radar/picture", picture=PIC_A))["success"]
    r = await _call(ws, type="clan_radar/picture", picture="")
    assert r["success"], r
    assert "picture" not in family.fl.members["dad"]
    assert store.deleted == [IMG_A]


async def test_changing_the_photo_drops_the_old_upload(hass, hass_ws_client, family):
    store = _images(hass, IMG_A, IMG_B)
    ws = await _ws(hass, hass_ws_client, family.dad)
    await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert (await _call(ws, type="clan_radar/picture", picture=PIC_B))["success"]
    assert store.deleted == [IMG_A]
    assert IMG_B in store.data


async def test_a_login_cant_change_someone_else(hass, hass_ws_client, family):
    _images(hass, IMG_A)
    ws = await _ws(hass, hass_ws_client, family.kid)
    r = await _call(ws, type="clan_radar/picture", member="dad", picture=PIC_A)
    assert not r["success"]
    assert r["error"]["code"] == "not_allowed"
    assert "picture" not in family.fl.members["dad"]


async def test_an_admin_sets_a_photo_for_someone_without_a_login(hass, hass_ws_client, family):
    _images(hass, IMG_A)
    ws = await _ws(hass, hass_ws_client, family.mom)
    r = await _call(ws, type="clan_radar/picture", member="nana", picture=PIC_A)
    assert r["success"], r
    assert family.fl.members["nana"]["picture"] == PIC_A


async def test_an_admin_can_change_any_members_photo(hass, hass_ws_client, family):
    _images(hass, IMG_A)
    ws = await _ws(hass, hass_ws_client, family.mom)
    r = await _call(ws, type="clan_radar/picture", member="dad", picture=PIC_A)
    assert r["success"], r


async def test_only_uploaded_photos_count(hass, hass_ws_client, family):
    _images(hass, IMG_A)
    ws = await _ws(hass, hass_ws_client, family.dad)
    for bad in (
        "https://evil.example/face.jpg",
        "/local/face.jpg",
        f"/api/image/serve/{IMG_A}/64x64",
        "/api/image/serve/not-hex/512x512",
    ):
        r = await _call(ws, type="clan_radar/picture", picture=bad)
        assert not r["success"], bad
        assert r["error"]["code"] == "bad_picture"
    assert "picture" not in family.fl.members["dad"]


async def test_an_upload_that_isnt_there_is_refused(hass, hass_ws_client, family):
    _images(hass, IMG_A)  # IMG_B exists in no store
    ws = await _ws(hass, hass_ws_client, family.dad)
    r = await _call(ws, type="clan_radar/picture", picture=PIC_B)
    assert not r["success"]
    assert "picture" not in family.fl.members["dad"]


async def test_removing_a_member_frees_their_upload(hass, hass_ws_client, family):
    store = _images(hass, IMG_A)
    ws = await _ws(hass, hass_ws_client, family.mom)
    await _call(ws, type="clan_radar/picture", member="nana", picture=PIC_A)
    await family.fl.async_remove_member("nana", delete_history=True)
    assert store.deleted == [IMG_A]


# ---------- which photo a member uses ----------

def test_the_members_own_photo_wins_then_the_persons_then_the_icon(family, hass):
    fl = family.fl
    icon = webhook.async_generate_path(ICON_HOOK_ID)
    assert fl.photo_url("dad") == icon
    _person(hass, "dad", family.dad, picture="/api/person.jpg")
    assert fl.photo_url("dad") == "/api/person.jpg"
    fl.members["dad"]["picture"] = PIC_A
    assert fl.photo_url("dad") == PIC_A
    assert fl.photo_url("nobody") is None


# ---------- the icon ----------

async def test_the_icon_is_served_without_a_login(hass, hass_client_no_auth, family):
    client = await hass_client_no_auth()
    r = await client.get(webhook.async_generate_path(ICON_HOOK_ID))
    assert r.status == 200
    assert r.headers.get("Content-Type") == "image/png"
    assert (await r.read()).startswith(b"\x89PNG")


async def test_checkins_carry_the_photo_or_the_icon(hass, hass_ws_client, family):
    fl = family.fl
    store = _images(hass, IMG_A)
    kid_svc, kid_calls = _phone(hass, family.kid, "Kid Phone")
    mom_svc, mom_calls = _phone(hass, family.mom, "Mom Phone")
    fl.last["kid"] = {"tst": int(time.time()), "lat": GRANDMA[0], "lon": GRANDMA[1], "acc": 10}
    from custom_components.clan_radar import checkin
    await checkin.async_set_subscription(fl, family.mom, [mom_svc], "/family/map")
    ws = await _ws(hass, hass_ws_client, family.kid)
    await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert (await _call(ws, type="clan_radar/checkin", place="Grandma's"))["success"]
    await hass.async_block_till_done()
    icons = [c.data.get("data", {}).get("icon_url") for c in mom_calls]
    assert icons and icons[0] == PIC_A
    # No photo: the Clan Radar icon.
    fl.members["kid"].pop("picture")
    await _call(ws, type="clan_radar/checkin", place="Grandma's")
    await hass.async_block_till_done()
    icons = [c.data.get("data", {}).get("icon_url") for c in mom_calls]
    assert icons[-1] == webhook.async_generate_path(ICON_HOOK_ID)


async def test_a_linked_members_photo_is_written_to_their_person(hass, hass_ws_client, family):
    """The alert automations read entity_picture off the entity that fires them, so the photo of a
    member with a person of their own belongs on the person, not in Clan Radar's member data."""
    _images(hass, IMG_A)
    store = _person_store(hass, "dad")
    ws = await _ws(hass, hass_ws_client, family.dad)
    r = await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert r["success"], r
    assert store.items["dad"]["picture"] == PIC_A
    assert "picture" not in family.fl.members["dad"]


async def test_replacing_a_person_photo_drops_the_old_upload(hass, hass_ws_client, family):
    store = _images(hass, IMG_A, IMG_B)
    people = _person_store(hass, "dad")
    ws = await _ws(hass, hass_ws_client, family.dad)
    await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert (await _call(ws, type="clan_radar/picture", picture=PIC_B))["success"]
    assert people.items["dad"]["picture"] == PIC_B
    assert store.deleted == [IMG_A]


async def test_clearing_a_person_photo_drops_the_upload(hass, hass_ws_client, family):
    store = _images(hass, IMG_A)
    people = _person_store(hass, "dad")
    ws = await _ws(hass, hass_ws_client, family.dad)
    await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert (await _call(ws, type="clan_radar/picture", picture=""))["success"]
    assert people.items["dad"]["picture"] is None
    assert store.deleted == [IMG_A]


async def test_an_upload_shared_with_another_person_is_kept(hass, hass_ws_client, family):
    store = _images(hass, IMG_A)
    people = _person_store(hass, "dad", "mom")
    people.items["mom"]["picture"] = PIC_A  # mom uses the same upload, set some other way
    ws = await _ws(hass, hass_ws_client, family.dad)
    await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert (await _call(ws, type="clan_radar/picture", picture=""))["success"]
    assert store.deleted == [], "mom still points at it"


async def test_a_person_that_cant_be_edited_keeps_the_photo_on_the_member(hass, hass_ws_client, family):
    """A YAML person (not editable, or no storage id) can't hold the photo: it stays in member data."""
    _images(hass, IMG_A)
    _person_store(hass, "dad")
    st = hass.states.get("person.dad")
    hass.states.async_set("person.dad", "home", {**st.attributes, "id": "dad", "editable": False})
    ws = await _ws(hass, hass_ws_client, family.dad)
    r = await _call(ws, type="clan_radar/picture", picture=PIC_A)
    assert r["success"], r
    assert family.fl.members["dad"]["picture"] == PIC_A
