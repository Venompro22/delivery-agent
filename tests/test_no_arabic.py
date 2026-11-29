"""The app never shows or sends Arabic script. Darija typed by a user is still understood as input,
but no page, script, reply, error or Telegram message ever contains an Arabic-script character."""
import json
import os
import re
import time

import alerts
import db
import fileapp
import gps_agent
import owner_ai
from conftest import login
from models import Order
from test_customer_ordering import as_customer, owner_adds_products
from test_gps_agent import BASE, at, driver

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Arabic, Arabic Supplement, Presentation Forms A, Presentation Forms B
ARABIC = re.compile("[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")
DARIJA = ["شحال دخلنا اليوم؟", "شكون أحسن ليفرور؟", "شكون المعطلين دابا؟", "شنو كيتباع بزاف؟",
          "زيد سلعة Water 2 bottle", "عطي كريم ل Ahmed", "فين Ahmed؟", "مرحبا", "ﻣﺮﺣﺒﺎ"]   # last: presentation forms


def dump(x) -> str:
    return json.dumps(x, ensure_ascii=False)


def test_no_arabic_in_templates_and_static_files():
    found = []
    for folder in ("templates", "static"):
        for dirpath, dirs, files in os.walk(os.path.join(ROOT, folder)):
            dirs[:] = [d for d in dirs if d != "vendor"]                   # third-party files
            for name in files:
                path = os.path.join(dirpath, name)
                try:
                    with open(path, encoding="utf-8") as f:
                        text = f.read()
                except UnicodeDecodeError:
                    continue                                                # images, fonts
                found += [f"{os.path.relpath(path, ROOT)}:{n}" for n, line in enumerate(text.split("\n"), 1)
                          if ARABIC.search(line)]
    assert found == [], found


def test_scrub_covers_every_arabic_block():
    s = "Kehu ا ݐ ﭐ ﹰ ﻿ 王芳 ok"
    assert not ARABIC.search(owner_ai.scrub(s)) and "王芳" in owner_ai.scrub(s)
    assert owner_ai.scrub({"a": ["x شحال"], "n": 3}) == {"a": ["x "], "n": 3}


def test_owner_ai_replies_and_errors(client):
    login(client, "owner-pass")
    fileapp.store.add(Order(customer_name="كريم Karim", lat=30.25, lng=119.72, phone="13700001111"))
    uid = driver("Ahmed")
    at(uid, *BASE, time.time() - 20)
    for q in DARIJA:
        r = client.post("/api/agent", json={"text": q})
        assert not ARABIC.search(r.get_data(as_text=True)), q
        assert not ARABIC.search(dump(r.get_json())), q
        token = r.get_json().get("token")
        if token:
            done = client.post("/api/agent/confirm", json={"token": token})
            assert not ARABIC.search(dump(done.get_json())), q
    assert client.post("/api/agent", json={"text": "شحال دخلنا اليوم؟"}).get_json()["topic"] == "revenue_today"
    bad = client.post("/api/products", json={"name": "سلعة", "price": "x"})        # an error that echoes input
    assert not ARABIC.search(dump(bad.get_json()))
    for page in ("/", "/orders", "/stats", "/products"):
        assert not ARABIC.search(client.get(page).get_data(as_text=True)), page
    assert not ARABIC.search(dump(client.get("/api/route").get_json()))      # the order name, shown on the map


def test_customer_ai_replies(client):
    owner_adds_products(client)
    as_customer(client)
    for text in ("جوج د الما", "bghit 2 l7lib ف 5号楼302", "زيد 桶装水"):
        d = client.post("/api/me/ai-order", json={"text": text}).get_json()
        assert not ARABIC.search(dump(d)), (text, d)                         # unmatched / address included
        assert "" not in d["unmatched"]
    assert not ARABIC.search(client.get("/me").get_data(as_text=True))


def test_gps_agent_replies_and_telegram(client, monkeypatch):
    sent = []

    class Reply:
        def __init__(self, payload):
            sent.append(payload)

        def json(self):
            return {"ok": True, "result": {"message_id": 1}}
    import requests
    monkeypatch.setattr(requests, "post", lambda url, json=None, timeout=None: Reply(json))
    monkeypatch.setenv("TELEGRAM_TOKEN", "t")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "4242")
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "s")
    uid = driver("Ahmed")
    con = db.connect(fileapp.users.path)                                    # a name saved before input checks
    con.execute("UPDATE users SET name = ? WHERE id = ?", ("أحمد Ahmed", uid))
    con.commit()
    con.close()
    at(uid, *BASE, time.time() - 20)
    for q in ("فين أحمد Ahmed؟", "where is Ahmed?", "شكون سايق بزاف اليوم؟"):
        reply = gps_agent.answer(q)
        if reply:
            client.post("/api/telegram/webhook", json={"message": {"chat": {"id": 4242}, "text": q}},
                        headers={"X-Telegram-Bot-Api-Secret-Token": "s"})
    gps_agent.event_store().add(gps_agent.core.Event(uid, "gps_lost", "alert", "GPS lost: أحمد Ahmed",
                                                     "GPS 信号丢失：أحمد Ahmed"))
    alerts._telegram("📍 GPS agent: أحمد Ahmed stopped")
    login(client, "owner-pass")
    events = client.get("/api/gps-agent/events").get_json()
    assert "Ahmed" in dump(events) and not ARABIC.search(dump(events))
    assert sent and "Ahmed" in dump(sent) and not ARABIC.search(dump(sent))
