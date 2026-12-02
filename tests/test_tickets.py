"""Water tickets (水票): plans, sales (revenue on the sale day, never twice), use on delivery (full and
partial, exactly once), un-delivery, the low note, balances for customers and guests, AI commands,
the daily report line, the demo. Clock fixed at midday."""
import time

import fileapp
import pytest
import shop_report
import stock
import tickets
from conftest import login, login_driver
from models import Order, OrderStatus
from store import OrderStore
from test_customer_ordering import as_customer, place
from test_shop import guest
from test_telegram_webhook import CHAT, SECRET, say, sent_texts

pytestmark = pytest.mark.usefixtures("midday")   # "today" never crosses midnight

PHONE = "13800138000"


@pytest.fixture
def shop(client, monkeypatch):
    """桶装水 ¥18 and a plan of 10 tickets for ¥160; notes captured."""
    notes = []
    monkeypatch.setattr(tickets, "notify", notes.append)
    monkeypatch.setattr(stock, "notify", lambda text: None)
    monkeypatch.setattr(fileapp, "_notify_new_request", lambda order, summary: None)
    login(client, "owner-pass")
    water = client.post("/api/products", json={"name": "桶装水", "price": "18"}).get_json()["product"]["id"]
    plan = client.post("/api/ticket-plans", json={"name": "10 张装", "product_id": water, "tickets": "10",
                                                  "price": "160"}).get_json()["plan"]
    client.post("/logout")
    return {"water": water, "plan": plan["id"], "notes": notes}


def sell(client, shop, phone=PHONE, method="wechat", plan=None):
    login(client, "owner-pass")
    return client.post("/api/tickets/sell", json={"phone": phone, "plan_id": plan or shop["plan"], "method": method})


def order(client, shop, qty, phone=PHONE, name="李明", use=True):
    """A guest request, accepted by the owner; use = the owner's answer to "Use them for this order?"."""
    oid = guest(client, [{"id": shop["water"], "qty": qty}], phone=phone, name=name).get_json()["id"]
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/confirm", json={"use_tickets": use})
    return oid


def deliver(client, oid):
    login(client, "owner-pass")
    return client.post(f"/api/orders/{oid}/deliver", json={})


def left(key=PHONE, shop=None):
    return tickets.balance(key)


# ---------- plans ----------

def test_plans_are_created_validated_and_switched(client, shop):
    login(client, "owner-pass")
    plans = client.get("/api/ticket-plans").get_json()["plans"]
    assert [(p["name"], p["product"], p["tickets"], p["price"], p["active"]) for p in plans] == \
        [("10 张装", "桶装水", 10, 160, True)]
    for body, field in (({"name": "", "product_id": shop["water"], "tickets": 5, "price": 1}, "name"),
                        ({"name": "x", "product_id": "nope", "tickets": 5, "price": 1}, "product_id"),
                        ({"name": "x", "product_id": shop["water"], "tickets": 0, "price": 1}, "tickets"),
                        ({"name": "x", "product_id": shop["water"], "tickets": 5, "price": -1}, "price"),
                        ({"name": "عرض", "product_id": shop["water"], "tickets": 5, "price": 1}, "name")):
        r = client.post("/api/ticket-plans", json=body)
        assert r.status_code == 400 and r.get_json()["field"] == field, body
    assert client.post("/api/ticket-plans", data={"name": "x"}).status_code == 400          # JSON only
    assert client.put(f"/api/ticket-plans/{shop['plan']}", json={"active": False}).get_json()["plan"]["active"] is False
    assert sell(client, shop).status_code == 400                                  # an inactive plan is not sold
    page = client.get("/products").get_data(as_text=True)
    assert 'id="ticket-plans"' in page and "addPlan()" in page
    client.post("/logout")
    login_driver(client)
    assert client.get("/api/ticket-plans").status_code == 403


# ---------- sales ----------

