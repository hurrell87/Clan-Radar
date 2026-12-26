"""Charging comes from whichever app knew it last: OwnTracks or the Home Assistant app on the same phone.

A phone parked at home can go hours without an OwnTracks report. The Home Assistant app tells when the charger is
plugged in or pulled out, so a phone taken off its charger must not keep saying "charging".
"""

from __future__ import annotations

import time

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.clan_radar import findmy

from .test_sources import _setup

STATE = "sensor.pop_phone_battery_state"
LEVEL = "sensor.pop_phone_battery_level"
OURS = "sensor.clan_radar_pop_battery_level"
TRACKER = "device_tracker.clan_radar_pop"
HOUR = 3600


class Phone:
    """Pop's phone, with OwnTracks and the Home Assistant app."""

    def __init__(self, hass, fl, app, device):
        self.hass, self.fl, self.app, self.device = hass, fl, app, device
        self.now = time.time()

    def sensor(self, object_id, unique_id):
        return er.async_get(self.hass).async_get_or_create(
            "sensor", "mobile_app", unique_id, config_entry=self.app, device_id=self.device.id,
            suggested_object_id=object_id).entity_id

    def says(self, state, ago, entity=STATE):
        """The Home Assistant app reports this, so many seconds ago."""
        self.hass.states.async_set(entity, state, timestamp=self.now - ago)

    async def owntracks(self, bs, ago, batt=89, trig="u"):
        assert await self.fl._add_point("pop", {
            "_type": "location", "tst": int(self.now - ago), "lat": 41.4, "lon": -82.2, "acc": 10,
            "batt": batt, "bs": bs, "t": trig})

    def restart(self):
        """Home Assistant starts again now: sensors it brings back get the time of the restart."""
        self.fl._started = self.now

    @property
    def charging(self):
        return self.fl.battery("pop")[1]


@pytest.fixture
async def phone(hass: HomeAssistant, monkeypatch):
    fl = await _setup(hass)

    async def no_lookup(*_a, **_k):
        return None

    monkeypatch.setattr(fl, "_drive_home", no_lookup)  # nothing here may go online
    user = await hass.auth.async_create_user("Pop")
    app = MockConfigEntry(domain="mobile_app", title="Pop phone", data={
        "user_id": user.id, "device_name": "Pop phone", "os_name": "Android", "webhook_id": "hook"})
    app.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=app.entry_id, identifiers={("mobile_app", "pop")}, name="Pop phone")
    er.async_get(hass).async_get_or_create(
        "device_tracker", "mobile_app", "pop_trk", config_entry=app, device_id=device.id, suggested_object_id="pop_phone")
    hass.states.async_set("person.pop", "home", {"user_id": user.id, "device_trackers": [TRACKER]})
    await fl.async_add_member("Pop", person="person.pop")
    await hass.async_block_till_done()
    fl._started = time.time() - 10 * HOUR  # up for a while
    out = Phone(hass, fl, app, device)
    assert out.sensor("pop_phone_battery_state", "hook_battery_state") == STATE
    assert out.sensor("pop_phone_battery_level", "hook_battery_level") == LEVEL
    return out


async def test_taken_off_the_charger_while_parked(phone):
    """The report: OwnTracks last spoke on the charger, and nothing since because the phone hasn't moved."""
    await phone.owntracks(2, ago=2 * HOUR)
    assert phone.charging is True
    phone.says("discharging", ago=60)
    assert phone.charging is False


async def test_put_on_the_charger_while_parked(phone):
    await phone.owntracks(1, ago=2 * HOUR)
    phone.says("charging", ago=60)
    assert phone.charging is True


async def test_a_newer_owntracks_report_wins(phone):
    phone.says("charging", ago=2 * HOUR)
    await phone.owntracks(1, ago=60)
    assert phone.charging is False
    phone.says("discharging", ago=2 * HOUR)
    await phone.owntracks(2, ago=30)
    assert phone.charging is True


