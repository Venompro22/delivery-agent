"""📍 GPS agent, phase 2: off_route, late_predictor, reroute, reassign, daily_report and the
HTML map link. Synthetic point streams, ticks run by hand with an explicit `now`."""
import math
import random
import time

import db
import fileapp
import gps_agent
import pytest
from conftest import best_of, login, perf_budget_s, login_driver
from gps_agent import core
from models import OrderStatus
from test_gps_agent import BASE, M_LAT, at, drive, driver, fresh_agent, kinds, order  # noqa: F401
from test_telegram_webhook import CHAT, SECRET, press, say

pytestmark = pytest.mark.usefixtures("midday")   # 12:00: "today" never crosses midnight, no 22:00 report


@pytest.fixture
def tg(client, monkeypatch):
    """Telegram calls captured (same set-up as test_telegram_webhook)."""
    import alerts
    monkeypatch.setenv("TELEGRAM_CHAT_ID", CHAT)
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", SECRET)
    calls = []
    monkeypatch.setattr(alerts, "telegram_api", lambda method, payload: calls.append((method, payload)) or True)
    return calls


def drive_south(uid, end, minutes=3.5, kmh=30, every_s=5, seed=3):
    """A real-looking drive SOUTH from BASE (wobble, changing accuracy), ending at `end`."""
    rnd = random.Random(seed)
    n = int(minutes * 60 / every_s)
    for i in range(n + 1):
        south = i * kmh / 3.6 * every_s
        east = 15 * math.sin(i / 7) + rnd.uniform(-2, 2)
        at(uid, BASE[0] - south * M_LAT, BASE[1] + east * M_LAT / math.cos(math.radians(BASE[0])),
           end - (n - i) * every_s, acc=rnd.choice([4, 5, 7, 9]))


def promise(o, minutes_from_now, now):
    o.promised_by = now + minutes_from_now * 60
    fileapp.store.save()
    return o


def stops_of(client):
    return [s["id"] for s in client.get("/api/route").get_json()["stops"]]


# ---------- off_route ----------

def test_off_route_when_driving_away_from_the_next_stop(client):
    uid = driver()
    T = time.time()
    order(uid, north_m=2000)
    drive_south(uid, T)                                           # 1.75 km the wrong way in 3.5 min
    events = gps_agent.tick(T)
    assert "off_route" in kinds(events)
    e = next(e for e in events if e.kind == "off_route")
    assert "off route" in e.message_en and "走错路" in e.message_zh
    assert gps_agent.tick(T + 60) == []                           # no duplicate within 10 min


def test_no_off_route_on_a_normal_drive_towards_the_stop(client):
    uid = driver()
    T = time.time()
    promise(order(uid, north_m=9000), 120, T)                     # on time, far ahead
    drive(uid, T)
    assert gps_agent.tick(T) == []


def test_no_off_route_without_a_next_stop_or_at_a_stop(client):
    uid = driver()
    T = time.time()
    drive_south(uid, T)
    assert gps_agent.tick(T) == []                                # no open order: nothing to be off from
    # A confirmed stop order: next stop 2 km north, but right now the driver is at another stop
    # (where the drive ends), handing that one over. Without the at-stop rule this would alert.
    nxt, here = order(uid, north_m=2000), order(uid, north_m=-1750)
    nxt.route_rank, here.route_rank = 1, 2
    fileapp.store.save()
    assert "off_route" not in kinds(gps_agent.tick(T + 1))
    here.status = OrderStatus.CANCELLED                           # not a stop any more: now it is off route
    fileapp.store.save()
    assert "off_route" in kinds(gps_agent.tick(T + 2))


# ---------- late_predictor ----------

