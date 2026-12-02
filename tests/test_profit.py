"""Profit = revenue (delivered orders + ticket sales) - cost of goods delivered - expenses: the cost snapshot at
delivery, water tickets, unknown costs, expenses, the Stats numbers, AI commands, the report line, the demo.
Clock fixed at midday."""
import json
import time

import fileapp
import profit
import pytest
import shop_report
import stock
import tickets
from conftest import login, login_driver
from models import Order

pytestmark = pytest.mark.usefixtures("midday")   # today / this month never cross midnight

PHONE = "13800138000"


@pytest.fixture
def shop(client, monkeypatch):
    """桶装水 ¥18 (cost ¥10) and 茶 ¥4.5 (cost unknown)."""
    monkeypatch.setattr(stock, "notify", lambda text: None)
    monkeypatch.setattr(tickets, "notify", lambda text: None)
    login(client, "owner-pass")
    water = client.post("/api/products", json={"name": "桶装水", "price": "18", "cost": "10"}).get_json()["product"]
    tea = client.post("/api/products", json={"name": "茶", "price": "4.5"}).get_json()["product"]
    return {"water": water["id"], "tea": tea["id"]}


def delivered(client, items, phone=PHONE):
    """An order typed in by the owner, then delivered."""
    login(client, "owner-pass")
    oid = client.post("/api/orders", json={"name": "Li", "phone": phone, "lat": 30.25, "lng": 119.72,
                                           "items": items}).get_json()["id"]
    assert client.post(f"/api/orders/{oid}/deliver", json={}).status_code == 200
    return oid


def today():
    return profit.compute(*profit.windows(time.time())["today"])


# ---------- products ----------

def test_cost_price_is_a_product_field(client, shop):
    p = next(x for x in client.get("/api/products?all=1").get_json() if x["id"] == shop["water"])
    assert p["cost"] == 10
    for bad in ("x", "-1"):
        r = client.post("/api/products", json={"name": "A", "price": "1", "cost": bad})
        assert r.status_code == 400 and r.get_json()["field"] == "cost"
    assert client.put(f"/api/products/{shop['water']}", json={"cost": ""}).get_json()["product"]["cost"] is None
    page = client.get("/products").get_data(as_text=True)
    assert 'id="pe-cost"' in page and 'id="p-cost"' in page


# ---------- cost of goods ----------

def test_each_line_keeps_its_cost_from_delivery_time(client, shop):
    login(client, "owner-pass")
    placed = client.post("/api/orders", json={"name": "Li", "lat": 30.25, "lng": 119.72,
                                              "items": [{"id": shop["water"], "qty": 2}]}).get_json()["id"]
    assert "cost" not in json.loads(fileapp.store.get(placed).items)[0]           # not before delivery
    client.post(f"/api/orders/{placed}/deliver", json={})
    assert json.loads(fileapp.store.get(placed).items)[0]["cost"] == 10
    client.put(f"/api/products/{shop['water']}", json={"cost": "12"})           # the supplier raises the price
    assert today()["goods"] == 20                                                # history unchanged
    delivered(client, [{"id": shop["water"], "qty": 1}])
    assert today()["goods"] == 20 + 12


def test_profit_math_with_water_tickets(client, shop):
    login(client, "owner-pass")
    plan = client.post("/api/ticket-plans", json={"name": "10 张", "product_id": shop["water"], "tickets": "10",
                                                  "price": "160"}).get_json()["plan"]["id"]
    client.post("/api/tickets/sell", json={"phone": PHONE, "plan_id": plan, "method": "cash"})
    oid = delivered(client, [{"id": shop["water"], "qty": 2}])                    # paid with 2 tickets
    assert fileapp.store.get(oid).price == 0
    client.post("/api/expenses", json={"category": "fuel", "amount": "30"})
    c = today()
    assert (c["order_revenue"], c["ticket_sales"], c["revenue"]) == (0, 160, 160)
    assert c["goods"] == 20                                                       # ticket-paid units still cost
    assert c["expenses"] == 30 and c["profit"] == 160 - 20 - 30
    assert c["margin_pct"] == round((160 - 20) / 160 * 100)


