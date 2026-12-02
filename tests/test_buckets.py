"""Empty buckets (押桶): returnable products, +out on delivery (exactly once), empties back and the
first deposit from the deliver dialog, balances for customers and guests, the owner's tab, the alert,
AI questions, the daily report line, the demo. Clock fixed at midday."""
import sqlite3
import time

import buckets
import fileapp
import pytest
import shop_report
import stock
from conftest import login, login_driver
from models import Order, OrderStatus
from products import ProductStore
from store import OrderStore
from test_customer_ordering import as_customer, place
from test_shop import guest
from test_telegram_webhook import CHAT, SECRET, say, sent_texts

pytestmark = pytest.mark.usefixtures("midday")   # "today" in the report never crosses midnight


@pytest.fixture
def shop(client, monkeypatch):
    """A returnable 桶装水 (deposit ¥30) and a plain 茶; Telegram captured."""
    sent = []
    monkeypatch.setattr(buckets, "notify", sent.append)
    monkeypatch.setattr(stock, "notify", lambda text: None)
    monkeypatch.setattr(fileapp, "_notify_new_request", lambda order, summary: None)
    login(client, "owner-pass")
    water = client.post("/api/products", json={"name": "桶装水", "price": "18", "returnable": True,
                                               "deposit": "30"}).get_json()["product"]
    tea = client.post("/api/products", json={"name": "茶", "price": "4.5"}).get_json()["product"]
    client.post("/logout")
    return {"water": water["id"], "tea": tea["id"], "alerts": sent}


def guest_order(client, shop, qty=3, phone="13800138000", name="Karim", tea=0):
    items = [{"id": shop["water"], "qty": qty}] if qty else []
    items += [{"id": shop["tea"], "qty": tea}] if tea else []
    oid = guest(client, items, phone=phone, name=name).get_json()["id"]
    login(client, "owner-pass")
    assert client.post(f"/api/orders/{oid}/confirm").status_code == 200        # accepted: pending
    return oid


def deliver(client, oid, **body):
    login(client, "owner-pass")
    return client.post(f"/api/orders/{oid}/deliver", json=body)


def water_items(shop, qty):
    return f'[{{"id": "{shop["water"]}", "name": "桶装水", "unit": "", "price": 18, "qty": {qty}}}]'


def held(key="13800138000"):
    return buckets.balance(key)


# ---------- products ----------

def test_returnable_and_deposit_are_product_fields(client, shop):
    login(client, "owner-pass")
    p = next(x for x in client.get("/api/products?all=1").get_json() if x["id"] == shop["water"])
    assert p["returnable"] is True and p["deposit"] == 30
    for body, field in (({"name": "A", "price": "1", "returnable": "yes"}, "returnable"),
                        ({"name": "A", "price": "1", "deposit": "x"}, "deposit"),
                        ({"name": "A", "price": "1", "deposit": "-5"}, "deposit")):
        r = client.post("/api/products", json=body)
        assert r.status_code == 400 and r.get_json()["field"] == field, body
    r = client.put(f"/api/products/{shop['tea']}", json={"returnable": True, "deposit": ""})
    assert r.get_json()["product"]["returnable"] is True and r.get_json()["product"]["deposit"] is None
    page = client.get("/products").get_data(as_text=True)
    assert 'id="pe-returnable"' in page and 'id="pe-deposit"' in page and 'id="s-buckets"' in page


def test_old_products_table_migrates_twice(tmp_path):
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE products (id TEXT PRIMARY KEY, name TEXT NOT NULL, price REAL NOT NULL, "
                "unit TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL)")
    con.execute("INSERT INTO products VALUES ('p1', 'Water', 2, '', 1, 0)")
    con.commit()
    con.close()
    ProductStore(path)
    p = ProductStore(path).get("p1")
    assert p["returnable"] is False and p["deposit"] is None


# ---------- deliveries ----------