def test_late_predicted_from_the_real_speed_once_per_order(client):
    uid = driver()
    T = time.time()
    o = promise(order(uid, north_m=12000), 2, T)                  # ~3 km left at 30 km/h: not in 2 min
    drive(uid, T)
    events = [e for e in gps_agent.tick(T) if e.kind == "late_predicted"]
    assert len(events) == 1 and o.id in events[0].message_en and "about" in events[0].message_en
    assert "大约会晚" in events[0].message_zh
    drive(uid, T + 700, seed=2)                                   # still late 11+ min later
    assert "late_predicted" not in kinds(gps_agent.tick(T + 700))  # once per order, ever


def test_already_late_orders_are_left_to_the_minute_watch(client):
    uid = driver()
    T = time.time()
    promise(order(uid, north_m=12000), -5, T)                     # promise already passed
    drive(uid, T)
    assert "late_predicted" not in kinds(gps_agent.tick(T))


# ---------- reroute ----------

def reroute_setup(T):
    """Three near stops first (today's order), two far promised ones then miss their promise;
    the far ones first would put both on time."""
    uid = driver()
    fileapp.users.set_location(uid, *BASE, T)
    near = [order(uid, north_m=-1000 * k, name=f"D{k}", phone="") for k in (1, 1.5, 2)]
    far = [promise(order(uid, north_m=9000, name="B", phone=""), 61, T),
           promise(order(uid, north_m=9300, name="C", phone=""), 62, T)]
    return uid, near, far


def test_reroute_suggestion_confirm_applies_the_new_order(client):
    T = time.time()
    uid, near, far = reroute_setup(T)
    events = [e for e in gps_agent.tick(T) if e.kind == "reroute"]
    assert len(events) == 1 and events[0].token
    e = events[0]
    assert e.data["more_on_time"] == 2 and sorted(e.data["sequence"]) == sorted(o.id for o in near + far)
    seq = e.data["sequence"]
    assert seq.index(far[0].id) < seq.index(near[2].id)           # a far promised stop moved forward
    assert all(o.route_rank is None for o in fileapp.store.all())  # nothing changed yet
    assert core.buttons(e)[0]["callback_data"] == f"ok:{e.token}"

    login(client, "owner-pass")
    r = client.post("/api/agent/confirm", json={"token": e.token})
    assert r.status_code == 200 and r.get_json()["ok"]
    assert [fileapp.store.get(i).route_rank for i in e.data["sequence"]] == [1, 2, 3, 4, 5]
    client.post("/logout")
    login_driver(client, "13900139001")
    assert stops_of(client) == e.data["sequence"]                  # the driver's screen follows it
    assert "reroute" not in kinds(gps_agent.tick(T + 30))          # applied: nothing left to suggest


def test_reroute_cancel_changes_nothing(client, tg):
    T = time.time()
    reroute_setup(T)
    e = next(e for e in gps_agent.tick(T) if e.kind == "reroute")
    press(client, f"no:{e.token}")
    assert all(o.route_rank is None for o in fileapp.store.all())
    press(client, f"ok:{e.token}")                                 # the token is gone after Cancel
    assert all(o.route_rank is None for o in fileapp.store.all())


def test_reroute_confirm_by_telegram_and_never_by_a_non_owner(client, tg):
    T = time.time()
    reroute_setup(T)
    e = next(e for e in gps_agent.tick(T) if e.kind == "reroute")
    login_driver(client, "13900139001")                            # the driver themselves
    assert client.post("/api/agent/confirm", json={"token": e.token}).status_code == 403
    press(client, f"ok:{e.token}", chat="999")                     # someone else's Telegram chat
    assert all(o.route_rank is None for o in fileapp.store.all())
    press(client, f"ok:{e.token}")                                 # the owner's chat
    assert sorted(o.route_rank for o in fileapp.store.all()) == [1, 2, 3, 4, 5]


def test_reroute_refused_when_the_orders_changed(client):
    T = time.time()
    uid, near, far = reroute_setup(T)
    e = next(e for e in gps_agent.tick(T) if e.kind == "reroute")
    fileapp._mark_delivered(fileapp.store.get(near[0].id))
    fileapp.store.save()
    ok, msg = core_confirm(e.token)
    assert not ok and "changed" in msg
    assert all(o.route_rank is None for o in fileapp.store.all())