def test_unknown_costs_are_listed_and_the_margin_is_not_guessed(client, shop):
    delivered(client, [{"id": shop["water"], "qty": 1}, {"id": shop["tea"], "qty": 2}])
    c = today()
    assert c["goods"] == 10 and c["unknown"] == [{"name": "茶", "qty": 2}] and c["margin_pct"] is None
    assert c["profit"] == 18 + 9 - 10
    s = client.get("/api/profit").get_json()
    assert s["month"]["unknown"] == [{"name": "茶", "qty": 2}] and s["month"]["margin_pct"] is None


# ---------- expenses ----------

def test_expenses_add_list_delete(client, shop):
    for body, field in (({"category": "party", "amount": "5"}, "category"),
                        ({"category": "fuel", "amount": "0"}, "amount"),
                        ({"category": "fuel", "amount": "x"}, "amount"),
                        ({"category": "fuel", "amount": "5", "note": "بنزين"}, "note"),
                        ({"category": "fuel", "amount": "5", "day": "yesterday"}, "day")):
        r = client.post("/api/expenses", json=body)
        assert r.status_code == 400 and r.get_json()["field"] == field, body
    assert client.post("/api/expenses", data={"category": "fuel"}).status_code == 400       # JSON only
    client.post("/api/expenses", json={"category": "rent", "amount": "2000", "note": "December"})
    client.post("/api/expenses", json={"category": "fuel", "amount": "50"})
    lt = time.localtime()
    last_month = time.strftime("%Y-%m-%d", time.localtime(time.mktime((lt.tm_year, lt.tm_mon, 0, 12, 0, 0, 0, 0, -1))))
    client.post("/api/expenses", json={"category": "salary", "amount": "999", "day": last_month})
    d = client.get("/api/expenses").get_json()
    assert d["total"] == 2050 and sorted(e["category"] for e in d["expenses"]) == ["fuel", "rent"]
    rent = next(e for e in d["expenses"] if e["category"] == "rent")
    assert client.delete(f"/api/expenses/{rent['id']}").status_code == 200
    assert client.delete(f"/api/expenses/{rent['id']}").status_code == 404
    assert client.get("/api/expenses").get_json()["total"] == 50
    page = client.get("/stats").get_data(as_text=True)
    assert 'id="expenses-card"' in page and 'id="chart-profit"' in page


def test_owner_only(client, shop):
    client.post("/logout")
    login_driver(client)
    assert client.get("/api/profit").status_code == 403 and client.get("/api/expenses").status_code == 403
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.get("/api/profit").status_code == 403
    assert client.post("/api/expenses", json={"category": "fuel", "amount": "5"}).status_code == 403
    assert 'id="profit-box"' not in client.get("/stats").get_data(as_text=True)


# ---------- the Stats numbers ----------

def test_stats_today_week_month_and_30_days(client, shop):
    delivered(client, [{"id": shop["water"], "qty": 3}])
    client.post("/api/expenses", json={"category": "bottles", "amount": "4"})
    s = client.get("/api/profit").get_json()
    assert s["today"]["profit"] == 54 - 30 - 4 and s["week"]["profit"] == s["today"]["profit"]
    assert s["month"]["revenue"] >= 54
    assert len(s["days"]) == 30 and s["days"][-1]["profit"] == s["today"]["profit"]
    assert s["days"][-1]["revenue"] == 54 and s["days"][0]["revenue"] == 0


# ---------- owner AI / Telegram ----------