def test_delivery_puts_buckets_out_exactly_once(client, shop):
    oid = guest_order(client, shop, qty=3)
    assert held() == {"held": 0, "deposit": 0}                                   # placed / accepted: nothing yet
    assert deliver(client, oid).status_code == 200
    assert held()["held"] == 3
    assert deliver(client, oid).status_code == 400                               # delivered twice: refused
    other = OrderStore(fileapp.store.path)                                       # another process, stale memory
    o = other.get(oid)
    o.status = OrderStatus.PENDING
    other._saved[oid] = other._row(o)
    o.status = OrderStatus.DELIVERED
    other.save()
    assert held()["held"] == 3


def test_empties_collected_and_the_first_deposit(client, shop):
    first = guest_order(client, shop, qty=2)
    info = buckets.stop_info(fileapp.store.get(first))
    assert info == {"qty": 2, "held": 0, "max_empties": 2, "first": True, "deposit": 60}
    assert deliver(client, first, empties=0, deposit=60).status_code == 200
    assert held() == {"held": 2, "deposit": 60}
    second = guest_order(client, shop, qty=3)
    info = buckets.stop_info(fileapp.store.get(second))
    assert info["held"] == 2 and info["max_empties"] == 5 and info["first"] is False and info["deposit"] == 0
    r = deliver(client, second, empties=6)                                       # more than they could give
    assert r.status_code == 400 and r.get_json()["field"] == "empties"
    assert fileapp.store.get(second).status == OrderStatus.PENDING and held()["held"] == 2   # nothing written
    assert deliver(client, second, empties=4).status_code == 200
    assert held() == {"held": 2 + 3 - 4, "deposit": 60}


def test_undelivery_takes_the_buckets_back_out_of_the_ledger(client, shop):
    oid = guest_order(client, shop, qty=3)
    deliver(client, oid, empties=0)
    o = fileapp.store.get(oid)
    o.status = OrderStatus.PENDING
    fileapp.store.save()
    assert held()["held"] == 0


def test_orders_without_returnables_or_a_customer_write_nothing(client, shop):
    oid = guest_order(client, shop, qty=0, tea=2)
    assert buckets.stop_info(fileapp.store.get(oid)) is None
    deliver(client, oid, empties=3)                                              # ignored: nothing returnable
    o = fileapp.store.add(Order(customer_name="NoPhone", lat=30.25, lng=119.72, phone="",
                                items=water_items(shop, 2)))
    fileapp._mark_delivered(o)
    fileapp.store.save()
    assert buckets.holders() == []


def test_the_deliver_dialogs_get_the_question(client, shop):
    oid = guest_order(client, shop, qty=2)
    listed = next(o for o in client.get("/api/orders").get_json() if o["id"] == oid)
    assert listed["buckets"]["qty"] == 2 and listed["buckets"]["first"] is True
    page = client.get("/orders").get_data(as_text=True)
    assert "ui.choose(" in page and "Empty buckets collected?" in page
    uid = fileapp.users.create("13900139005", "Ali", "driver-pass-42")["id"]
    fileapp.users.set_status(uid, "approved")
    client.post(f"/api/orders/{oid}/assign", json={"driver_id": uid})
    client.post("/logout")
    login_driver(client, "13900139005")
    stop = next(s for s in client.get("/api/route").get_json()["stops"] if s["id"] == oid)
    assert stop["buckets"]["max_empties"] == 2
    assert "bucketAnswer(s)" in client.get("/driver").get_data(as_text=True)
    assert client.post(f"/api/orders/{oid}/deliver", json={"empties": 1}).status_code == 200   # the driver
    rows = buckets._con().execute("SELECT kind, who FROM bucket_log ORDER BY id").fetchall()
    assert [tuple(r) for r in rows] == [("back", "driver"), ("out", "system")]


# ---------- balances ----------