def core_confirm(token):
    return fileapp.confirm_owner_action(token, "test")


# ---------- reassign ----------

def reassign_setup(T, a_at=BASE):
    a = driver("Ahmed")
    b = driver("Karim", "13900139002")
    late = order(a, north_m=5000, name="Li", phone="")
    promise(late, -1, T)                                           # already late, 5 km away from Ahmed
    order(a, north_m=300, name="Wang", phone="")
    fileapp.users.set_location(a, *a_at, T)
    fileapp.users.set_location(b, BASE[0] + 4700 * M_LAT, BASE[1], T - 10)   # 300 m from it, no orders
    return a, b, late


def test_reassign_suggests_the_closer_driver_and_confirm_moves_it(client):
    T = time.time()
    a, b, late = reassign_setup(T)
    events = [e for e in gps_agent.tick(T) if e.kind == "reassign"]
    assert len(events) == 1 and "Karim" in events[0].message_en and events[0].data["to_driver"] == b
    assert fileapp.store.get(late.id).driver_id == a               # nothing moved yet
    ok, _ = core_confirm(events[0].token)
    assert ok and fileapp.store.get(late.id).driver_id == b
    login_driver(client, "13900139002")
    assert late.id in stops_of(client)                             # Karim's screen has it
    client.post("/logout")
    login_driver(client, "13900139001")
    assert late.id not in stops_of(client)                         # Ahmed's does not
    assert [e for e in gps_agent.tick(T + 30) if e.kind == "reassign"] == []


def test_reassign_never_touches_a_delivered_order(client):
    T = time.time()
    a, b, late = reassign_setup(T)
    e = next(e for e in gps_agent.tick(T) if e.kind == "reassign")
    fileapp._mark_delivered(fileapp.store.get(late.id))            # delivered before the Confirm
    fileapp.store.save()
    ok, msg = core_confirm(e.token)
    assert not ok and "not open" in msg
    o = fileapp.store.get(late.id)
    assert o.driver_id == a and o.status == OrderStatus.DELIVERED


def test_reassign_never_moves_an_order_in_hand(client):
    T = time.time()
    a, b, late = reassign_setup(T, a_at=(BASE[0] + 4950 * M_LAT, BASE[1]))   # Ahmed is at its door
    assert "reassign" not in kinds(gps_agent.tick(T))


def test_reassign_cancel_and_non_owner(client, tg):
    T = time.time()
    a, b, late = reassign_setup(T)
    e = next(e for e in gps_agent.tick(T) if e.kind == "reassign")
    login_driver(client, "13900139002")                            # Karim cannot grab it himself
    assert client.post("/api/agent/confirm", json={"token": e.token}).status_code == 403
    press(client, f"no:{e.token}")
    assert fileapp.store.get(late.id).driver_id == a


# ---------- daily_report ----------

def at_local(hour, minute=0):
    return time.mktime(time.localtime()[:3] + (hour, minute, 0, 0, 0, -1))


def report_day():
    uid = driver("Ahmed")
    t0 = at_local(20)
    fileapp.point_store().add_many([(uid, BASE[0] + k * 100 * M_LAT, BASE[1], 5, t0 + k * 30)
                                    for k in range(51)])                         # 5 km north
    fileapp.point_store().add_many([(uid, BASE[0] - 2000 * M_LAT, BASE[1], 5, t0 + 3000),     # 10 min still
                                    (uid, BASE[0] - 2000 * M_LAT + 1e-5, BASE[1], 5, t0 + 3600)])
    ok = order(uid, north_m=5000, name="A", phone="")
    late = order(uid, north_m=4000, name="B", phone="")
    for o, done_at, promised in ((ok, t0 + 1500, t0 + 3600), (late, t0 + 1200, t0 + 600)):
        o.created_at, o.promised_by = t0, promised
        fileapp._mark_delivered(o)
        o.delivered_at = done_at
    fileapp.store.save()
    gps_agent.event_store().add(core.Event(uid, "off_route", "alert", "x", "x", at=t0 + 900))
    return uid, late


