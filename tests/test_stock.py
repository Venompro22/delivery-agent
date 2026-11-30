"""Product stock: down once on delivery (any path), back if un-delivered, reserved by open orders,
enforced for customers and /shop guests, a warning for the owner, Telegram alerts, AI questions
and restock, untracked products never block, demo orders never touch it."""
import sqlite3

import fileapp
import pytest
import stock
from conftest import login
from models import Order, OrderStatus
from products import ProductStore
from store import OrderStore
from test_customer_ordering import as_customer, place
from test_shop import guest
from test_telegram_webhook import CHAT, SECRET, press, say, sent_texts


@pytest.fixture
def alerts_sent(client, monkeypatch):
    """Stock alerts and new-order pings captured instead of sent."""
    sent = []
    monkeypatch.setattr(stock, "notify", sent.append)
    monkeypatch.setattr(fileapp, "_notify_new_request", lambda order, summary: None)
    return sent


def product(client, name="水", stock_qty="10", low_at="5", price="18"):
    login(client, "owner-pass")
    p = client.post("/api/products", json={"name": name, "price": price, "unit": "桶",
                                           "stock": stock_qty, "low_at": low_at}).get_json()["product"]
    client.post("/logout")
    return p


def info(pid):
    return next(p for p in stock.with_available(fileapp.product_store().all(include_hidden=True)) if p["id"] == pid)


def owner_order(client, pid, qty, name="Li"):
    login(client, "owner-pass")
    r = client.post("/api/orders", json={"name": name, "lat": 30.25, "lng": 119.72, "items": [{"id": pid, "qty": qty}]})
    client.post("/logout")
    return r


# ---------- delivery moves stock exactly once ----------

def test_stock_goes_down_once_on_delivery_not_when_placed(client, alerts_sent):
    p = product(client)
    oid = owner_order(client, p["id"], 3).get_json()["id"]
    assert (info(p["id"])["stock"], info(p["id"])["available"]) == (10, 7)          # reserved, not taken
    login(client, "owner-pass")
    assert client.post(f"/api/orders/{oid}/deliver").status_code == 200
    assert (info(p["id"])["stock"], info(p["id"])["reserved"], info(p["id"])["available"]) == (7, 0, 7)
    assert client.post(f"/api/orders/{oid}/deliver").status_code == 400            # delivered twice: refused
    assert info(p["id"])["stock"] == 7


def test_a_second_process_delivering_the_same_order_does_not_count_twice(client, alerts_sent):
    p = product(client)
    oid = owner_order(client, p["id"], 3).get_json()["id"]
    other = OrderStore(fileapp.store.path)                                         # another worker's memory
    fileapp._mark_delivered(fileapp.store.get(oid))
    fileapp.store.save()
    o = other.get(oid)
    o.status = OrderStatus.DELIVERED                                               # it delivers it too
    other.save()
    assert info(p["id"])["stock"] == 7


def test_owner_ai_delivery_and_undelivery(client, alerts_sent):
    p = product(client)
    oid = owner_order(client, p["id"], 2, name="Karim").get_json()["id"]
    login(client, "owner-pass")
    r = client.post("/api/agent", json={"text": "Karim delivered"}).get_json()
    assert r["action"] == "preview" and r["kind"] == "deliver"
    assert client.post("/api/agent/confirm", json={"token": r["token"]}).status_code == 200
    assert info(p["id"])["stock"] == 8
    o = fileapp.store.get(oid)                                                     # un-delivered (any way)
    o.status, o.delivered_at = OrderStatus.PENDING, None
    fileapp.store.save()
    assert (info(p["id"])["stock"], info(p["id"])["available"]) == (10, 8)
    fileapp._mark_delivered(o)                                                     # and delivered again
    fileapp.store.save()
    assert info(p["id"])["stock"] == 8


# ---------- reservations ----------

def test_reservation_blocks_overselling_in_shop_and_app(client, alerts_sent):
    p = product(client, stock_qty="3")
    assert guest(client, [{"id": p["id"], "qty": 2}]).status_code == 200            # 1 left
    r = guest(client, [{"id": p["id"], "qty": 2}], phone="13800138001")
    assert r.status_code == 400 and r.get_json()["field"] == "items"
    assert r.get_json()["error"] == "Only 1 left / 只剩 1 件: 水"
    as_customer(client)
    assert place(client, [{"id": p["id"], "qty": 1}]).status_code == 200           # the last one
    r = place(client, [{"id": p["id"], "qty": 1}])
    assert r.status_code == 400 and r.get_json()["error"] == "Sold out / 已售罄: 水"
    client.post("/logout")
    shop = client.get("/api/shop/info").get_json()
    assert next(x for x in shop["products"] if x["id"] == p["id"])["available"] == 0
    assert len([o for o in fileapp.store.all() if o.status == OrderStatus.REQUESTED]) == 2


