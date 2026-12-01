"""📍 GPS agent, phase 1: every skill on synthetic point streams, de-duplication, demo silence,
tick speed and privacy. A tick is run by hand with an explicit `now`."""
import math
import random
import time

import fileapp
import gps_agent
import pytest
from conftest import login, login_driver
from gps_agent import core
from models import Order

pytestmark = pytest.mark.usefixtures("midday")   # 12:00: "today" never crosses midnight, no 22:00 report

BASE = (30.2500, 119.7200)
M_LAT = 1 / 111_000            # one metre north, in degrees


@pytest.fixture(autouse=True)
def fresh_agent(monkeypatch):
    monkeypatch.setattr(fileapp, "_TRAILS", {})
    monkeypatch.setattr(core, "_events", None)
    core.load_skills()
    monkeypatch.setattr(core, "REGISTRY", [type(s)() for s in core.REGISTRY])   # fresh skill memory
    core.ARRIVED.clear()
    core.LIVE_ETA.clear()
    yield
    core.ARRIVED.clear()
    core.LIVE_ETA.clear()


def driver(name="Ahmed", phone="13900139001"):
    u = fileapp.users.create(phone, name, "driver-pass-42")
    fileapp.users.set_status(u["id"], "approved")
    return u["id"]


def order(uid, north_m=3000, east_m=0, name="李明", phone="13912345678", note="阳光小区 3单元502室"):
    o = Order(customer_name=name, lat=BASE[0] + north_m * M_LAT,
              lng=BASE[1] + east_m * M_LAT / math.cos(math.radians(BASE[0])),
              phone=phone, note=note, driver_id=uid)
    fileapp.store.add(o)
    return o


def at(uid, lat, lng, t, acc=5):
    """One GPS fix: the driver's position and a trail point, like /api/driver/location."""
    fileapp.users.set_location(uid, lat, lng, t)
    fileapp._remember_trail(uid, lat, lng, t, acc)


def drive(uid, start, minutes=15, kmh=30, every_s=5, seed=1):
    """A normal city drive north: wobbly road, GPS noise, changing accuracy. Ends at `start`."""
    rnd = random.Random(seed)
    n = int(minutes * 60 / every_s)
    step = kmh / 3.6 * every_s
    t0 = start - n * every_s
    for i in range(n + 1):
        north = i * step
        east = 25 * math.sin(i / 9) + rnd.uniform(-2, 2)
        at(uid, BASE[0] + north * M_LAT, BASE[1] + east * M_LAT / math.cos(math.radians(BASE[0])),
           t0 + i * every_s, acc=rnd.choice([4, 5, 6, 8, 12]))


def kinds(events):
    return sorted(e.kind for e in events)


def test_normal_drive_raises_no_alarm_and_gives_a_live_eta(client):
    uid = driver()
    T = time.time()
    o = order(uid, north_m=9000)
    drive(uid, T)
    assert gps_agent.tick(T) == []
    assert gps_agent.event_store().recent() == []
    eta = gps_agent.live_eta(o.id, T)
    assert eta is not None
    # ~1.5 km left (straight line x road factor) at ~30 km/h, plus the 5 min hand-over: a few minutes
    assert T + 60 < eta < T + 20 * 60


def test_signal_lost(client):
    uid = driver()
    T = time.time()
    order(uid)
    at(uid, *BASE, T - 90)
    assert kinds(gps_agent.tick(T)) == ["gps_lost"]


def test_signal_weak_for_two_minutes(client):
    uid = driver()
    T = time.time()
    order(uid)
    for i in range(0, 135, 5):                                     # a real (wobbly) drive, bad accuracy
        at(uid, BASE[0] + i * 4 * M_LAT, BASE[1] + (i % 3) * 3 * M_LAT, T - 130 + i, acc=70 + i % 4 * 10)
    assert kinds(gps_agent.tick(T)) == ["gps_weak"]


def test_signal_frozen_same_exact_coordinates_for_5_min(client):
    uid = driver()
    T = time.time()
    order(uid)
    at(uid, *BASE, T)
    assert gps_agent.tick(T) == []
    fileapp.users.set_location(uid, *BASE, T + 200)                # still sending, never moving
    assert gps_agent.tick(T + 200) == []
    fileapp.users.set_location(uid, *BASE, T + 305)
    assert gps_agent.tick(T + 305) == []                            # dashboard only, not Telegram
    assert [e["kind"] for e in core.event_store().recent()] == ["gps_frozen"]


