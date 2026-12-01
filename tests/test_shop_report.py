"""The daily shop report (22:00 and on demand): money with week-over-week, orders, new customers,
top products, low stock with a restock suggestion, drivers; demo excluded, empty days skipped,
one message a day, split cleanly under Telegram's limit."""
import json
import re
import time

import fileapp
import gps_agent
import pytest
import shop_report
from conftest import login
from gps_agent import core
from models import Order, OrderStatus
import test_gps_agent
import test_gps_agent_phase2
from test_gps_agent_phase2 import at_local, report_day
from test_telegram_webhook import CHAT, SECRET, say, sent_texts

pytestmark = pytest.mark.usefixtures("midday")   # "today" is always 12:00, whatever the hour the suite runs at

fresh_agent = test_gps_agent.fresh_agent                       # autouse: fresh skill memory per test
_no_telegram_env = test_gps_agent_phase2._no_telegram_env
ARABIC = re.compile("[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
TODAY = shop_report.day_start(time.time())
NOW = TODAY + 21 * 3600                                      # the report "so far" at 21:00
LAST_WEEK = shop_report.week_before(TODAY)


def item(name, qty, price, pid=None):
    return {"id": pid or name, "name": name, "unit": "桶", "price": price, "qty": qty}


def sold(name="Li", phone="13800000001", price=36.0, items=None, at=TODAY + 10 * 3600, paid=True, demo=False,
         created=None):
    o = Order(customer_name=name, lat=30.25, lng=119.72, phone=phone, price=price,
              items=json.dumps(items if items is not None else [item("桶装水", 2, 18)], ensure_ascii=False),
              note=(fileapp.DEMO_TAG if demo else "") + "x", status=OrderStatus.DELIVERED,
              created_at=created or at - 600, delivered_at=at, paid_at=at if paid else None)
    return fileapp.store.add(o)


@pytest.fixture
def quiet(client, monkeypatch):
    monkeypatch.setattr(fileapp, "_notify_new_request", lambda order, summary: None)
    import stock
    monkeypatch.setattr(stock, "notify", lambda text: None)


def test_numbers_match_api_stats_for_the_same_day(client, quiet):
    sold(price=36, items=[item("桶装水", 2, 18)])
    sold(name="Wang", phone="13800000002", price=9, items=[item("茶", 2, 4.5)], paid=False)
    sold(name="Zhao", phone="13800000003", price=54, items=[item("桶装水", 3, 18)], at=TODAY + 12 * 3600)
    n = shop_report.numbers(TODAY, NOW)
    login(client, "owner-pass")
    s = client.get("/api/stats").get_json()
    assert n["revenue"] == s["revenue_today"] == 99
    assert n["delivered"] == s["delivered"][-1] == 3
    assert n["paid"] == 90 and n["to_collect"] == 9 == s["to_collect"]
    assert [(p["name"], p["qty"], p["revenue"]) for p in n["top"]] == \
        [(p["name"], p["qty"], p["revenue"]) for p in s["top_products"]][:5] == [("桶装水", 5, 90), ("茶", 2, 9)]


def test_week_over_week_percent(client, quiet):
    sold(price=40, at=LAST_WEEK + 9 * 3600)
    sold(price=50, phone="13800000002")
    sold(price=999, phone="13800000003", at=LAST_WEEK + 23 * 3600)                # after 21:00 last week: not compared
    n = shop_report.numbers(TODAY, NOW)
    assert (n["revenue"], n["last_week"], n["change_pct"]) == (50, 40, 25)
    en, zh = shop_report.build(TODAY, NOW)
    weekday = shop_report.WEEKDAYS[time.localtime(TODAY).tm_wday]
    assert f"vs last {weekday[0]} ¥40: +25%" in en and f"上{weekday[1]} ¥40：+25%" in zh
    fileapp.store.orders = [o for o in fileapp.store.orders if o.price != 40]
    en, _ = shop_report.build(TODAY, NOW)
    assert "no sales then" in en


def test_new_customers_are_first_orders_ever_by_phone(client, quiet):
    sold(phone="13800000001", at=TODAY - 30 * 86400)                               # an old customer ...
    sold(phone="13800000001")                                                      # ... ordering again today
    sold(phone="13800000002")                                                      # new today
    sold(phone="13800000002", at=TODAY + 11 * 3600)                                # the same new one, twice
    sold(phone="")                                                                 # no phone: not counted
    sold(phone="13800000009", demo=True)                                           # demo: never counted
    assert shop_report.numbers(TODAY, NOW)["new_customers"] == 1


def test_low_stock_with_a_restock_suggestion(client, quiet):
    login(client, "owner-pass")
    p = client.post("/api/products", json={"name": "Water", "price": "2", "stock": "3", "low_at": "5"}).get_json()
    client.post("/api/products", json={"name": "Tea", "price": "2", "stock": "50", "low_at": "5"})
    sold()
    n = shop_report.numbers(TODAY, NOW)
    assert [(x["name"], x["available"], x["restock"]) for x in n["low_stock"]] == [("Water", 3, 7)]   # back to 2 x 5
    en, zh = shop_report.build(TODAY, NOW)
    assert "• Water: 3 available (alert at 5) → restock 7" in en and "建议补货 7" in zh
    assert p["ok"]


def test_demo_orders_never_count(client, quiet):
    sold(price=100, demo=True, phone="13800000009")
    assert shop_report.build(TODAY, NOW) is None                                   # only demo activity: no report
    sold(price=20)
    n = shop_report.numbers(TODAY, NOW)
    assert n["revenue"] == 20 and n["delivered"] == 1 and n["new_customers"] == 1


def test_orders_section_counts_cancelled_and_open(client, quiet):
    t = max(TODAY + 1, time.time() - 60)                                           # today, whatever the clock says
    sold(at=t, created=t)
    login(client, "owner-pass")
    for name in ("A", "B"):
        client.post("/api/orders", json={"name": name, "lat": 30.25, "lng": 119.72})
    oid = next(o.id for o in fileapp.store.all() if o.customer_name == "A")
    client.post(f"/api/orders/{oid}/cancel")
    assert fileapp.store.get(oid).cancelled_at is not None
    n = shop_report.numbers(TODAY, time.time())
    assert (n["delivered"], n["cancelled"], n["open"]) == (1, 1, 1)
    en, zh = shop_report.build(TODAY, time.time())
    assert "Delivered 1 · cancelled 1 · open 1 · new customers 1" in en and "送达 1 · 取消 1 · 进行中 1" in zh


def test_empty_day_is_skipped_and_marked_done(client, quiet):
    assert shop_report.build(TODAY, NOW) is None
    sent = []
    gps_agent.core.run_tick(lambda text, buttons=None: sent.append(text) or True, at_local(22, 5))
    assert sent == []
    from gps_agent.skills import daily_report
    assert not daily_report.claim(time.strftime("%Y-%m-%d", time.localtime(at_local(22, 5))), at_local(22, 30))


def test_one_report_a_day_with_every_section_english_then_chinese(client, quiet, monkeypatch):
    uid, late = report_day()                                                       # a driver's day (GPS lines)
    sold(price=36, at=at_local(20, 30))
    sent = []
    send = lambda text, buttons=None: sent.append(text) or True                    # noqa: E731
    gps_agent.core.run_tick(send, at_local(21, 59))
    assert sent == []                                                              # not before 22:00
    gps_agent.core.run_tick(send, at_local(22, 5))
    assert len(sent) == 1
    text = sent[0]
    assert text.index("📊 Daily report") < text.index("💰 Money") < text.index("📦 Orders") < \
        text.index("🏆 Top products") < text.index("🚚 Drivers") < text.index("日报") < text.index("💰 收入")
    assert "Ahmed: 12.0 km" in text and "📍 GPS agent" not in text and not ARABIC.search(text)
    for h, m in ((22, 20), (23, 0), (23, 59)):
        gps_agent.core.run_tick(send, at_local(h, m))
    monkeypatch.setattr(core, "REGISTRY", [type(s)() for s in core.REGISTRY])     # a restart
    gps_agent.core.run_tick(send, at_local(23, 30))
    assert len(sent) == 1


def test_a_long_report_is_split_cleanly(client, quiet, monkeypatch):
    from gps_agent.skills import daily_report
    lines = [f"• driver {i}: " + "x" * 60 for i in range(150)]
    monkeypatch.setattr(daily_report, "build", lambda start, now: ("📊 Daily report\n\n🚚 Drivers\n" + "\n".join(lines),
                                                                   "📊 日报\n\n🚚 司机\n" + "\n".join(lines)))
    sent = []
    gps_agent.core.run_tick(lambda text, buttons=None: sent.append(text) or True, at_local(22, 5))
    assert len(sent) >= 3 and all(len(t) <= 4000 for t in sent)
    assert all(line in "\n".join(sent) for line in lines)                         # nothing cut off
    assert all(t.split("\n")[0].startswith(("📊", "•", "🚚")) for t in sent)      # cut between lines


def test_on_demand_report_in_the_ai_box_and_telegram(client, quiet, monkeypatch):
    t = max(TODAY + 1, time.time() - 60)
    sold(price=36, at=t, created=t)
    login(client, "owner-pass")
    for cmd in ("report", "今日报告", "Report?"):
        r = client.post("/api/agent", json={"text": cmd}).get_json()
        assert r["topic"] == "report" and "💰 Money" in r["reply"] and "💰 收入" in r["reply"], cmd
    assert client.post("/api/agent", json={"text": "report Li as late"}).get_json().get("topic") != "report"
    import alerts
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    calls = []
    monkeypatch.setattr(alerts, "telegram_api", lambda m, p: calls.append((m, p)) or True)
    say(client, "今日报告")
    assert "Revenue ¥36" in "\n".join(sent_texts(calls))
    sent = []                                                                      # the 22:00 one still goes out
    gps_agent.core.run_tick(lambda text, buttons=None: sent.append(text) or True, at_local(22, 5))
    assert len(sent) == 1
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())                                    # the demo: no real report
    r = client.post("/api/agent", json={"text": "report"}).get_json()
    assert r.get("topic") != "report" and "Revenue ¥36" not in json.dumps(r, ensure_ascii=False)


def test_empty_on_demand_report(client):
    login(client, "owner-pass")
    assert "No activity today yet" in client.post("/api/agent", json={"text": "report"}).get_json()["reply"]