def test_selling_adds_tickets_to_the_phone_or_the_account(client, shop):
    assert sell(client, shop).status_code == 200
    assert left() == {shop["water"]: 10}
    as_customer(client, "13900000001")                                            # a customer with an account
    client.post("/logout")
    assert sell(client, shop, phone="13900000001").status_code == 200
    uid = fileapp.users.by_phone("13900000001")["id"]
    assert left(uid) == {shop["water"]: 10} and left("13900000001") == {}
    for body, field in (({"phone": "123", "plan_id": shop["plan"], "method": "cash"}, "phone"),
                        ({"phone": PHONE, "plan_id": shop["plan"], "method": "bitcoin"}, "plan_id")):
        r = client.post("/api/tickets/sell", json=body)
        assert r.status_code == 400 and r.get_json()["field"] == field
    page = client.get("/orders").get_data(as_text=True)
    assert 'data-f="tickets"' in page and 'id="sell-dlg"' in page
    holders = client.get("/api/tickets").get_json()["holders"]
    assert sorted(h["left"] for h in holders) == [10, 10]


def test_revenue_is_counted_once_on_the_sale_day(client, shop):
    sell(client, shop)
    oid = order(client, shop, 2)
    deliver(client, oid)
    s = client.get("/api/stats").get_json()
    assert s["ticket_sales_today"] == 160 and s["ticket_sales_week"] == 160
    assert s["revenue_today"] == 0                                               # the 2 units were paid with the pack
    assert fileapp.store.get(oid).price == 0
    assert "k-tickets" in client.get("/stats").get_data(as_text=True)


# ---------- use on delivery ----------

def test_full_coverage_pays_the_order_with_tickets(client, shop):
    sell(client, shop)
    oid = order(client, shop, 2)
    assert left() == {shop["water"]: 10}                                         # placed / accepted: not used yet
    deliver(client, oid)
    o = fileapp.store.get(oid)
    assert (o.tickets, o.price, o.pay_method) == (2, 0, "tickets") and o.paid_at is not None
    assert left() == {shop["water"]: 8}
    listed = next(x for x in client.get("/api/orders").get_json() if x["id"] == oid)
    assert listed["tickets"] == 2


def test_partial_coverage_the_rest_is_paid_normally(client, shop):
    login(client, "owner-pass")
    small = client.post("/api/ticket-plans", json={"name": "3 张", "product_id": shop["water"], "tickets": "3",
                                                   "price": "50"}).get_json()["plan"]["id"]
    sell(client, shop, plan=small)
    oid = order(client, shop, 5)
    deliver(client, oid)
    o = fileapp.store.get(oid)
    assert (o.tickets, o.price, o.pay_method, o.paid_at) == (3, 2 * 18, "", None)   # 2 units still to pay
    assert left() == {}
    login(client, "owner-pass")
    assert client.get("/api/stats").get_json()["revenue_today"] == 36


def test_exactly_once_per_delivery(client, shop):
    login(client, "owner-pass")
    client.put("/api/settings/shop", json={"delivery_fee": "5"})                  # the fee stays to pay: not paid
    sell(client, shop)
    oid = order(client, shop, 2)
    deliver(client, oid)
    assert fileapp.store.get(oid).price == 5 and fileapp.store.get(oid).paid_at is None
    assert deliver(client, oid).status_code == 400                               # delivered twice: refused
    other = OrderStore(fileapp.store.path)                                       # another process, stale memory
    o = other.get(oid)
    o.status = OrderStatus.PENDING
    other._saved[oid] = other._row(o)
    o.status = OrderStatus.DELIVERED
    other.save()
    assert left() == {shop["water"]: 8}


def test_undelivery_gives_the_tickets_back_and_a_redelivery_uses_them_again(client, shop):
    sell(client, shop)
    oid = order(client, shop, 2)
    deliver(client, oid)
    o = fileapp.store.get(oid)
    o.status, o.delivered_at = OrderStatus.PENDING, None
    fileapp.store.save()
    assert left() == {shop["water"]: 10}
    assert (o.tickets, o.price, o.pay_method, o.paid_at) == (0, 36, "", None)
    fileapp._mark_delivered(o)
    fileapp.store.save()
    assert left() == {shop["water"]: 8} and o.price == 0
    kinds = [r[0] for r in tickets._con().execute("SELECT kind FROM ticket_log ORDER BY id").fetchall()]
    assert kinds == ["buy", "use_undone", "back", "use"]                         # the whole history stays


def test_an_order_already_paid_keeps_the_tickets(client, shop):
    sell(client, shop)
    oid = order(client, shop, 2)
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/paid", json={"method": "cash"})
    deliver(client, oid)
    assert left() == {shop["water"]: 10} and fileapp.store.get(oid).tickets == 0


