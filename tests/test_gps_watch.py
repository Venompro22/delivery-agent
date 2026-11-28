"""GPS watch (minute loop): late-order alerts, once each. GPS lost / driver stopped are the GPS
agent's job now (signal_guard, stop_detector), so the old watch must stay quiet about them."""
import time

import db
import fileapp
from models import Order


def fresh_watch(monkeypatch):
    monkeypatch.setattr(fileapp, "_watch", {"still": {}, "sent": set()})


def driver_at(lat, lng, at):
    u = fileapp.users.by_phone("13900139022") or fileapp.users.create("13900139022", "Ali", "Str0ng!Pass2026")
    fileapp.users.set_status(u["id"], "approved")
    fileapp.users.set_location(u["id"], lat, lng)
    con = db.connect(fileapp.users.path)
    con.execute("UPDATE users SET located_at = ? WHERE id = ?", (at, u["id"]))
    con.commit()
    con.close()
    return u["id"]


def give_order(uid, lat=30.30, lng=119.80, **kw):
    return fileapp.store.add(Order(customer_name="Li", lat=lat, lng=lng, driver_id=uid, **kw))


def test_old_watch_no_longer_alerts_gps_lost_or_stopped(client, monkeypatch):
    fresh_watch(monkeypatch)
    now = time.time()
    lost = driver_at(30.25, 119.72, now - 600)                                   # 10 min without GPS
    give_order(lost)
    assert fileapp.gps_watch(now) == []
    driver_at(30.25, 119.72, now)
    fileapp.gps_watch(now)
    driver_at(30.25, 119.72, now + 700)                                         # same spot, fresh GPS
    assert fileapp.gps_watch(now + 700) == []


def test_late_order_alerts_once(client, monkeypatch):
    fresh_watch(monkeypatch)
    now = time.time()
    uid = driver_at(30.25, 119.72, now)
    give_order(uid, promised_by=now - 60)
    assert any("Running late" in m for m in fileapp.gps_watch(now))
    assert not any("Running late" in m for m in fileapp.gps_watch(now + 60))
