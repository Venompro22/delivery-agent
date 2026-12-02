"""Quiet customers (win-back): the rule (median gap between DELIVERED orders, 1.5x and at least 3 days), who is
skipped (open order, active repeat order, demo), the dashboard card, the 10:00 Telegram list (once a day,
never the same customer twice in 7 days) and the owner AI. Clock fixed at midday by set_clock."""
import time

import customers
import fileapp
import gps_agent
import pytest
import subscriptions
from conftest import login, login_driver, set_clock
from gps_agent import core
from models import Order, OrderStatus
from test_gps_agent import fresh_agent  # noqa: F401  (autouse: fresh skill memory)
from test_telegram_webhook import CHAT, SECRET, say, sent_texts

DAY = 86400


@pytest.fixture(autouse=True)
def noon(monkeypatch):
    """12:00 today, whatever the hour (TEST_CLOCK runs stay green)."""
    return set_clock(monkeypatch, 12)


def regular(name, phone, days_ago, now=None, demo=False, status=OrderStatus.DELIVERED):
    """Delivered orders `days_ago` days before now (one per value)."""
    now = now or time.time()
    for d in days_ago:
        fileapp.store.add(Order(customer_name=name, lat=30.25, lng=119.72, phone=phone, status=status,
                                created_at=now - d * DAY - 3600, delivered_at=now - d * DAY,
                                note=(fileapp.DEMO_TAG if demo else "") + "x"))


def names(rows):
    return [c["name"] for c in rows]


# ---------- the rule ----------

def test_quiet_after_one_and_a_half_times_the_usual_gap(client):
    regular("李娜", "13800000001", (25, 18, 11))       # every 7 days, last 11 days ago: 11 > 10.5
    regular("王芳", "13800000002", (24, 17, 10))       # every 7 days, last 10 days ago: 10 <= 10.5
    rows = customers.quiet_now()
    assert names(rows) == ["李娜"]
    assert rows[0]["every_days"] == 7 and rows[0]["since_days"] == 11 and rows[0]["phone"] == "13800000001"


def test_at_least_three_delivered_orders_and_three_days(client):
    regular("Two", "13800000003", (30, 20))                                     # 2 deliveries: never
    regular("Daily", "13800000004", (4, 3, 2))                                  # every day, 2 days ago: < 3 days
    regular("DailyLong", "13800000005", (5.5, 4.5, 3.5))                        # every day, 3.5 days ago: quiet
    regular("NotDelivered", "13800000006", (40, 30, 20), status=OrderStatus.CANCELLED)
    assert names(customers.quiet_now()) == ["DailyLong"]


def test_the_median_ignores_one_odd_gap(client):
    regular("Zhou", "13800000007", (60, 30, 23, 16))                            # gaps 30, 7, 7: median 7
    rows = customers.quiet_now()
    assert names(rows) == ["Zhou"] and rows[0]["every_days"] == 7


def test_open_orders_and_active_repeat_orders_are_skipped(client):
    regular("Open", "13800000011", (25, 18, 11))
    fileapp.store.add(Order(customer_name="Open", lat=30.25, lng=119.72, phone="13800000011",
                            status=OrderStatus.REQUESTED))                      # waiting for the shop
    regular("Repeat", "13800000012", (25, 18, 11))
    regular("Paused", "13800000013", (25, 18, 11))
    for name, phone in (("Repeat", "13800000012"), ("Paused", "13800000013")):
        src = next(o for o in fileapp.store.all() if o.phone == phone)
        s = subscriptions.create(src, 7, time.time() + 3 * DAY)
        if name == "Paused":
            subscriptions.act(s["id"], "pause")
    assert names(customers.quiet_now()) == ["Paused"]                           # a paused repeat order doesn't count


def test_demo_orders_never_count(client):
    regular("Demo", "13800000021", (25, 18, 11), demo=True)
    assert customers.quiet_now() == []


# ---------- the dashboard card ----------