def test_note_when_a_customer_drops_to_one_ticket(client, shop):
    login(client, "owner-pass")
    small = client.post("/api/ticket-plans", json={"name": "3 张", "product_id": shop["water"], "tickets": "3",
                                                   "price": "50"}).get_json()["plan"]["id"]
    sell(client, shop, plan=small)
    deliver(client, order(client, shop, 2))                                      # 3 -> 1
    assert len(shop["notes"]) == 1 and "李明 has 1 water ticket left (桶装水)" in shop["notes"][0]
    assert "只剩 1 张水票" in shop["notes"][0]
    deliver(client, order(client, shop, 1))                                      # 1 -> 0: no second note
    assert len(shop["notes"]) == 1


# ---------- customers ----------

def test_customer_and_guest_see_their_tickets(client, shop):
    as_customer(client, "13900000001")
    client.post("/logout")
    sell(client, shop, phone="13900000001")
    client.post("/logout")
    as_customer(client, "13900000001")
    mine = client.get("/api/me/tickets").get_json()["tickets"]
    assert mine == [{"product_id": shop["water"], "product": "桶装水", "left": 10}]
    page = client.get("/me").get_data(as_text=True)
    assert "my-tickets" in page and "usesTickets" in page
    assert place(client, [{"id": shop["water"], "qty": 1}]).status_code == 200
    client.post("/logout")
    sell(client, shop)                                                           # a guest's tickets (by phone)
    client.post("/logout")
    r = guest(client, [{"id": shop["water"], "qty": 3}]).get_json()
    assert "tickets" not in r                                                    # no balance hint at /shop
    key = fileapp.track_key(r["id"])
    assert client.get(f"/api/track/{r['id']}/tickets?k={key}").get_json() == {"ok": True, "used": 0}
    login(client, "owner-pass")
    client.post(f"/api/orders/{r['id']}/confirm", json={"use_tickets": True})   # accepted with "Yes", then delivered
    deliver(client, r["id"])
    client.post("/logout")
    assert client.get(f"/api/track/{r['id']}/tickets?k={key}").get_json() == {"ok": True, "used": 3}   # this order
    assert client.get(f"/api/track/{r['id']}/tickets?k=wrong").status_code == 404
    assert "tickets-line" in client.get(f"/track/{r['id']}?k={key}").get_data(as_text=True)


# ---------- owner AI / Telegram ----------

def test_ai_questions_and_the_sell_card(client, shop, monkeypatch):
    order(client, shop, 1, name="李明")                                           # a known customer with a phone
    order(client, shop, 1, phone="13800138001", name="Li")
    login(client, "owner-pass")
    card = client.post("/api/agent", json={"text": "sell 10 tickets to Li wechat"}).get_json()
    assert card["action"] == "preview" and card["kind"] == "ticket_sell"
    assert "Sell Li 10 张装: 10 tickets for ¥160 (wechat)" in card["summary"]
    assert left("13800138001") == {}                                             # nothing before Confirm
    assert client.post("/api/agent/cancel", json={"token": card["token"]}).status_code == 200
    assert left("13800138001") == {}
    card = client.post("/api/agent", json={"text": "卖给李明 10张水票 微信"}).get_json()
    assert card["kind"] == "ticket_sell" and "卖给 李明 10 张装：10 张水票，¥160（微信）" in card["summary"]
    assert client.post("/api/agent/confirm", json={"token": card["token"]}).status_code == 200
    assert left() == {shop["water"]: 10}
    no_plan = client.post("/api/agent", json={"text": "sell 7 tickets to Li cash"}).get_json()
    assert no_plan.get("action") != "preview"
    one = client.post("/api/agent", json={"text": "tickets 李明"}).get_json()
    assert one["topic"] == "tickets" and "李明" in one["reply"] and "10" in one["reply"]
    zh = client.post("/api/agent", json={"text": "李明 水票"}).get_json()["reply"]
    assert zh == "李明：水票 10 张（桶装水）"
    who = client.post("/api/agent", json={"text": "who has tickets"}).get_json()["reply"]
    assert who == "• 李明: 10 tickets (桶装水)"
    import alerts
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    calls = []
    monkeypatch.setattr(alerts, "telegram_api", lambda m, p: calls.append((m, p)) or True)
    say(client, "谁有水票")
    assert "李明：10 张（桶装水）" in sent_texts(calls)[-1]


