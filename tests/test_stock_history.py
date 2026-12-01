"""Stock history (stock_log), every path that can move stock (the Render 29-instead-of-28 report),
and demo orders hidden from the owner by default."""
import re
import threading
import time

import alerts
import db
import fileapp
import products
import pytest
import stock
from conftest import login, login_driver
from models import Order, OrderStatus
from products import ProductStore
from store import OrderStore
from test_shop import guest
import test_stock
from test_telegram_webhook import CHAT, SECRET, press, say, sent_texts

alerts_sent = test_stock.alerts_sent                                                 # fixture
info, owner_order, product = test_stock.info, test_stock.owner_order, test_stock.product
ARABIC = re.compile("[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")


def log(pid):
    return fileapp.product_store().history(pid, 100)


@pytest.fixture
def tg(client, monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    calls = []
    monkeypatch.setattr(alerts, "telegram_api", lambda m, payload: calls.append((m, payload)) or True)
    return calls


def confirm_last(client, calls):
    """Press Confirm under the last Telegram preview."""
    data = next(p for m, p in reversed(calls) if p.get("reply_markup"))["reply_markup"]["inline_keyboard"][0][0]
    press(client, data["callback_data"])
    return data["callback_data"]


# ---------- 1) every change writes one row ----------

def test_every_stock_change_is_logged(client, alerts_sent):
    p = product(client, name="桶装水", stock_qty="10")
    rows = [(r["delta"], r["stock_after"], r["reason"], r["who"]) for r in log(p["id"])]
    assert rows == [(10, 10, "created", "owner")]
    login(client, "owner-pass")
    client.post(f"/api/products/{p['id']}/stock", json={"add": 1})
    client.post(f"/api/products/{p['id']}/stock", json={"add": -1})
    client.post(f"/api/products/{p['id']}/stock", json={"add": 5, "reason": "restock"})
    client.put(f"/api/products/{p['id']}", json={"stock": "12", "stock_was": "15"})
    r = client.post("/api/agent", json={"text": "桶装水 补货 8"}).get_json()
    client.post("/api/agent/confirm", json={"token": r["token"]})
    client.post("/logout")
    oid = owner_order(client, p["id"], 2).get_json()["id"]
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/deliver")
    o = fileapp.store.get(oid)
    o.status = OrderStatus.PENDING                                                  # un-delivered
    fileapp.store.save()
    rows = list(reversed(log(p["id"])))
    assert [(r["delta"], r["stock_after"], r["reason"]) for r in rows] == [
        (10, 10, "created"), (1, 11, "adjust"), (-1, 10, "adjust"), (5, 15, "restock"), (-3, 12, "set"),
        (8, 20, "ai_restock"), (-2, 18, "delivered"), (2, 20, "undelivered")]
    assert rows[6]["ref"] == oid and rows[6]["who"] == "system" and rows[1]["ref"] is None
    assert info(p["id"])["stock"] == 20


def test_stock_and_its_log_commit_together(client, alerts_sent, monkeypatch):
    p = product(client, stock_qty="10")
    oid = owner_order(client, p["id"], 2).get_json()["id"]

    def broken(*args, **kwargs):
        raise RuntimeError("disk full")
    monkeypatch.setattr(products, "_log", broken)
    o = fileapp.store.get(oid)
    fileapp._mark_delivered(o)
    fileapp.store.save()                                                           # the hook fails: logged
    assert info(p["id"])["stock"] == 10                                             # rolled back together
    con = db.connect(fileapp.store.path)
    assert con.execute("SELECT COUNT(*) FROM stock_moves").fetchone()[0] == 0       # ledger too: can retry
    con.close()
    with pytest.raises(RuntimeError):
        fileapp.product_store().move_stock({p["id"]: 5}, "adjust", "owner")
    assert info(p["id"])["stock"] == 10


def test_history_api_last_30_owner_only(client, alerts_sent):
    p = product(client, stock_qty="0")
    login(client, "owner-pass")
    for _ in range(35):
        client.post(f"/api/products/{p['id']}/stock", json={"add": 1})
    rows = client.get(f"/api/products/{p['id']}/stock-log").get_json()["rows"]
    assert len(rows) == 30 and rows[0]["stock_after"] == 35                         # newest first
    page = client.get("/products").get_data(as_text=True)
    assert "stockHistory(" in page and "ui.list(" in page
    client.post("/logout")
    login_driver(client)
    assert client.get(f"/api/products/{p['id']}/stock-log").status_code == 403
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.get(f"/api/products/{p['id']}/stock-log").status_code == 403


def test_history_question_in_the_ai_box_and_telegram(client, alerts_sent, tg):
    p = product(client, name="桶装水", stock_qty="10")
    oid = owner_order(client, p["id"], 2).get_json()["id"]
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/deliver")
    en = client.post("/api/agent", json={"text": "stock history 桶装水"}).get_json()   # English around a name
    assert en["topic"] == "stock_history" and f"-2 → 8  Delivered (order {oid})" in en["reply"]
    product(client, name="Water", stock_qty="3")
    login(client, "owner-pass")
    w = client.post("/api/agent", json={"text": "stock history Water"}).get_json()["reply"]
    assert w.startswith("Water:") and "+3 → 3  Created" in w
    zh = client.post("/api/agent", json={"text": "桶装水 库存记录"}).get_json()["reply"]
    assert zh.count("\n") == 2 and "+10 → 10  新建" in zh and not ARABIC.search(zh)
    ask = client.post("/api/agent", json={"text": "stock history"}).get_json()["reply"]
    assert "Which product" in ask
    say(client, "桶装水 库存记录")
    assert "送达" in sent_texts(tg)[-1]


def test_ten_rows_at_most_in_the_ai_reply(client, alerts_sent):
    p = product(client, name="Water", stock_qty="0")
    login(client, "owner-pass")
    for _ in range(15):
        client.post(f"/api/products/{p['id']}/stock", json={"add": 1})
    reply = client.post("/api/agent", json={"text": "stock history Water"}).get_json()["reply"]
    assert reply.count("\n") == 10


# ---------- 2) the suspects of the Render report ----------

def test_the_reported_flow_ends_at_28(client, alerts_sent, tg):
    """AI restock to 30 (from untracked), a /shop order of 2, accepted, delivered from Telegram;
    plus Telegram re-sending the same callback and a second preview being confirmed."""
    p = product(client, name="桶装水", stock_qty="")
    say(client, "桶装水 补货 30")
    confirm_last(client, tg)
    assert info(p["id"])["stock"] == 30
    oid = guest(client, [{"id": p["id"], "qty": 2}], name="youssef").get_json()["id"]
    login(client, "owner-pass")
    assert client.post(f"/api/orders/{oid}/confirm").status_code == 200
    say(client, "mark youssef delivered")
    first = confirm_last(client, tg)
    assert fileapp.store.get(oid).status == OrderStatus.DELIVERED and info(p["id"])["stock"] == 28
    press(client, first)                                                           # Telegram retries the update
    say(client, "mark youssef delivered")                                          # a second card, confirmed too
    confirm_last(client, tg)
    assert info(p["id"])["stock"] == 28
    assert [r["delta"] for r in log(p["id"])] == [-2, 30]


def test_edit_dialog_never_writes_back_a_stale_stock(client, alerts_sent):
    p = product(client, stock_qty="30")
    oid = owner_order(client, p["id"], 2).get_json()["id"]
    login(client, "owner-pass")
    seen = info(p["id"])["stock"]                                                   # the page loaded: 30
    client.post(f"/api/orders/{oid}/deliver")                                       # 28 now
    assert client.put(f"/api/products/{p['id']}", json={"price": "20"}).status_code == 200   # price only
    assert info(p["id"])["stock"] == 28
    r = client.put(f"/api/products/{p['id']}", json={"stock": "29", "stock_was": str(seen)})  # stale dialog
    assert r.status_code == 409 and r.get_json()["field"] == "stock" and "now 28" in r.get_json()["error"]
    assert info(p["id"])["stock"] == 28
    assert client.put(f"/api/products/{p['id']}", json={"stock": "29", "stock_was": "28"}).status_code == 200
    assert info(p["id"])["stock"] == 29 and log(p["id"])[0]["delta"] == 1
    page = client.get("/products").get_data(as_text=True)
    assert "body.stock_was = stockInput.dataset.was" in page                       # the dialog sends what it saw


def test_plus_minus_and_restock_are_relative(client, alerts_sent):
    p = product(client, stock_qty="10")
    login(client, "owner-pass")
    oid = owner_order(client, p["id"], 2).get_json()["id"]
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/deliver")                                       # 8, while the page shows 10
    client.post(f"/api/products/{p['id']}/stock", json={"add": 1})
    client.post(f"/api/products/{p['id']}/stock", json={"add": 4, "reason": "restock"})
    assert info(p["id"])["stock"] == 13


def test_ai_restock_of_an_untracked_product_is_one_atomic_update(client, alerts_sent):
    p = product(client, stock_qty="")
    ok, _ = stock.run_restock({"product_id": p["id"], "qty": 30})
    assert ok and info(p["id"])["stock"] == 30 and len(log(p["id"])) == 1


def test_postgres_translation_of_the_stock_sql():
    assert db.translate("INSERT OR IGNORE INTO stock_moves (order_id, at) VALUES (?, ?)", True) == \
        "INSERT INTO stock_moves (order_id, at) VALUES (%s, %s) ON CONFLICT DO NOTHING"
    assert db.translate("UPDATE products SET stock = stock + ? WHERE id = ? AND stock IS NOT NULL", True) == \
        "UPDATE products SET stock = stock + %s WHERE id = %s AND stock IS NOT NULL"
    assert db.translate("UPDATE products SET stock = ? WHERE id = ? AND stock IS NOT DISTINCT FROM ?", True) == \
        "UPDATE products SET stock = %s WHERE id = %s AND stock IS NOT DISTINCT FROM %s"
    assert re.search(r"stock\s+INTEGER,", db.translate(products.SCHEMA, False))   # never REAL / DOUBLE
    assert "BIGSERIAL PRIMARY KEY" in db.translate(products.LOG_SCHEMA, False)


def test_ensure_tables_ignores_only_duplicate_errors(monkeypatch):
    import psycopg

    class Con:
        def __init__(self, error):
            self.error = error

        def execute(self, sql):
            raise self.error

        def rollback(self):
            pass

        def close(self):
            pass
    monkeypatch.setattr(db, "connect", lambda path: Con(psycopg.errors.UniqueViolation("pg_type")))
    db.ensure_tables("x", "CREATE TABLE IF NOT EXISTS t (a INTEGER)")              # the other process won
    monkeypatch.setattr(db, "connect", lambda path: Con(psycopg.errors.SyntaxError("bad")))
    with pytest.raises(psycopg.errors.SyntaxError):
        db.ensure_tables("x", "CREATE TABLE oops")


def test_no_product_cache_two_stores_agree(client, alerts_sent):
    p = product(client, stock_qty="10")
    other = ProductStore(fileapp.product_store().path)                             # another process
    other.move_stock({p["id"]: -3}, "adjust", "owner")
    assert fileapp.product_store().get(p["id"])["stock"] == 7


def test_minute_watch_and_agent_ticks_never_move_stock(client, alerts_sent):
    p = product(client, stock_qty="10")
    oid = owner_order(client, p["id"], 2).get_json()["id"]
    login(client, "owner-pass")
    client.post(f"/api/orders/{oid}/deliver")
    fileapp.gps_watch()
    import gps_agent
    gps_agent.tick()
    fileapp.store.save()
    assert info(p["id"])["stock"] == 8 and len(log(p["id"])) == 2


def test_two_threads_saving_never_fake_an_undelivery(client, alerts_sent, monkeypatch):
    """A save paused in its database write while another thread delivers and saves: without the lock
    the paused one reported delivered → pending (stock +n) on resume."""
    p = product(client, stock_qty="10")
    oid = owner_order(client, p["id"], 2).get_json()["id"]
    order = fileapp.store.get(oid)
    order.note += " (edited)"                                                       # something for T1 to write
    real, paused, go = db.connect, threading.Event(), threading.Event()

    def slow_connect(path, *a, **kw):
        if threading.current_thread().name == "t1" and not paused.is_set():
            paused.set()
            go.wait(2)
        return real(path, *a, **kw)
    monkeypatch.setattr(db, "connect", slow_connect)
    t1 = threading.Thread(target=fileapp.store.save, name="t1")
    t1.start()
    assert paused.wait(2)
    fileapp._mark_delivered(order)
    t2 = threading.Thread(target=fileapp.store.save, name="t2")
    t2.start()
    time.sleep(0.2)
    go.set()
    t1.join(3)
    t2.join(3)
    fileapp.store.save()
    assert info(p["id"])["stock"] == 8
    assert [r["reason"] for r in log(p["id"])] == ["delivered", "created"]


def test_a_failing_hook_never_hides_the_saved_order(client, monkeypatch):
    import store
    monkeypatch.setattr(store, "STATUS_HOOKS", [lambda changes: 1 / 0])
    s = OrderStore(fileapp.store.path)
    o = s.add(Order(customer_name="X", lat=30.2, lng=119.7))
    o.status = OrderStatus.CANCELLED
    assert s.save() == 1 and OrderStore(fileapp.store.path).get(o.id).status == OrderStatus.CANCELLED


# ---------- 3) demo orders out of the owner's way ----------

def demo_and_real():
    real = fileapp.store.add(Order(customer_name="Real", lat=30.2, lng=119.7, price=20))
    demo = fileapp.store.add(Order(customer_name="Demo", lat=30.2, lng=119.7, price=50,
                                   note=fileapp.DEMO_TAG + "demo"))
    for o in (real, demo):
        fileapp._mark_delivered(o)
    fileapp.store.save()
    return real, demo


def test_owner_pages_hide_demo_orders_unless_asked(client):
    real, demo = demo_and_real()
    pending = fileapp.store.add(Order(customer_name="DemoOpen", lat=30.2, lng=119.7, note=fileapp.DEMO_TAG + "x"))
    login(client, "owner-pass")
    names = [o["name"] for o in client.get("/api/orders").get_json()]
    assert names == ["Real"]
    assert sorted(o["name"] for o in client.get("/api/orders?demo=1").get_json()) == ["Demo", "DemoOpen", "Real"]
    assert pending.id not in [s["id"] for s in client.get("/api/route").get_json()["stops"]]
    assert pending.id in [s["id"] for s in client.get("/api/route?demo=1").get_json()["stops"]]
    assert client.get("/api/stats").get_json()["revenue_today"] == 20
    assert client.get("/api/stats?demo=1").get_json()["revenue_today"] == 70
    for page in ("/", "/orders", "/stats"):
        html = client.get(page).get_data(as_text=True)
        assert "data-demo-toggle" in html and "Show demo orders" in html, page
    assert "localStorage.getItem('showDemo')" in client.get("/orders").get_data(as_text=True)


def test_demo_visitors_still_see_their_demo_orders(client):
    real, demo = demo_and_real()
    client.get("/demo?k=" + fileapp.demo_key())
    names = [o["name"] for o in client.get("/api/orders").get_json()]
    assert "Demo" in names and "Real" not in names
    assert "data-demo-toggle" not in client.get("/").get_data(as_text=True)