def test_cancelling_an_open_order_frees_its_reservation(client, alerts_sent):
    p = product(client, stock_qty="2")
    oid = guest(client, [{"id": p["id"], "qty": 2}]).get_json()["id"]
    assert info(p["id"])["available"] == 0
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/cancel")
    assert (info(p["id"])["stock"], info(p["id"])["available"]) == (2, 2)


def test_owner_manual_order_can_go_over_with_a_warning(client, alerts_sent):
    p = product(client, stock_qty="2")
    r = owner_order(client, p["id"], 5)
    d = r.get_json()
    assert r.status_code == 200 and "Over available stock" in d["warning"] and "Only 2 left" in d["warning"]
    assert fileapp.store.get(d["id"]) and info(p["id"])["available"] == -3


def test_untracked_products_never_block_or_alert(client, alerts_sent):
    p = product(client, stock_qty="")
    assert info(p["id"])["stock"] is None and info(p["id"])["available"] is None
    assert guest(client, [{"id": p["id"], "qty": 50}]).status_code == 200
    oid = owner_order(client, p["id"], 99).get_json()["id"]
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/deliver")
    assert info(p["id"])["stock"] is None and alerts_sent == []


# ---------- alerts ----------

def test_alerts_once_and_again_after_restock(client, alerts_sent):
    p = product(client, stock_qty="8", low_at="5")
    owner_order(client, p["id"], 2)                                                # 6 available: fine
    assert alerts_sent == []
    owner_order(client, p["id"], 1)                                                # 5: low
    assert len(alerts_sent) == 1 and "Low stock: 水, 5 left" in alerts_sent[0] and "库存不足" in alerts_sent[0]
    owner_order(client, p["id"], 1)                                                # 4: still low, no repeat
    assert len(alerts_sent) == 1
    owner_order(client, p["id"], 4)                                                # 0: sold out
    assert len(alerts_sent) == 2 and "Sold out: 水" in alerts_sent[1] and "已售罄" in alerts_sent[1]
    login(client, "owner-pass")
    assert client.post(f"/api/products/{p['id']}/stock", json={"add": 20}).status_code == 200   # 20 available
    client.post("/logout")
    owner_order(client, p["id"], 16)                                               # 4 again: alerts again
    assert len(alerts_sent) == 3 and "Low stock" in alerts_sent[2]


def test_two_workers_send_one_alert(client, alerts_sent):
    p = product(client, stock_qty="5", low_at="5")
    stock.check_alerts()
    stock.check_alerts()                                                           # a second worker
    assert len(alerts_sent) == 1 and info(p["id"])["alert_level"] == 1


# ---------- owner AI and Telegram ----------

def test_stock_questions_in_english_and_chinese(client, alerts_sent):
    p = product(client, name="Water", stock_qty="10")
    product(client, name="茶", stock_qty="")
    owner_order(client, p["id"], 3)
    login(client, "owner-pass")
    en = client.post("/api/agent", json={"text": "how much water is left?"}).get_json()
    assert en["topic"] == "stock" and en["reply"] == "Water: 10 in stock, 3 reserved, 7 available"
    zh = client.post("/api/agent", json={"text": "还剩多少Water？"}).get_json()     # Chinese question: Chinese reply
    assert zh["reply"] == "Water：库存 10，已预订 3，可售 7"
    every = client.post("/api/agent", json={"text": "stock"}).get_json()["reply"]
    assert "Water: 10 in stock" in every and "茶" not in every                    # tracked products only
    tea = client.post("/api/agent", json={"text": "还剩多少茶？"}).get_json()["reply"]
    assert tea == "茶：不记录库存"


def test_restock_preview_confirm_and_cancel(client, alerts_sent):
    p = product(client, stock_qty="10")
    login(client, "owner-pass")
    r = client.post("/api/agent", json={"text": "restock 水 20"}).get_json()
    assert r["action"] == "preview" and r["kind"] == "restock" and "10 → 30" in r["summary"]
    assert info(p["id"])["stock"] == 10                                            # nothing before Confirm
    assert client.post("/api/agent/confirm", json={"token": r["token"]}).status_code == 200
    assert info(p["id"])["stock"] == 30
    r = client.post("/api/agent", json={"text": "水 补货 20"}).get_json()
    assert r["kind"] == "restock" and r["lang"] == "zh" and "补货 20" in r["summary"]
    assert client.post("/api/agent/cancel", json={"token": r["token"]}).status_code == 200
    assert info(p["id"])["stock"] == 30
    bad = client.post("/api/agent", json={"text": "restock 水"}).get_json()        # no amount: no card
    assert bad.get("action") != "preview"