# ---------- report and demo ----------

def test_daily_report_line(client, shop):
    sell(client, shop)
    deliver(client, order(client, shop, 3))
    now = time.time()
    en, zh = shop_report.build(shop_report.day_start(now), now)
    assert "🎫 Tickets: sold 10 (¥160), used 3 today; customers hold 7 in total" in en
    assert "今天卖出 10 张（¥160），用掉 3 张；顾客手上共 7 张" in zh


def test_a_day_with_only_a_ticket_sale_still_has_a_report(client, shop):
    sell(client, shop)
    now = time.time()
    assert shop_report.build(shop_report.day_start(now), now) is not None


def test_demo_never_writes_the_ledger(client, shop):
    sell(client, shop)
    items = f'[{{"id": "{shop["water"]}", "name": "桶装水", "unit": "", "price": 18, "qty": 2}}]'
    o = fileapp.store.add(Order(customer_name="Demo", lat=30.25, lng=119.72, phone=PHONE, price=36,
                                note=fileapp.DEMO_TAG + "demo", items=items))
    fileapp._mark_delivered(o)
    fileapp.store.save()
    assert left() == {shop["water"]: 10} and o.price == 36 and o.tickets == 0
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.post("/api/tickets/sell", json={"phone": PHONE, "plan_id": shop["plan"],
                                                  "method": "cash"}).status_code == 403


def test_an_order_with_someone_elses_phone_reveals_nothing(client, shop, monkeypatch):
    """The victim (PHONE) holds 10 tickets and 3 buckets. A stranger orders with that phone: /shop and the
    stranger's tracking link say nothing about the victim's tickets or buckets."""
    import buckets
    monkeypatch.setattr(buckets, "notify", lambda text: None)
    login(client, "owner-pass")
    client.put(f"/api/products/{shop['water']}", json={"returnable": True, "deposit": "30"})
    sell(client, shop)
    first = order(client, shop, 3)
    login(client, "owner-pass")
    client.post(f"/api/orders/{first}/paid", json={"method": "cash"})             # paid: the tickets stay at 10
    deliver(client, first)
    assert left() == {shop["water"]: 10} and buckets.balance(PHONE)["held"] == 3
    client.post("/logout")
    shop_reply = guest(client, [{"id": shop["water"], "qty": 1}], name="Stranger")
    body = shop_reply.get_data(as_text=True)
    assert shop_reply.status_code == 200 and "tickets" not in shop_reply.get_json()
    oid, key = shop_reply.get_json()["id"], fileapp.track_key(shop_reply.get_json()["id"])
    t = client.get(f"/api/track/{oid}/tickets?k={key}").get_json()
    b = client.get(f"/api/track/{oid}/buckets?k={key}").get_json()
    assert t == {"ok": True, "used": 0} and b == {"ok": True, "delivered": 0, "collected": 0}
    for text in (body, str(t), str(b)):
        assert "10" not in text.replace(oid, "") and "held" not in text and "left" not in text
    page = client.get(f"/track/{oid}?k={key}").get_data(as_text=True)
    assert "Create an account to see your water tickets and buckets / 注册账号查看水票和空桶" in page
    assert "/api/me/" not in page


# ---------- who may use tickets: the owner decides for guests ----------

def test_a_guest_order_never_uses_tickets_without_the_owners_yes(client, shop):
    sell(client, shop)
    no = order(client, shop, 2, use=False)                                       # accepted with "No"
    deliver(client, no)
    o = fileapp.store.get(no)
    assert left() == {shop["water"]: 10} and (o.tickets, o.price, o.pay_method) == (0, 36, "")
    plain = guest(client, [{"id": shop["water"], "qty": 1}]).get_json()["id"]
    login(client, "owner-pass")
    assert client.post(f"/api/orders/{plain}/confirm").status_code == 200        # no answer = no tickets
    deliver(client, plain)
    assert left() == {shop["water"]: 10}
    shortcut = guest(client, [{"id": shop["water"], "qty": 1}]).get_json()["id"]  # still a request
    login(client, "owner-pass")
    card = client.post("/api/agent", json={"text": f"{shortcut} delivered"}).get_json()
    assert card["action"] == "preview"
    assert client.post("/api/agent/confirm", json={"token": card["token"]}).status_code == 200
    assert fileapp.store.get(shortcut).status == OrderStatus.DELIVERED and left() == {shop["water"]: 10}


