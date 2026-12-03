"""Delivery time slots: the owner's slot list (checked and stored clean), the slots /shop offers
(today's later ones and tomorrow's), and the one a guest picks (checked again, saved, in the ping)."""
import fileapp
import pytest
import slots
from conftest import login, set_clock
from test_customer_ordering import owner_adds_products
from test_shop import guest, settings

SLOTS = "09:00-12:00, 14:00-17:00, 18:00-20:00"


@pytest.fixture
def water(client, monkeypatch):
    """One bucket of water in the cart; the owner's new-order pings captured."""
    pings = []
    monkeypatch.setattr(fileapp, "_notify_new_request", lambda order, summary: pings.append(summary))
    w, _tea, _hidden = owner_adds_products(client)
    return [{"id": w["id"], "qty": 1}], pings


def test_owner_slot_list_is_checked_and_stored_clean(client):
    login(client, "owner-pass")
    r = client.put("/api/settings/shop", json={"slots": "14:00-17:00；9:00-12:00", "slots_on": True})
    assert r.status_code == 200
    s = client.get("/api/settings/shop").get_json()
    assert s["slots"] == "09:00-12:00, 14:00-17:00" and s["slots_on"] is True
    for bad in ("9-12", "25:00-26:00", "12:00-09:00", "09:00-12:00, 11:00-13:00"):
        assert client.put("/api/settings/shop", json={"slots": bad}).status_code == 400, bad
    assert client.put("/api/settings/shop", json={"slots": "", "slots_on": True}).status_code == 400


def test_slots_off_means_no_choice_and_as_soon_as_possible(client, water):
    cart, _ = water
    assert client.get("/api/shop/info").get_json()["slots"] == []
    o = fileapp.store.get(guest(client, cart).get_json()["id"])
    assert (o.slot_day, o.slot_start, o.slot_end) == ("", "", "")


def test_shop_offers_later_slots_today_and_all_of_tomorrow(client, water, monkeypatch):
    settings(client, slots=SLOTS, slots_on=True)
    set_clock(monkeypatch, 13, 40)
    got = client.get("/api/shop/info").get_json()["slots"]
    assert [c["start"] for c in got if c["today"]] == ["18:00"]      # 14:00 starts in 20 minutes: too soon
    assert [c["start"] for c in got if not c["today"]] == ["09:00", "14:00", "18:00"]


def test_the_chosen_slot_is_saved_and_in_the_ping(client, water, monkeypatch):
    cart, pings = water
    settings(client, slots=SLOTS, slots_on=True)
    set_clock(monkeypatch, 13, 40)
    day = slots._now().date().isoformat()
    d = guest(client, cart, slot_day=day, slot_start="18:00").get_json()
    assert d["ok"]
    o = fileapp.store.get(d["id"])
    assert (o.slot_day, o.slot_start, o.slot_end) == (day, "18:00", "20:00")   # the end comes from the settings
    assert "🕒" in pings[-1] and "18:00-20:00" in pings[-1]


def test_too_soon_past_or_made_up_slots_are_refused(client, water, monkeypatch):
    cart, pings = water
    settings(client, slots=SLOTS, slots_on=True)
    set_clock(monkeypatch, 13, 40)
    day = slots._now().date().isoformat()
    for start in ("14:00", "09:00", "15:00"):
        r = guest(client, cart, slot_day=day, slot_start=start)
        assert r.status_code == 400 and r.get_json()["field"] == "slot", start
    assert fileapp.store.all() == [] and pings == []


def _all(data, key):
    """Every value of `key` anywhere in a JSON answer (lists and dicts inside each other)."""
    if isinstance(data, dict):
        return ([data[key]] if key in data else []) + [v for x in data.values() for v in _all(x, key)]
    if isinstance(data, list):
        return [v for x in data for v in _all(x, key)]
    return []


def test_the_owner_sees_the_slot_on_the_orders_page(client, water, monkeypatch):
    cart, _ = water
    settings(client, slots=SLOTS, slots_on=True)
    set_clock(monkeypatch, 13, 40)
    day = slots._now().date().isoformat()
    guest(client, cart, slot_day=day, slot_start="18:00")
    guest(client, cart, ip="10.0.0.2", phone="13900139000")            # as soon as possible
    login(client, "owner-pass")
    got = _all(client.get("/api/orders").get_json(), "slot")
    assert {"day": day, "start": "18:00", "end": "20:00"} in got and None in got
    assert "slotBadge(o)" in client.get("/orders").get_data(as_text=True)