def test_dashboard_card_with_a_reminder_to_copy(client):
    regular("李娜", "13800000001", (25, 18, 11))
    login(client, "owner-pass")
    d = client.get("/api/customers/quiet").get_json()
    assert d["customers"][0]["name"] == "李娜"
    assert d["customers"][0]["message"] == "李娜你好～最近需要送水吗？回我一下就给你送过去 😊"
    page = client.get("/").get_data(as_text=True)
    assert 'id="quiet-card"' in page and "/static/quiet.js" in page
    js = open("static/quiet.js", encoding="utf-8").read()
    assert "ui.copy(" in js and "Copy reminder" in js
    i18n = open("static/i18n.js", encoding="utf-8").read()
    assert '"Quiet customers": "好久没订的顾客"' in i18n and '"Copy reminder": "复制提醒"' in i18n
    client.post("/logout")
    login_driver(client)
    assert client.get("/api/customers/quiet").status_code == 403


# ---------- the 10:00 Telegram list ----------

def test_telegram_list_at_ten_once_a_day_and_not_again_within_seven_days(client, monkeypatch):
    t0 = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))                 # today 00:00
    regular("李娜", "13800000001", (25, 18, 11), now=t0 + 10 * 3600)
    sent = []
    send = lambda text, buttons=None: sent.append(text) or True                   # noqa: E731
    core.run_tick(send, t0 + 9 * 3600 + 59 * 60)
    assert sent == []                                                             # not before 10:00
    core.run_tick(send, t0 + 10 * 3600 + 5 * 60)
    assert len(sent) == 1
    assert "🔕 Quiet customers" in sent[0] and "• 李娜: usually every 7 days, last order 11 days ago" in sent[0]
    assert "好久没订的老顾客" in sent[0] and "📍 GPS agent" not in sent[0] and "13800000001" not in sent[0]
    core.run_tick(send, t0 + 10 * 3600 + 30 * 60)
    monkeypatch.setattr(core, "REGISTRY", [type(s)() for s in core.REGISTRY])   # a restart
    core.run_tick(send, t0 + 15 * 3600)
    assert len(sent) == 1                                                         # once a day
    core.run_tick(send, t0 + DAY + 10 * 3600 + 5 * 60)                            # tomorrow: still quiet ...
    assert len(sent) == 1                                                         # ... but sent < 7 days ago
    core.run_tick(send, t0 + 8 * DAY + 10 * 3600 + 5 * 60)                        # 8 days later: again
    assert len(sent) == 2


def test_a_failed_send_is_retried_and_not_remembered(client):
    t0 = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    regular("李娜", "13800000001", (25, 18, 11), now=t0 + 10 * 3600)
    answers, sent = [False], []

    def send(text, buttons=None):
        sent.append(text)
        return answers.pop(0) if answers else True
    core.run_tick(send, t0 + 10 * 3600 + 5 * 60)                                  # Telegram failed
    core.run_tick(send, t0 + 10 * 3600 + 16 * 60)                                 # retried 10 min later
    assert len(sent) == 2
    core.run_tick(send, t0 + 11 * 3600)
    assert len(sent) == 2


def test_nobody_quiet_means_no_message(client):
    t0 = time.mktime(time.localtime()[:3] + (0, 0, 0, 0, 0, -1))
    regular("Busy", "13800000031", (15, 8, 1), now=t0 + 10 * 3600)
    sent = []
    gps_agent.core.run_tick(lambda text, buttons=None: sent.append(text) or True, t0 + 10 * 3600 + 5 * 60)
    assert sent == []


# ---------- owner AI / Telegram questions ----------

def test_owner_ai_who_is_quiet(client, monkeypatch):
    login(client, "owner-pass")
    empty = client.post("/api/agent", json={"text": "who is quiet?"}).get_json()
    assert empty["topic"] == "quiet" and empty["reply"] == "Everyone is ordering as usual."
    regular("李娜", "13800000001", (25, 18, 11))
    en = client.post("/api/agent", json={"text": "who is quiet?"}).get_json()
    assert en["lang"] == "en" and en["reply"] == "• 李娜: usually every 7 days, last order 11 days ago"
    zh = client.post("/api/agent", json={"text": "谁好久没订了"}).get_json()
    assert zh["lang"] == "zh" and zh["reply"] == "• 李娜：平时 7 天一单，已经 11 天没订了"
    import alerts
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    calls = []
    monkeypatch.setattr(alerts, "telegram_api", lambda m, p: calls.append((m, p)) or True)
    say(client, "谁好久没订了")
    assert "李娜：平时 7 天一单" in sent_texts(calls)[-1]
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())                                   # the demo: no real list
    r = client.post("/api/agent", json={"text": "who is quiet?"}).get_json()
    assert "李娜" not in str(r)
