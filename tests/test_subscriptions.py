"""Repeat orders (subscriptions): created from /me and /shop, one order per cycle (two processes too),
skip / pause / cancel, catalog prices, unavailable products, guests only through the signed link,
the owner's tab and AI commands, the report line, the demo. Clock fixed at midday."""
import json
import time

import fileapp
import pytest
import shop_report
import stock
import subscriptions as subs
from conftest import login, login_driver
from models import Order, OrderStatus
from test_customer_ordering import as_customer, owner_adds_products, place
from test_shop import guest

pytestmark = pytest.mark.usefixtures("midday")   # 12:00 today: "tomorrow" and cycles never cross midnight


def day(offset: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() + offset * 86400))


@pytest.fixture
def pings(client, monkeypatch):
    """Telegram captured: new-order pings and owner notes."""
    sent = []
    monkeypatch.setattr(fileapp, "_notify_new_request", lambda order, summary: sent.append(summary))
    monkeypatch.setattr(subs, "note_owner", sent.append)
    monkeypatch.setattr(stock, "notify", lambda text: None)
    return sent


@pytest.fixture
def catalog(client, pings):
    water, tea, hidden = owner_adds_products(client)
    return {"water": water, "tea": tea}


def customer_order(client, catalog, phone="13900000001"):
    as_customer(client, phone)
    r = place(client, [{"id": catalog["water"]["id"], "qty": 2}, {"id": catalog["tea"]["id"], "qty": 1}])
    return r.get_json()["id"]


def subscribe(client, oid, **extra):
    body = {"order_id": oid, "every_days": 7, "start_date": day(1), "window": "09:00-12:00", **extra}
    return client.post("/api/me/subscriptions", json=body)


def due(s):
    """The moment run_due creates the order for this subscription's next cycle."""
    return s["next_at"] - subs.LEAD_S + 1


def generated():
    return [o for o in fileapp.store.all() if (o.note or "").startswith("🔁")]


# ---------- creation ----------

def test_create_from_my_order_and_list_it(client, catalog):
    oid = customer_order(client, catalog)
    r = subscribe(client, oid)
    assert r.status_code == 200
    v = r.get_json()["subscription"]
    assert v["every_days"] == 7 and v["next_date"] == day(1) and v["window"] == "09:00-12:00"
    assert [(i["name"], i["qty"]) for i in v["items"]] == [("桶装水", 2), ("茶", 1)]
    mine = client.get("/api/me/subscriptions").get_json()["subscriptions"]
    assert [s["id"] for s in mine] == [v["id"]]
    page = client.get("/me").get_data(as_text=True)
    assert "repeatOrder(" in page and 'id="rp-dlg"' in page


def test_create_is_validated_and_only_for_my_orders(client, catalog):
    oid = customer_order(client, catalog)
    for extra, field in (({"every_days": 5}, "every_days"), ({"start_date": day(0)}, "start_date"),
                         ({"start_date": "soon"}, "start_date"), ({"start_date": day(90)}, "start_date"),
                         ({"window": "02:00-03:00"}, "window")):
        r = subscribe(client, oid, **extra)
        assert r.status_code == 400 and r.get_json()["field"] == field, extra
    assert client.post("/api/me/subscriptions", data={"order_id": oid}).status_code == 400      # JSON only
    client.post("/logout")
    as_customer(client, "13900000002")
    assert subscribe(client, oid).status_code == 404                              # someone else's order
    assert subs.all_subs() == []


def test_shop_checkbox_creates_a_weekly_guest_subscription(client, catalog):
    plain = guest(client, [{"id": catalog["water"]["id"], "qty": 1}]).get_json()["id"]
    assert subs.for_order(plain) is None
    oid = guest(client, [{"id": catalog["water"]["id"], "qty": 2}], phone="13800138001", repeat=True).get_json()["id"]
    s = subs.for_order(oid)
    assert s and s["customer_id"] is None and s["phone"] == "13800138001" and s["every_days"] == 7
    assert abs(s["next_at"] - (fileapp.store.get(oid).created_at + 7 * 86400)) < 2
    assert 'id="repeat"' in client.get("/shop").get_data(as_text=True)