def test_customer_sees_the_balance_a_guest_only_this_order(client, shop):
    first = guest_order(client, shop, qty=3, phone="13800138000")
    deliver(client, first, deposit=90)                                           # an earlier order: 3 held
    gid = guest_order(client, shop, qty=2, phone="13800138000")
    deliver(client, gid, empties=1)
    client.post("/logout")
    key = fileapp.track_key(gid)
    d = client.get(f"/api/track/{gid}/buckets?k={key}").get_json()
    assert d == {"ok": True, "delivered": 2, "collected": 1}                     # this order only, no balance
    assert client.get(f"/api/track/{gid}/buckets?k=wrong").status_code == 404
    assert "buckets-line" in client.get(f"/track/{gid}?k={key}").get_data(as_text=True)
    as_customer(client, "13900000001")
    oid = place(client, [{"id": shop["water"], "qty": 1}]).get_json()["id"]
    assert client.get("/api/me/buckets").get_json()["held"] == 0
    client.post("/logout")
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/confirm")
    client.post(f"/api/orders/{oid}/deliver", json={})
    client.post("/logout")
    as_customer(client, "13900000001")                                         # logs the same customer back in
    me = client.get("/api/me/buckets").get_json()
    assert me["held"] == 1
    assert "my-buckets" in client.get("/me").get_data(as_text=True)


# ---------- the owner ----------

def test_owner_tab_returned_and_refunded(client, shop):
    a = guest_order(client, shop, qty=2, phone="13800138000", name="Karim")
    deliver(client, a, deposit=60)
    b = guest_order(client, shop, qty=4, phone="13800138001", name="Wang")
    deliver(client, b)
    rows = client.get("/api/buckets").get_json()["holders"]
    assert [(r["name"], r["held"], r["deposit"]) for r in rows] == [("Wang", 4, 0), ("Karim", 2, 60)]
    assert rows[0]["last_delivery"] and rows[0]["key"] == "13800138001"
    assert client.post("/api/buckets/returned", json={"customer": "13800138001", "n": 3}).status_code == 200
    bad = client.post("/api/buckets/returned", json={"customer": "13800138001", "n": 9})
    assert bad.status_code == 400 and bad.get_json()["field"] == "n"
    assert client.post("/api/buckets/refund", json={"customer": "13800138000", "amount": 60}).status_code == 200
    assert client.post("/api/buckets/refund", json={"customer": "13800138000", "amount": 1}).status_code == 400
    assert client.post("/api/buckets/returned", data={"customer": "x", "n": 1}).status_code == 400   # JSON only
    assert held("13800138001")["held"] == 1 and held("13800138000") == {"held": 2, "deposit": 0}
    page = client.get("/orders").get_data(as_text=True)
    assert 'data-f="buckets"' in page and "bucketsReturned(" in page
    client.post("/logout")
    login_driver(client)
    assert client.get("/api/buckets").status_code == 403
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.get("/api/buckets").status_code == 403
    assert client.post("/api/buckets/returned", json={"customer": "13800138000", "n": 1}).status_code == 403


def test_alert_once_over_the_threshold_until_back_under(client, shop):
    login(client, "owner-pass")
    client.put("/api/settings/shop", json={"bucket_alert": "5"})
    deliver(client, guest_order(client, shop, qty=5))                            # 5: not over
    assert shop["alerts"] == []
    deliver(client, guest_order(client, shop, qty=2), empties=2)                 # 5 again: empties counted first
    assert shop["alerts"] == []
    deliver(client, guest_order(client, shop, qty=2))                            # 7: over
    assert len(shop["alerts"]) == 1 and "Karim holds 7 buckets" in shop["alerts"][0] and "7 个桶" in shop["alerts"][0]
    deliver(client, guest_order(client, shop, qty=1))                            # 8: no repeat
    assert len(shop["alerts"]) == 1
    client.post("/api/buckets/returned", json={"customer": "13800138000", "n": 4})   # 4: re-armed
    deliver(client, guest_order(client, shop, qty=3))                            # 7: alert again
    assert len(shop["alerts"]) == 2


# ---------- owner AI / Telegram ----------