@pytest.mark.parametrize(("word", "charging"), [
    ("charging", True), ("full", True), ("discharging", False), ("not_charging", False),  # Android
    ("Charging", True), ("Full", True), ("Not Charging", False),                          # iPhone
])
async def test_the_words_each_phone_uses(phone, word, charging):
    await phone.owntracks(1 if charging else 2, ago=2 * HOUR)
    phone.says(word, ago=60)
    assert phone.charging is charging


@pytest.mark.parametrize("word", ["unknown", "unavailable", "something new", ""])
async def test_words_that_say_nothing_leave_owntracks_alone(phone, word):
    await phone.owntracks(2, ago=2 * HOUR)
    phone.says(word, ago=60)
    assert phone.charging is True


@pytest.mark.parametrize(("bs", "charging"), [(None, False), (0, False), (1, False), (2, True), (3, True)])
async def test_only_owntracks_stays_as_it_was(phone, bs, charging):
    """The app isn't on this phone (or its battery sensor is off)."""
    await phone.owntracks(bs, ago=60)
    assert phone.charging is charging
    phone.hass.states.async_set("person.pop", "home", {"device_trackers": [TRACKER]})
    assert phone.fl._companion_tracker(phone.fl.members["pop"]) is None
    assert phone.charging is charging


@pytest.mark.parametrize("bs", [None, 0])
async def test_owntracks_didnt_know(phone, bs):
    phone.says("charging", ago=2 * HOUR)
    await phone.owntracks(bs, ago=60)
    assert phone.charging is True


async def test_no_report_at_all_yet(phone):
    assert phone.charging is False
    phone.says("charging", ago=60)
    assert phone.charging is True


async def test_the_watch_is_not_the_phone(phone):
    """An iPhone also has a battery state for its Apple Watch."""
    watch = phone.sensor("pop_phone_watch_battery_state", "hook_watch_battery_state")
    await phone.owntracks(1, ago=2 * HOUR)
    phone.says("Charging", ago=30, entity=watch)
    assert phone.charging is False
    phone.says("Not Charging", ago=60)
    assert phone.charging is False
    er.async_get(phone.hass).async_remove(STATE)
    assert phone.charging is False  # only the watch left: still not the phone


async def test_a_renamed_sensor_is_still_found(phone):
    er.async_get(phone.hass).async_update_entity(STATE, new_entity_id="sensor.pops_plug")
    await phone.owntracks(2, ago=2 * HOUR)
    phone.says("discharging", ago=60, entity="sensor.pops_plug")
    assert phone.charging is False


async def test_level_and_charging_are_judged_apart(phone):
    """The level can be newer in one app and the charger in the other."""
    await phone.owntracks(2, ago=HOUR, batt=89)
    phone.says("100", ago=2 * HOUR, entity=LEVEL)
    phone.says("discharging", ago=60)
    assert phone.fl.battery("pop") == (89, False)
    phone.says("97", ago=30, entity=LEVEL)
    assert phone.fl.battery("pop") == (97, False)


async def test_a_restart_doesnt_make_an_old_reading_new(phone):
    """The app said "charging" long ago, OwnTracks said "not charging" later, then Home Assistant restarts."""
    phone.says("charging", ago=3 * HOUR)
    await phone.fl.async_housekeeping()
    await phone.owntracks(1, ago=HOUR)
    assert phone.charging is False
    phone.restart()
    phone.says("unavailable", ago=0)
    assert phone.charging is False
    phone.says("charging", ago=-5)  # brought back, with the time of the restart
    assert phone.charging is False
    await phone.fl.async_housekeeping()
    assert phone.charging is False


async def test_a_restart_keeps_the_newest_reading(phone):
    await phone.owntracks(2, ago=3 * HOUR)
    phone.says("discharging", ago=HOUR)
    await phone.fl.async_housekeeping()
    phone.restart()
    phone.hass.states.async_remove(STATE)
    assert phone.charging is False  # the app's sensors aren't back yet
    phone.says("discharging", ago=-5)
    assert phone.charging is False