def report_ticks(answers):
    """run_tick with a fake Telegram that answers ok / not ok from `answers` (default ok)."""
    sent = []

    def send(text, buttons=None):
        sent.append(text)
        return answers.pop(0) if answers else True
    return sent, lambda h, m: gps_agent.core.run_tick(send, at_local(h, m))


def test_daily_report_sent_once_at_22_even_after_a_restart(client, monkeypatch):
    uid, late = report_day()
    assert gps_agent.tick(at_local(21, 59)) == []                  # not before 22:00
    events = [e for e in gps_agent.tick(at_local(22, 5)) if e.kind == "daily_report"]
    assert len(events) == 1
    en, zh = events[0].message_en, events[0].message_zh
    assert "Ahmed: 12.0 km" in en                                  # 5 km north, then 7 km to the long stop
    assert "2 deliveries" in en and "on time 50%" in en
    assert "stopped 10 min away from stops" in en
    assert f"late: order {late.id} (off route)" in en and "偏离路线" in zh and "日报" in zh
    events[0].on_sent(True)                                        # Telegram said ok
    assert gps_agent.tick(at_local(22, 15)) == []
    monkeypatch.setattr(core, "REGISTRY", [type(s)() for s in core.REGISTRY])   # a restart
    monkeypatch.setattr(core, "_events", None)
    assert gps_agent.tick(at_local(22, 20)) == []


def test_daily_report_retries_every_10_min_until_telegram_says_ok(client):
    report_day()
    sent, run = report_ticks([False, False])                       # Telegram fails twice
    run(22, 5)
    assert len(sent) == 1                                          # failed: not marked sent
    run(22, 10)
    assert len(sent) == 1                                          # waits 10 min
    run(22, 15)
    assert len(sent) == 2                                          # second try, fails too
    run(22, 25)
    assert len(sent) == 3 and "Daily report" in sent[-1]           # third try, ok
    for h, m in ((22, 35), (23, 0), (23, 59)):
        run(h, m)
    assert len(sent) == 3                                          # never again that day


def test_daily_report_lease_lets_only_one_worker_send(client, monkeypatch):
    report_day()
    sent, run = report_ticks([False])
    run(22, 5)                                                     # worker A: fails
    monkeypatch.setattr(core, "REGISTRY", [type(s)() for s in core.REGISTRY])   # worker B, fresh memory
    run(22, 6)
    assert len(sent) == 1                                          # A still holds the 10 min lease
    run(22, 16)
    assert len(sent) == 2                                          # lease over: B (10 min after its look) sends, ok
    monkeypatch.setattr(core, "REGISTRY", [type(s)() for s in core.REGISTRY])   # worker A again
    run(22, 30)
    assert len(sent) == 2


def test_daily_report_claim_is_atomic(client):
    from gps_agent.skills import daily_report
    t = at_local(22, 5)
    assert daily_report.claim("2026-01-01", t) is True
    assert daily_report.claim("2026-01-01", t) is False            # the same moment, a second worker


def test_telegram_ok_false_is_a_failed_send(monkeypatch):
    import alerts
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "1")
    monkeypatch.setattr(alerts, "telegram_call", lambda m, p, timeout=5: {"ok": False, "error_code": 429})
    assert alerts._telegram("x") is False
    monkeypatch.setattr(alerts, "telegram_call", lambda m, p, timeout=5: None)       # unreachable
    assert alerts._telegram("x") is False
    monkeypatch.setattr(alerts, "telegram_call", lambda m, p, timeout=5: {"ok": True, "result": {}})
    assert alerts._telegram("x") is True
    monkeypatch.delenv("TELEGRAM_CHAT_ID")
    assert alerts._telegram("x") is False