def test_stock_and_restock_on_telegram(client, alerts_sent, monkeypatch):
    import alerts
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    calls = []
    monkeypatch.setattr(alerts, "telegram_api", lambda m, payload: calls.append((m, payload)) or True)
    p = product(client, stock_qty="4")
    say(client, "stock")
    assert "水: 4 in stock, 0 reserved, 4 available" in sent_texts(calls)[-1]
    say(client, "restock 水 6")
    data = calls[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    press(client, data)
    assert info(p["id"])["stock"] == 10


# ---------- products page / API ----------

def test_stock_fields_are_validated_under_their_field(client):
    login(client, "owner-pass")
    for body, field in (({"name": "A", "price": "1", "stock": "abc"}, "stock"),
                        ({"name": "A", "price": "1", "stock": "-3"}, "stock"),
                        ({"name": "A", "price": "1", "low_at": "1.5"}, "low_at"),
                        ({"name": "A", "price": "x"}, "price")):
        r = client.post("/api/products", json=body)
        assert r.status_code == 400 and r.get_json()["field"] == field, body
    p = client.post("/api/products", json={"name": "A", "price": "1"}).get_json()["product"]
    assert p["stock"] is None and p["low_at"] == 5
    assert client.post(f"/api/products/{p['id']}/stock", json={"add": 5}).status_code == 400   # untracked
    assert client.put(f"/api/products/{p['id']}", json={"stock": "4"}).get_json()["product"]["available"] == 4
    assert client.post(f"/api/products/{p['id']}/stock", json={"add": "x"}).status_code == 400
    assert client.post(f"/api/products/{p['id']}/stock", json={"add": -1}).get_json()["product"]["stock"] == 3
    page = client.get("/products").get_data(as_text=True)
    assert 'id="pe-stock"' in page and 'id="pe-low_at"' in page and "ui.ask(" in page and "prompt(" not in page


def test_only_the_owner_changes_stock(client):
    p = product(client)
    assert client.post(f"/api/products/{p['id']}/stock", json={"add": 5}).status_code == 401
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.post(f"/api/products/{p['id']}/stock", json={"add": 5}).status_code == 403
    assert info(p["id"])["stock"] == 10


def test_stats_low_stock_card(client, alerts_sent):
    p = product(client, stock_qty="3")
    product(client, name="茶", stock_qty="50")
    login(client, "owner-pass")
    low = client.get("/api/stats").get_json()["low_stock"]
    assert low == [{"name": "水", "unit": "桶", "available": 3, "low_at": 5}]
    assert 'id="low-stock"' in client.get("/stats").get_data(as_text=True)
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.get("/api/stats").get_json()["low_stock"] == []                  # the demo sees no real stock
    assert p


# ---------- demo ----------

def test_demo_orders_never_touch_real_stock(client, alerts_sent):
    p = product(client, stock_qty="10")
    o = Order(customer_name="Demo", lat=30.25, lng=119.72, note=fileapp.DEMO_TAG + "demo",
              items=f'[{{"id": "{p["id"]}", "name": "水", "unit": "桶", "price": 18, "qty": 4}}]')
    fileapp.store.add(o)
    assert info(p["id"])["available"] == 10                                         # no reservation
    fileapp._mark_delivered(o)
    fileapp.store.save()
    assert info(p["id"])["stock"] == 10 and alerts_sent == []
    client.get("/demo?k=" + fileapp.demo_key())                                    # the demo owner screen
    r = client.post("/api/orders", json={"name": "D", "lat": 30.25, "lng": 119.72,
                                         "items": [{"id": p["id"], "qty": 9}]})
    assert r.status_code == 200
    assert info(p["id"])["available"] == 10


# ---------- migration ----------

def test_stock_columns_migrate_twice_safely(tmp_path):
    path = str(tmp_path / "old.db")
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE products (id TEXT PRIMARY KEY, name TEXT NOT NULL, price REAL NOT NULL, "
                "unit TEXT NOT NULL DEFAULT '', active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL)")
    con.execute("INSERT INTO products VALUES ('p1', 'Water', 2, '', 1, 0)")
    con.commit()
    con.close()
    ProductStore(path)
    s = ProductStore(path)                                                         # a second start
    p = s.get("p1")
    assert (p["stock"], p["low_at"], p["alert_level"]) == (None, 5, 0)


def test_restock_unknown_product_says_so_and_lists_products(client):
    from conftest import login
    login(client, "owner-pass")
    client.post("/api/products", json={"name": "桶装水", "price": "18", "stock": "5"})
    r = client.post("/api/agent", json={"text": "可乐 补货 20"}).get_json()
    assert r["topic"] == "command_error" and "找不到这个商品" in r["reply"] and "桶装水" in r["reply"]
    r = client.post("/api/agent", json={"text": "restock 桶装水"}).get_json()
    assert r["topic"] == "command_error" and "数量是多少" in r["reply"]