# ---------- the background job ----------

def test_one_order_per_cycle_then_next_week(client, catalog, pings):
    oid = customer_order(client, catalog)
    v = subscribe(client, oid).get_json()["subscription"]
    s = subs.get(v["id"])
    assert subs.run_due(due(s) - 120) == []                                       # not yet: 2 h before
    made = subs.run_due(due(s))
    assert len(made) == 1 and made[0].status == OrderStatus.REQUESTED
    o = made[0]
    assert o.promised_by == subs.window_bounds(s["next_at"], "09:00-12:00")[1]   # by the end of the window
    assert any(p.startswith("🔁 repeat order") for p in pings)
    assert o.id in fileapp.users.customer_order_ids(fileapp.users.by_phone("13900000001")["id"])
    assert subs.run_due(due(s) + 60) == []                                        # the same cycle: never twice
    after = subs.get(v["id"])
    assert after["next_at"] == subs._add_days(s["next_at"], 7) and after["skip_next"] == 0
    assert len(subs.run_due(due(after))) == 1                                     # the next week's
    assert len(generated()) == 2


def test_two_processes_create_one_order(client, catalog, monkeypatch):
    oid = customer_order(client, catalog)
    v = subscribe(client, oid).get_json()["subscription"]
    s = subs.get(v["id"])
    when = due(s)
    stale = subs._rows(f"SELECT {', '.join(subs.COLUMNS)} FROM subscriptions WHERE status = 'active' AND next_at <= ?",
                       (when + subs.LEAD_S,))
    assert len(subs.run_due(when)) == 1                                           # process A
    assert subs.set_next(v["id"], day(3))[0]                                     # then the owner moves the date
    real = subs._rows
    monkeypatch.setattr(subs, "_rows", lambda sql, params=(): stale if "next_at <= ?" in sql else real(sql, params))
    assert subs.run_due(when) == []                                               # process B, read the old row
    monkeypatch.setattr(subs, "_rows", real)
    assert len(generated()) == 1
    assert subs.get(v["id"])["next_at"] == subs.first_time(day(3), "09:00-12:00")   # B never overwrote it


def test_skip_pause_resume_cancel(client, catalog):
    oid = customer_order(client, catalog)
    sid = subscribe(client, oid).get_json()["subscription"]["id"]
    act = lambda a: client.post(f"/api/me/subscriptions/{sid}", json={"action": a})   # noqa: E731
    assert act("skip").get_json()["subscription"]["skip_next"] is True
    s = subs.get(sid)
    assert subs.run_due(due(s)) == []                                             # skipped cycle
    s2 = subs.get(sid)
    assert s2["next_at"] == subs._add_days(s["next_at"], 7) and s2["skip_next"] == 0
    assert act("pause").get_json()["subscription"]["status"] == "paused"
    assert subs.run_due(due(s2)) == [] and subs.get(sid)["next_at"] == s2["next_at"]   # paused: nothing moves
    assert act("resume").get_json()["subscription"]["status"] == "active"
    assert act("cancel").status_code == 200
    assert subs.run_due(due(s2)) == [] and generated() == []
    assert client.get("/api/me/subscriptions").get_json()["subscriptions"] == []
    assert act("bogus").status_code in (400, 404)


def test_prices_come_from_the_current_catalog(client, catalog):
    oid = customer_order(client, catalog)
    sid = subscribe(client, oid).get_json()["subscription"]["id"]
    client.post("/logout")
    login(client, "owner-pass")
    client.put(f"/api/products/{catalog['water']['id']}", json={"price": "20"})    # was 18
    o = subs.run_due(due(subs.get(sid)))[0]
    items = {i["name"]: i for i in json.loads(o.items)}
    assert items["桶装水"]["price"] == 20 and o.price == 20 * 2 + 4.5