def test_daily_report_skips_a_day_without_activity(client):
    driver("Ahmed")
    sent = []
    assert gps_agent.tick(at_local(22, 5)) == []
    gps_agent.core.run_tick(sent.append)
    assert sent == []


# ---------- where: HTML link ----------

def test_where_html_link_escapes_every_name(client, tg):
    uid = driver('<b>Al & "Co"</b>')
    at(uid, *BASE, time.time() - 20)
    order(uid, north_m=800, name="<i>Li</i>", phone="")
    say(client, 'where is <b>Al & "Co"</b>?')
    payload = next(p for m, p in tg if m == "sendMessage")
    assert payload["parse_mode"] == "HTML"
    text = payload["text"]
    assert "&lt;b&gt;Al &amp; &quot;Co&quot;&lt;/b&gt;" in text and "&lt;i&gt;Li&lt;/i&gt;" in text
    assert "<b>" not in text and "<i>" not in text
    assert '<a href="https://uri.amap.com/marker?position=' in text and ">📍 Open in map</a>" in text


def test_dashboard_shows_the_map_link_with_noopener(client):
    login(client, "owner-pass")
    page = client.get("/").get_data(as_text=True)
    assert 'rel="noopener"' in page and "r.map_url" in page


# ---------- across skills ----------

def test_demo_never_alerts_even_off_route(client):
    uid = driver()
    T = time.time()
    order(uid, north_m=2000, note=fileapp.DEMO_TAG + "demo")
    drive_south(uid, T)
    assert gps_agent.tick(T) == [] and gps_agent.event_store().recent() == []


def test_suggestion_texts_never_have_phone_or_address(client):
    T = time.time()
    a, b, late = reassign_setup(T)
    late.phone, late.note = "13812345678", "阳光小区 3单元502室"
    fileapp.store.save()
    text = "\n".join(core.telegram_text(e) for e in gps_agent.tick(T))
    assert text and "13812345678" not in text and "阳光小区" not in text


def test_tick_is_fast_with_promises_and_suggestions(client):
    T = time.time()
    for d in range(20):
        uid = driver(f"D{d}", f"139001390{d:02d}")
        for k in range(10):
            o = order(uid, north_m=800 + 600 * k, east_m=200 * d, name=f"C{d}-{k}", phone="")
            if k % 3 == 0:
                promise(o, 5 + k, T)                                # some will be predicted late
        drive(uid, T, minutes=15, every_s=5, seed=d)
    budget = perf_budget_s()

    def forget_everything():
        """Back to "nothing reported yet", so every timed tick is the burst (all alerts and suggestions new)."""
        gps_agent.event_store(), fileapp.pending_actions()      # both tables exist
        con = db.connect(fileapp.store.path)
        con.execute("DELETE FROM gps_events")
        con.execute("DELETE FROM ai_pending")
        con.commit()
        con.close()
        core._events = None                                     # reload its (now empty) de-dup memory
        core.REGISTRY[:] = [type(s)() for s in core.REGISTRY]   # fresh skill memory too
        gps_agent.event_store()                                 # start-up work, not a tick

    sizes = []                                                  # every timed run really is the burst
    burst = best_of(lambda: sizes.append(len(gps_agent.tick(T))), setup=forget_everything)
    assert len(sizes) == 6 and len(set(sizes)) == 1 and sizes[0] > 0, sizes
    assert burst < budget, f"best burst tick took {burst * 1000:.0f} ms (budget {budget * 1000:.0f} ms)"
    clock = iter(range(1, 100))
    best = best_of(lambda: gps_agent.tick(T + next(clock)))          # the usual tick: nothing new
    assert best < budget, f"best tick took {best * 1000:.0f} ms (budget {budget * 1000:.0f} ms)"


@pytest.fixture(autouse=True)
def _no_telegram_env(monkeypatch):
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