def test_ai_who_owes_and_one_customer(client, shop, monkeypatch):
    deliver(client, guest_order(client, shop, qty=3, name="Karim"), deposit=90)
    deliver(client, guest_order(client, shop, qty=1, phone="13800138001", name="王芳"))
    login(client, "owner-pass")
    en = client.post("/api/agent", json={"text": "who owes buckets"}).get_json()
    assert en["topic"] == "buckets" and en["reply"].splitlines() == ["• Karim: 3 buckets, deposit ¥90",
                                                                      "• 王芳: 1 buckets, deposit ¥0"]
    zh = client.post("/api/agent", json={"text": "谁欠桶"}).get_json()["reply"]
    assert "• Karim：3 个桶，押金 ¥90" in zh
    one = client.post("/api/agent", json={"text": "buckets Karim"}).get_json()["reply"]
    assert one == "Karim: 3 buckets, deposit ¥90"
    assert client.post("/api/agent", json={"text": "Karim 欠几个桶"}).get_json()["reply"] == "Karim：3 个桶，押金 ¥90"
    assert client.post("/api/agent", json={"text": "buckets nobody-known"}).get_json().get("topic") != "buckets"
    import alerts
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    calls = []
    monkeypatch.setattr(alerts, "telegram_api", lambda m, p: calls.append((m, p)) or True)
    say(client, "谁欠桶")
    assert "Karim：3 个桶" in sent_texts(calls)[-1]


def test_daily_report_line(client, shop):
    deliver(client, guest_order(client, shop, qty=3), empties=0)
    deliver(client, guest_order(client, shop, qty=2), empties=1)
    now = time.time()
    en, zh = shop_report.build(shop_report.day_start(now), now)
    assert "🪣 Buckets: 5 out, 1 back today; 4 held by customers in total" in en
    assert "今天送出 5 个，收回 1 个；顾客手上共 4 个" in zh


# ---------- demo ----------

def test_demo_never_writes_the_real_ledger(client, shop):
    o = fileapp.store.add(Order(customer_name="Demo", lat=30.25, lng=119.72, phone="13700000000",
                                note=fileapp.DEMO_TAG + "demo", items=water_items(shop, 4)))
    assert buckets.stop_info(o) is None
    buckets.record_at_delivery(o, 2, 30, "owner")
    fileapp._mark_delivered(o)
    fileapp.store.save()
    assert buckets.holders() == [] and buckets.today(0, time.time()) == {"out": 0, "back": 0, "held": 0}


# ---------- empties said in the AI / Telegram deliver command ----------

def test_empties_in_the_deliver_command():
    import owner_ai
    assert owner_ai.empties_in("mark Karim delivered 2 empties") == 2
    assert owner_ai.empties_in("Karim 送达 收回3个空桶") == 3
    assert owner_ai.empties_in("Karim 已送达 1个空桶") == 1
    assert owner_ai.empties_in("mark Karim delivered") is None


def test_ai_deliver_records_the_empties(client, shop):
    oid = guest_order(client, shop, qty=3)
    r = client.post("/api/agent", json={"text": "mark Karim delivered 2 empties"}).get_json()
    assert r["action"] == "preview" and "2 empty buckets collected" in r["summary"]
    assert client.post("/api/agent/confirm", json={"token": r["token"]}).status_code == 200
    assert fileapp.store.get(oid).status.value == "delivered"
    assert held()["held"] == 1                                         # 3 out, 2 back


def test_ai_deliver_without_a_number_gives_a_tip(client, shop):
    guest_order(client, shop, qty=2)
    r = client.post("/api/agent", json={"text": "mark Karim delivered"}).get_json()
    assert r["action"] == "preview" and "2 empties" in r["summary"]


def test_ai_deliver_of_a_request_accepts_and_delivers_it(client, shop):
    """The owner saying 'delivered' about a not-yet-accepted order accepts it too."""
    oid = guest(client, [{"id": shop["water"], "qty": 2}], phone="13800138000", name="Karim").get_json()["id"]
    login(client, "owner-pass")
    assert fileapp.store.get(oid).status.value == "requested"
    r = client.post("/api/agent", json={"text": "mark Karim delivered 2 empties"}).get_json()
    assert client.post("/api/agent/confirm", json={"token": r["token"]}).status_code == 200
    assert fileapp.store.get(oid).status.value == "delivered"
    assert held()["held"] == 0                                         # 2 out, 2 back