def test_inactive_or_sold_out_products_are_left_out_with_a_note(client, catalog, pings):
    oid = customer_order(client, catalog)
    sid = subscribe(client, oid).get_json()["subscription"]["id"]
    client.post("/logout")
    login(client, "owner-pass")
    client.put(f"/api/products/{catalog['tea']['id']}", json={"active": False})
    client.put(f"/api/products/{catalog['water']['id']}", json={"stock": "1"})     # 1 left, the order wants 2
    s = subs.get(sid)
    assert subs.run_due(due(s)) == []                                             # nothing left: no order
    note = next(p for p in pings if "left out" in p)
    assert "桶装水 (sold out / 已售罄)" in note and "not sold any more" in note and "未包含" in note
    assert catalog["tea"]["name"] + " (not sold any more" in note                  # by name, never by id
    client.put(f"/api/products/{catalog['water']['id']}", json={"stock": "10", "stock_was": "1"})
    o = subs.run_due(due(subs.get(sid)))[0]                                       # next week: water only
    assert [i["name"] for i in json.loads(o.items)] == ["桶装水"]
    water = stock.with_available([fileapp.product_store().get(catalog["water"]["id"])])[0]
    assert water["available"] == 10 - 2 - 2                                     # reserved: the first order and this one


# ---------- guests: only the signed link ----------

def test_guest_manages_it_only_with_the_signed_link(client, catalog):
    oid = guest(client, [{"id": catalog["water"]["id"], "qty": 2}], repeat=True).get_json()["id"]
    other = guest(client, [{"id": catalog["water"]["id"], "qty": 1}], phone="13800138009").get_json()["id"]
    key = fileapp.track_key(oid)
    url = f"/api/track/{oid}/subscription"
    assert client.get(url + f"?k={key}").get_json()["subscription"]["status"] == "active"
    assert client.get(url + "?k=wrong").status_code == 404
    assert client.get(url + f"?k={fileapp.track_key(other)}").status_code == 404   # another order's key
    assert client.get(f"/api/track/{other}/subscription?k={fileapp.track_key(other)}").status_code == 404
    assert client.post(url + "?k=wrong", json={"action": "cancel"}).status_code == 404
    assert client.post(url + f"?k={key}", json={"action": "pause"}).get_json()["subscription"]["status"] == "paused"
    client.post(url + f"?k={key}", json={"action": "resume"})
    s = subs.for_order(oid)
    made = subs.run_due(due(s))[0]                                                # the new order's link works too
    d = client.get(f"/api/track/{made.id}/subscription?k={fileapp.track_key(made.id)}").get_json()
    assert d["subscription"]["id"] == s["id"] and d["orders"][0]["id"] == made.id
    assert "loadRepeat()" in client.get(f"/track/{oid}?k={key}").get_data(as_text=True)


def test_an_account_subscription_is_not_open_through_a_tracking_link(client, catalog):
    oid = customer_order(client, catalog)
    subscribe(client, oid)
    assert client.get(f"/api/track/{oid}/subscription?k={fileapp.track_key(oid)}").status_code == 404


def test_customers_never_touch_each_others(client, catalog):
    oid = customer_order(client, catalog)
    sid = subscribe(client, oid).get_json()["subscription"]["id"]
    client.post("/logout")
    as_customer(client, "13900000002")
    assert client.post(f"/api/me/subscriptions/{sid}", json={"action": "cancel"}).status_code == 404
    assert subs.get(sid)["status"] == "active"


# ---------- the owner ----------

def test_owner_tab_pause_resume_and_next_date(client, catalog):
    oid = customer_order(client, catalog)
    sid = subscribe(client, oid).get_json()["subscription"]["id"]
    client.post("/logout")
    login_driver(client)
    assert client.get("/api/subscriptions").status_code == 403
    client.post("/logout")
    login(client, "owner-pass")
    rows = client.get("/api/subscriptions").get_json()["subscriptions"]
    assert rows[0]["phone"] == "13900000001" and rows[0]["items"][0]["name"] == "桶装水"
    paused = client.post(f"/api/subscriptions/{sid}", json={"action": "pause"}).get_json()["subscription"]
    assert paused["status"] == "paused"
    assert client.post(f"/api/subscriptions/{sid}", json={"action": "resume"}).status_code == 200
    assert client.post(f"/api/subscriptions/{sid}", json={"action": "cancel"}).status_code == 400   # not on this tab
    assert client.post(f"/api/subscriptions/{sid}", data={"action": "pause"}).status_code == 400    # JSON only
    r = client.put(f"/api/subscriptions/{sid}", json={"next_date": day(3)})
    assert r.status_code == 200 and r.get_json()["subscription"]["next_date"] == day(3)
    assert subs.get(sid)["next_at"] == subs.first_time(day(3), "09:00-12:00")    # same window
    bad = client.put(f"/api/subscriptions/{sid}", json={"next_date": day(-1)})
    assert bad.status_code == 400 and bad.get_json()["field"] == "next_date"
    page = client.get("/orders").get_data(as_text=True)
    assert 'data-f="subs"' in page and "ui.ask(" in page and "ui.confirm(" in page
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.get("/api/subscriptions").status_code == 403