def test_ai_profit_and_expense_commands(client, shop):
    delivered(client, [{"id": shop["water"], "qty": 2}])
    login(client, "owner-pass")
    en = client.post("/api/agent", json={"text": "profit today"}).get_json()
    assert en["topic"] == "profit" and en["reply"] == "Profit today: ¥16 (revenue ¥36, goods ¥20, expenses ¥0)"
    assert client.post("/api/agent", json={"text": "今天利润"}).get_json()["reply"].startswith("今天利润 ¥16")
    assert client.post("/api/agent", json={"text": "本月利润"}).get_json()["reply"].startswith("本月利润")
    week = client.post("/api/agent", json={"text": "profit this week"}).get_json()["reply"]
    assert week.startswith("Profit this week")
    card = client.post("/api/agent", json={"text": "expense fuel 50"}).get_json()
    assert card["action"] == "preview" and card["kind"] == "expense_add" and "fuel ¥50" in card["summary"]
    assert client.get("/api/expenses").get_json()["total"] == 0                    # nothing before Confirm
    assert client.post("/api/agent/cancel", json={"token": card["token"]}).status_code == 200
    assert client.get("/api/expenses").get_json()["total"] == 0
    zh = client.post("/api/agent", json={"text": "油费 50"}).get_json()
    assert zh["kind"] == "expense_add" and "油费 ¥50" in zh["summary"]
    assert client.post("/api/agent/confirm", json={"token": zh["token"]}).status_code == 200
    assert client.get("/api/expenses").get_json()["total"] == 50
    month = client.post("/api/agent", json={"text": "expenses this month"}).get_json()["reply"]
    assert month.startswith("Expenses this month: ¥50") and "fuel ¥50" in month
    assert client.post("/api/agent", json={"text": "本月支出"}).get_json()["reply"].startswith("本月支出 ¥50")
    assert client.post("/api/agent", json={"text": "profit today"}).get_json()["reply"].startswith("Profit today: ¥-34")


# ---------- report and demo ----------

def test_daily_report_line(client, shop):
    delivered(client, [{"id": shop["water"], "qty": 2}, {"id": shop["tea"], "qty": 1}])
    client.post("/api/expenses", json={"category": "fuel", "amount": "5"})
    now = time.time()
    en, zh = shop_report.build(shop_report.day_start(now), now)
    assert "💰 Profit today: ¥15.50 (revenue ¥40.50, goods ¥20, expenses ¥5) (some costs unknown)" in en
    assert "今日利润：¥15.50（收入 ¥40.50，货品成本 ¥20，支出 ¥5）（部分成本未知）" in zh


def test_demo_orders_never_count(client, shop):
    items = f'[{{"id": "{shop["water"]}", "name": "桶装水", "unit": "", "price": 18, "qty": 10}}]'
    o = fileapp.store.add(Order(customer_name="Demo", lat=30.25, lng=119.72, price=180, note=fileapp.DEMO_TAG + "x",
                                items=items))
    fileapp._mark_delivered(o)
    fileapp.store.save()
    assert "cost" not in json.loads(o.items)[0]                                  # no snapshot for the demo
    c = today()
    assert (c["revenue"], c["goods"], c["profit"]) == (0, 0, 0)


def test_a_redelivery_keeps_the_first_cost(client, shop):
    from models import OrderStatus
    oid = delivered(client, [{"id": shop["water"], "qty": 2}])
    o = fileapp.store.get(oid)
    o.status, o.delivered_at = OrderStatus.PENDING, None                          # un-delivered
    fileapp.store.save()
    client.put(f"/api/products/{shop['water']}", json={"cost": "15"})
    fileapp._mark_delivered(o)                                                    # delivered again
    fileapp.store.save()
    assert json.loads(o.items)[0]["cost"] == 10 and today()["goods"] == 20


def test_stats_page_has_the_one_step_expense_dialog(client):
    from conftest import login
    login(client, "owner-pass")
    html = client.get("/stats").get_data(as_text=True)
    assert 'id="exp-dlg"' in html and 'id="exp-day"' in html and 'id="exp-category"' in html


def test_expense_on_another_day_and_field_errors(client):
    from conftest import login
    login(client, "owner-pass")
    r = client.post("/api/expenses", json={"category": "fuel", "amount": "50", "day": "2026-11-01"})
    assert r.status_code == 200
    r = client.post("/api/expenses", json={"category": "fuel", "amount": "abc"})
    assert r.status_code == 400 and r.get_json()["field"] == "amount"
    r = client.post("/api/expenses", json={"category": "fuel", "amount": "5", "day": "01/11/2026"})
    assert r.status_code == 400 and r.get_json()["field"] == "day"