def test_fake_gps_jump(client):
    uid = driver()
    T = time.time()
    order(uid)
    at(uid, *BASE, T - 20)
    at(uid, BASE[0] + 2000 * M_LAT, BASE[1], T - 10)               # 2 km in 10 s = 720 km/h
    assert kinds(gps_agent.tick(T)) == ["fake_jump"]


def test_fake_gps_perfect_line_with_constant_accuracy(client):
    uid = driver()
    T = time.time()
    order(uid, north_m=5000)
    for i in range(25):                                            # 20 m every 5 s = 14 km/h, ruler-straight
        at(uid, BASE[0] + i * 20 * M_LAT, BASE[1] + i * 10 * M_LAT, T - 120 + i * 5, acc=5)
    assert kinds(gps_agent.tick(T)) == ["fake_line"]


def test_stopped_for_10_min_away_from_every_stop(client):
    uid = driver()
    T = time.time()
    order(uid, north_m=1000)
    at(uid, *BASE, T - 700)
    fileapp.users.set_location(uid, BASE[0] + 3 * M_LAT, BASE[1], T - 5)   # a few metres of drift
    assert kinds(gps_agent.tick(T)) == ["stopped"]


def test_no_stop_alarm_at_a_customer_door(client):
    uid = driver()
    T = time.time()
    order(uid, north_m=100)                                        # waiting 100 m from a stop: handing over
    at(uid, *BASE, T - 700)
    fileapp.users.set_location(uid, *BASE, T - 5)
    assert gps_agent.tick(T) == []


def test_arrival_after_30_s_at_the_next_stop_and_cleared_when_leaving(client):
    uid = driver()
    T = time.time()
    o = order(uid, north_m=20)
    at(uid, *BASE, T)
    assert gps_agent.tick(T) == [] and not gps_agent.is_arrived(o.id)
    fileapp.users.set_location(uid, *BASE, T + 31)
    gps_agent.tick(T + 31)
    assert gps_agent.is_arrived(o.id)
    assert [e["kind"] for e in gps_agent.event_store().recent()] == ["arrived"]   # stored, not sent (info)
    # the customer's tracking page says so
    r = client.get(f"/api/track/{o.id}?k={fileapp.track_key(o.id)}").get_json()
    assert r["arrived"] is True
    fileapp.users.set_location(uid, BASE[0] - 500 * M_LAT, BASE[1], T + 40)
    gps_agent.tick(T + 40)
    assert not gps_agent.is_arrived(o.id)


def test_dedup_same_driver_and_kind_once_per_10_min_even_after_restart(client, monkeypatch):
    uid = driver()
    T = time.time()
    order(uid)
    at(uid, *BASE, T - 90)
    assert len(gps_agent.tick(T)) == 1
    assert gps_agent.tick(T + 60) == []
    monkeypatch.setattr(core, "_events", None)                     # a new app start: dedup comes from the table
    assert gps_agent.tick(T + 300) == []
    assert len(gps_agent.tick(T + 601)) == 1
    assert len(gps_agent.event_store().recent()) == 2


def test_demo_drivers_and_orders_never_alert(client):
    uid = driver()
    T = time.time()
    order(uid, note=fileapp.DEMO_TAG + "demo")
    at(uid, *BASE, T - 90)                                         # would be "lost"
    assert gps_agent.tick(T) == [] and gps_agent.event_store().recent() == []
    login(client, "owner-pass")
    client.post("/api/demo")                                       # demo orders for the shop's demo driver
    sent = []
    core.run_tick(sent.append)
    assert sent == [] and gps_agent.event_store().recent() == []


def test_tick_is_fast_for_20_drivers_and_200_orders(client):
    T = time.time()
    for d in range(20):
        uid = driver(f"D{d}", f"139001390{d:02d}")
        for k in range(10):
            order(uid, north_m=500 + 300 * k, east_m=200 * d, name=f"C{d}-{k}", phone=f"1381234{d:02d}{k:02d}")
        drive(uid, T, minutes=15, every_s=5, seed=d)
    gps_agent.tick(T)                                              # warm up (imports, tables)
    best = min(_timed(lambda: gps_agent.tick(T + 1)) for _ in range(3))
    assert best < 0.05, f"tick took {best * 1000:.0f} ms"


def _timed(fn):
    t = time.perf_counter()
    fn()
    return time.perf_counter() - t


def test_alert_text_never_has_phone_or_address(client):
    uid = driver(name="Ahmed 13900139001")                         # even a phone typed into a name
    T = time.time()
    o = order(uid, north_m=1000)
    at(uid, *BASE, T - 700)
    fileapp.users.set_location(uid, *BASE, T - 5)
    sent = []
    events = gps_agent.tick(T)
    assert kinds(events) == ["stopped"]
    for e in events:
        sent.append(core.telegram_text(e))
    text = "\n".join(sent)
    assert o.phone not in text and "13900139001" not in text and o.note not in text and "阳光小区" not in text
    assert "Ahmed" in text and "停留" in text                         # English + Chinese
    assert not any("؀" <= c <= "ۿ" for c in text)          # never Arabic