async def test_plugged_in_while_home_assistant_was_starting(phone):
    phone.says("discharging", ago=3 * HOUR)
    await phone.fl.async_housekeeping()
    await phone.owntracks(1, ago=HOUR)
    phone.restart()
    phone.says("charging", ago=-20)
    assert phone.charging is True


async def test_the_first_start_with_this_version(phone):
    """Nothing kept yet: a reading that was brought back only counts when OwnTracks doesn't know."""
    await phone.owntracks(1, ago=HOUR)
    phone.restart()
    phone.says("charging", ago=-5)
    assert phone.charging is False
    await phone.fl.async_housekeeping()
    assert "app_charging" not in phone.fl.members["pop"]
    await phone.owntracks(None, ago=30)
    assert phone.charging is True


async def test_saved_only_when_it_changes(phone, monkeypatch):
    saves = []

    async def save():
        saves.append(1)

    monkeypatch.setattr(phone.fl, "_save", save)
    for ago, word, total in ((90, "charging", 1), (60, "charging", 1), (30, "discharging", 2)):
        phone.says(word, ago=ago)
        await phone.fl.async_housekeeping()
        assert len(saves) == total
    assert phone.fl.members["pop"]["app_charging"]["at"] == pytest.approx(phone.now - 30, abs=1)


async def test_the_entities_follow_without_waking_the_phone(phone):
    """The next half-minute check shows it, with no OwnTracks report and nothing sent to the phone."""
    sent = []
    phone.hass.services.async_register("notify", "mobile_app_pop_phone", sent.append)
    await phone.owntracks(2, ago=600)
    await phone.fl.async_housekeeping()
    await phone.hass.async_block_till_done()
    assert phone.hass.states.get(OURS).attributes["charging"] is True
    assert phone.hass.states.get(TRACKER).attributes["charging"] is True
    phone.says("discharging", ago=0)
    await phone.fl.async_housekeeping()
    await phone.hass.async_block_till_done()
    assert phone.hass.states.get(OURS).attributes["charging"] is False
    assert phone.hass.states.get(TRACKER).attributes["charging"] is False
    assert sent == []


@pytest.mark.parametrize(("attribute", "charging"), [({"battery_charging": True}, True),
                                                      ({"battery_charging": False}, False), ({}, True)])
async def test_a_newer_reading_from_another_tracker(phone, attribute, charging):
    """Google Maps says "not charging" out loud. A tracker that says nothing leaves it to the app."""
    phone.says("charging", ago=2 * HOUR)
    phone.hass.states.async_set("device_tracker.google_maps_1", "not_home", {
        "latitude": 41.4, "longitude": -82.2, "gps_accuracy": 20, "battery_level": 64, **attribute})
    await phone.fl._tracker_point("pop", phone.hass.states.get("device_tracker.google_maps_1"), "google")
    assert phone.fl.last["pop"]["batt"] == 64
    assert phone.charging is charging


@pytest.mark.parametrize(("status", "bs"), [("Charging", 2), ("NotCharging", 1), ("Unknown", None), (None, None)])
def test_find_my_says_not_charging_too(monkeypatch, status, bs):
    device = {"id": "x", "batteryLevel": 0.5, "batteryStatus": status,
              "location": {"latitude": 41.4, "longitude": -82.2, "timeStamp": 1_700_000_000_000}}
    monkeypatch.setattr(findmy, "_lib", lambda: (None, _Errors))
    monkeypatch.setattr(findmy, "_iter_devices", lambda api: [device])
    monkeypatch.setattr(findmy, "_data", lambda d: d)
    assert findmy.locate(_Api, "x", False)["bs"] == bs


class _Errors:
    class PyiCloud2FARequiredException(Exception):
        """Stand-in."""

    class PyiCloudFailedLoginException(Exception):
        """Stand-in."""

    class PyiCloudAPIResponseException(Exception):
        """Stand-in."""


class _Api:
    class devices:
        @staticmethod
        def refresh(locate):
            """Nothing to fetch."""