def test_yes_at_accept_uses_them_on_delivery_and_the_ai_shortcut_follows_it(client, shop):
    sell(client, shop)
    yes = order(client, shop, 2, use=True)
    assert fileapp.store.get(yes).tickets_ok == 1 and left() == {shop["water"]: 10}   # not before delivery
    login(client, "owner-pass")
    card = client.post("/api/agent", json={"text": f"{yes} delivered"}).get_json()
    client.post("/api/agent/confirm", json={"token": card["token"]})
    assert left() == {shop["water"]: 8} and fileapp.store.get(yes).price == 0


def test_the_accept_question_shows_what_that_number_holds(client, shop):
    sell(client, shop)
    oid = guest(client, [{"id": shop["water"], "qty": 3}]).get_json()["id"]
    login(client, "owner-pass")
    listed = next(o for o in client.get("/api/orders").get_json() if o["id"] == oid)
    assert listed["ticket_offer"] == {"have": 10, "uses": 3}
    page = client.get("/orders").get_data(as_text=True)
    assert "Use them for this order?" in page and "use_tickets: use" in page
    assert client.post(f"/api/orders/{oid}/confirm", json={"use_tickets": "yes"}).status_code == 400


def test_account_and_owner_orders_still_use_tickets_on_their_own(client, shop):
    as_customer(client, "13900000001")
    client.post("/logout")
    sell(client, shop, phone="13900000001")                                       # the account's tickets
    client.post("/logout")
    as_customer(client, "13900000001")
    mine = place(client, [{"id": shop["water"], "qty": 2}]).get_json()["id"]
    client.post("/logout")
    login(client, "owner-pass")
    listed = next(o for o in client.get("/api/orders").get_json() if o["id"] == mine)
    assert listed["ticket_offer"] == {"have": 0, "uses": 0}                       # automatic: no question
    client.post(f"/api/orders/{mine}/confirm")
    deliver(client, mine)
    uid = fileapp.users.by_phone("13900000001")["id"]
    assert left(uid) == {shop["water"]: 8}
    r = client.post("/api/orders", json={"name": "Li", "phone": "13900000001", "lat": 30.25, "lng": 119.72,
                                         "items": [{"id": shop["water"], "qty": 3}]})
    owner_made = r.get_json()["id"]                                               # typed in by the owner
    deliver(client, owner_made)
    assert left(uid) == {shop["water"]: 5} and fileapp.store.get(owner_made).tickets == 3


def test_telegram_accept_buttons(client, shop, monkeypatch):
    from routes.customer import accept_buttons
    from test_telegram_webhook import press
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    import alerts
    monkeypatch.setattr(alerts, "telegram_api", lambda m, p: True)
    sell(client, shop)
    client.post("/logout")
    oid = guest(client, [{"id": shop["water"], "qty": 2}]).get_json()["id"]
    plain, with_tickets = accept_buttons(fileapp.store.get(oid))
    assert "Accept" in plain["text"] and "use 2 tickets" in with_tickets["text"]
    press(client, with_tickets["callback_data"])                                  # the owner taps "use them"
    o = fileapp.store.get(oid)
    assert o.status == OrderStatus.PENDING and o.tickets_ok == 1
    press(client, plain["callback_data"])                                         # the other button: refused
    assert fileapp.store.get(oid).tickets_ok == 1
    deliver(client, oid)
    assert left() == {shop["water"]: 8}
    other = guest(client, [{"id": shop["water"], "qty": 1}], phone="13800138009").get_json()["id"]
    assert len(accept_buttons(fileapp.store.get(other))) == 1                     # no tickets: just Accept
    plain2, with2 = accept_buttons(fileapp.store.get(guest(client, [{"id": shop["water"], "qty": 1}]).get_json()["id"]))
    press(client, plain2["callback_data"])                                        # plain Accept: no tickets
    assert with2 and left() == {shop["water"]: 8}