def test_questions_where_closest_and_most_km(client):
    login(client, "owner-pass")
    a, b = driver("Ahmed"), driver("Karim", "13900139002")
    T = time.time()
    order(a, north_m=2000, name="王芳")
    at(a, *BASE, T - 30)
    at(b, BASE[0] + 1900 * M_LAT, BASE[1], T - 30)
    fileapp.point_store().add_many([(b, BASE[0], BASE[1], 5, T - 600), (b, BASE[0] + 9000 * M_LAT, BASE[1], 5, T - 60),
                                    (a, BASE[0], BASE[1], 5, T - 600), (a, BASE[0] + 1000 * M_LAT, BASE[1], 5, T - 60)])

    r = client.post("/api/agent", json={"text": "where is Ahmed?"}).get_json()
    assert r["topic"] == "gps_where" and r["lang"] == "en" and "Ahmed" in r["reply"] and "王芳" in r["reply"]
    r = client.post("/api/agent", json={"text": "Karim在哪里？"}).get_json()
    assert r["topic"] == "gps_where" and r["lang"] == "zh" and "未送订单" in r["reply"]

    r = client.post("/api/agent", json={"text": "who is closest to 王芳?"}).get_json()
    assert r["topic"] == "gps_closest" and r["reply"].index("Karim") < r["reply"].index("Ahmed")
    r = client.post("/api/agent", json={"text": "谁离王芳最近？"}).get_json()
    assert r["lang"] == "zh" and r["reply"].splitlines()[1].startswith("• Karim")

    r = client.post("/api/agent", json={"text": "who drove the most today?"}).get_json()
    assert r["topic"] == "gps_most" and r["reply"].splitlines()[1].startswith("• Karim: 9.0 km")
    r = client.post("/api/agent", json={"text": "今天谁跑得最多？"}).get_json()
    assert r["lang"] == "zh" and "公里" in r["reply"]
    for reply in (r["reply"],):
        assert not any("؀" <= c <= "ۿ" for c in reply)


def test_unknown_name_falls_through_to_the_normal_owner_ai(client):
    login(client, "owner-pass")
    driver("Ahmed")
    r = client.post("/api/agent", json={"text": "今天收入多少？"}).get_json()
    assert r["topic"] == "revenue_today"
    assert gps_agent.answer("where is the shop?") is None          # not a driver: not a GPS question


def test_demo_visitor_never_gets_gps_answers_or_events(client):
    driver("Ahmed")
    client.get(f"/demo?k={fileapp.demo_key()}")
    r = client.post("/api/agent", json={"text": "where is Ahmed?"}).get_json()
    assert r.get("topic") != "gps_where"
    assert client.get("/api/gps-agent/events").status_code == 403


def test_events_card_api_is_owner_only(client):
    uid = driver()
    T = time.time()
    order(uid)
    at(uid, *BASE, T - 90)
    gps_agent.tick(T)
    login_driver(client, "13900139001")
    assert client.get("/api/gps-agent/events").status_code == 403
    client.post("/logout")
    login(client, "owner-pass")
    r = client.get("/api/gps-agent/events").get_json()
    assert [e["kind"] for e in r["events"]] == ["gps_lost"]
    assert {"message_en", "message_zh", "severity", "at"} <= set(r["events"][0])
    assert "GPS agent" in client.get("/").get_data(as_text=True)


def test_adding_a_skill_is_one_file():
    names = [s.name for s in gps_agent.load_skills()]
    # live_eta first (others read its ETAs), then the suggestion skills, the rest by name, the report last
    assert names == ["live_eta", "late_predictor", "reroute", "reassign", "arrival", "fake_gps", "off_route",
                     "questions", "signal_guard", "stop_detector", "daily_report"]