def test_owner_ai_lists_and_pauses_with_a_confirm_card(client, catalog):
    oid = customer_order(client, catalog)
    sid = subscribe(client, oid).get_json()["subscription"]["id"]
    client.post("/logout")
    login(client, "owner-pass")
    en = client.post("/api/agent", json={"text": "subscriptions"}).get_json()
    assert en["topic"] == "subscriptions" and "Kehu: 桶装水 ×2, 茶 ×1, every week, next " + day(1) in en["reply"]
    zh = client.post("/api/agent", json={"text": "定期订单"}).get_json()
    assert "Kehu：桶装水 ×2, 茶 ×1，每周，下次 " + day(1) in zh["reply"]
    card = client.post("/api/agent", json={"text": "pause Kehu"}).get_json()
    assert card["action"] == "preview" and card["kind"] == "sub_pause"
    assert "Pause Kehu's repeat order" in card["summary"]
    assert subs.get(sid)["status"] == "active"                                    # nothing before Confirm
    assert client.post("/api/agent/cancel", json={"token": card["token"]}).status_code == 200
    assert subs.get(sid)["status"] == "active"
    card = client.post("/api/agent", json={"text": "暂停 Kehu"}).get_json()
    assert card["kind"] == "sub_pause" and "暂停 Kehu 的定期订单" in card["summary"]
    assert client.post("/api/agent/confirm", json={"token": card["token"]}).status_code == 200
    assert subs.get(sid)["status"] == "paused"
    nobody = client.post("/api/agent", json={"text": "pause Nobody"}).get_json()
    assert nobody.get("action") != "preview"


def test_report_line_for_tomorrow(client, catalog):
    oid = customer_order(client, catalog)
    subscribe(client, oid)
    o = fileapp.store.get(oid)                                                    # some activity today
    o.status = OrderStatus.PENDING
    fileapp._mark_delivered(o)
    fileapp.store.save()
    en, zh = shop_report.build(shop_report.day_start(time.time()), time.time())
    assert "🔁 Repeat orders tomorrow: 1 (Kehu: 桶装水 ×2, 茶 ×1)" in en and "明天的定期订单：1" in zh
    sid = subs.all_subs()[0]["id"]
    subs.act(sid, "skip")                                                          # skipped: not tomorrow
    en, _ = shop_report.build(shop_report.day_start(time.time()), time.time())
    assert "Repeat orders tomorrow" not in en


# ---------- demo ----------

def test_demo_never_creates_real_subscriptions(client, catalog):
    client.get("/try/customer")                                                    # the customer-side demo
    demo_order = next(o for o in fileapp.store.all() if (o.note or "").startswith(fileapp.DEMO_TAG))
    r = client.post("/api/me/subscriptions", json={"order_id": demo_order.id, "every_days": 7,
                                                   "start_date": day(1)})
    assert r.status_code in (403, 404)
    client.get("/demo?k=" + fileapp.demo_key())                                    # the owner-side demo
    assert guest(client, [{"id": catalog["water"]["id"], "qty": 1}], repeat=True).status_code == 403
    assert subs.all_subs() == []


def test_a_typed_in_order_without_items_cannot_repeat(client, catalog):
    as_customer(client)
    o = fileapp.store.add(Order(customer_name="Kehu", lat=30.25, lng=119.72, phone="13900000001"))
    fileapp.users.link_order(fileapp.users.by_phone("13900000001")["id"], o.id)
    assert subscribe(client, o.id).status_code == 404