def test_one_lost_gps_situation_sends_exactly_one_telegram_message(client, monkeypatch):
    """The real background loop for ~10 minutes: agent every 10 s, old minute watch every 6th tick."""
    import alerts
    import routes.driver
    uid = driver()
    order(uid)                                                     # no promise: no late alert either
    clock = [time.time()]
    at(uid, *BASE, clock[0] - 90)                                  # lost, and stays lost
    sent, ticks = [], [0]

    def sleep(s):
        ticks[0] += 1
        if ticks[0] > 59:                                          # 59 ticks: just under the 10 min dedup
            raise SystemExit
        clock[0] += s

    monkeypatch.setattr(routes.driver.time, "sleep", sleep)
    monkeypatch.setattr(core.time, "time", lambda: clock[0])       # same module object: one fake clock
    monkeypatch.setattr(alerts, "_telegram", sent.append)
    monkeypatch.setattr(routes.driver, "cleanup_points", lambda now=None: 0)
    with pytest.raises(SystemExit):
        routes.driver._gps_watch_loop()
    assert len(sent) == 1 and "no GPS" in sent[0] and "没有 GPS" in sent[0]


def test_owner_driving_themselves_counts_in_most_km(client):
    """The owner's own GPS (stored as the shop's 'default' driver) is counted too."""
    login(client, "owner-pass")
    T = time.time()
    start = T - 120
    fileapp.point_store().add_many([("default", BASE[0], BASE[1], 5, start),
                                    ("default", BASE[0] + 2000 * M_LAT, BASE[1], 5, T - 30)])
    r = client.post("/api/agent", json={"text": "who drove the most today?"}).get_json()
    assert r["topic"] == "gps_most" and "You (owner): 2.0 km" in r["reply"]
    r = client.post("/api/agent", json={"text": "今天谁跑得最多？"}).get_json()
    assert "你（店主）" in r["reply"]


def test_driver_standing_still_shows_zero_km_not_no_gps(client):
    """A parked phone stores a single point: the driver is listed with 0.0 km."""
    login(client, "owner-pass")
    a = driver("Ahmed")
    fileapp.point_store().add_many([(a, BASE[0], BASE[1], 5, time.time() - 30)])
    r = client.post("/api/agent", json={"text": "who drove the most today?"}).get_json()
    assert r["topic"] == "gps_most" and "Ahmed: 0.0 km" in r["reply"]


def test_english_question_with_chinese_name_gets_english_reply(client):
    login(client, "owner-pass")
    a = driver("Ahmed")
    order(a, north_m=1500, name="李娜")
    at(a, *BASE, time.time() - 20)
    r = client.post("/api/agent", json={"text": "who is closest to 李娜?"}).get_json()
    assert r["topic"] == "gps_closest" and r["lang"] == "en" and r["reply"].startswith("Closest to 李娜")
    r = client.post("/api/agent", json={"text": "谁离李娜最近？"}).get_json()
    assert r["lang"] == "zh"


def test_name_stops_at_the_question_mark(client):
    login(client, "owner-pass")
    a = driver("Ahmed")
    order(a, north_m=1500, name="李娜")
    at(a, *BASE, time.time() - 20)
    r = client.post("/api/agent", json={"text": "who is closest to 李娜? and who drove the most today?"}).get_json()
    assert r["topic"] in ("gps_closest", "gps_most")
    assert "找不到" not in r["reply"] and "can't find" not in r["reply"]


def test_where_gives_a_map_link_not_raw_coordinates(client):
    login(client, "owner-pass")
    a = driver("Ahmed")
    at(a, *BASE, time.time() - 20)
    r = client.post("/api/agent", json={"text": "where is Ahmed?"}).get_json()
    # the long Gaode URL is not in the text any more: a link (dashboard) / an HTML <a> (Telegram)
    assert "https://" not in r["reply"]
    assert r["map_url"].startswith("https://uri.amap.com/marker?position=") and "coordinate=wgs84" in r["map_url"]
    assert r["map_label"] == "📍 Open in map" and ">📍 Open in map</a>" in r["reply_html"]


def test_help_lists_gps_questions():
    import owner_ai
    assert "where is" in owner_ai.HELP["en"] and "在哪里" in owner_ai.HELP["zh"]


def test_frozen_is_dashboard_only_and_once_per_still_period(client):
    """A phone standing still repeats its position: no Telegram, and no repeat every 10 min."""
    a = driver()
    order(a)
    T = time.time()
    at(a, *BASE, T)
    gps_agent.tick(T + 10)
    fileapp.users.set_location(a, *BASE, T + 320)
    assert [e for e in gps_agent.tick(T + 325) if e.kind == "gps_frozen"] == []     # not sent to Telegram
    frozen = [e for e in core.event_store().recent() if e["kind"] == "gps_frozen"]
    assert len(frozen) == 1 and frozen[0]["severity"] == "info"
    fileapp.users.set_location(a, *BASE, T + 900)                                   # same spot, fresh fix
    gps_agent.tick(T + 905)
    assert len([e for e in core.event_store().recent() if e["kind"] == "gps_frozen"]) == 1
