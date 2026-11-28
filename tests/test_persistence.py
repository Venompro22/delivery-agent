"""Feedback and driver GPS points live in the database, so a deploy (new app start) keeps them.
A "new start" here = the in-memory store/cache is dropped and rebuilt from the same database."""
import json
import os
import time

import fileapp
import pytest
import routes.ai
import routes.driver
from conftest import login, login_driver


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(fileapp, "_feedback", None)
    monkeypatch.setattr(fileapp, "_points", None)
    monkeypatch.setattr(fileapp, "_TRAILS", {})


def new_start(monkeypatch):
    """What a deploy loses: every in-memory object. The database stays."""
    monkeypatch.setattr(fileapp, "_feedback", None)
    monkeypatch.setattr(fileapp, "_points", None)
    monkeypatch.setattr(fileapp, "_TRAILS", {})


def test_feedback_survives_a_new_start_and_retraining_uses_it(client, monkeypatch):
    login(client, "owner-pass")
    r = client.post("/api/feedback", json={"text": "把单子退了 13912345678 谢谢", "intent": "cancel"})
    assert r.get_json() == {"ok": True, "count": 1}
    new_start(monkeypatch)
    assert fileapp.feedback_store().all() == [{"text": "把单子退了  谢谢", "intent": "cancel"}]  # phone stripped

    seen = {}

    def train(examples, verbose=False):
        seen["ex"] = examples
        return 0, 0, 0
    monkeypatch.setattr(routes.ai, "train", train)
    monkeypatch.setattr(routes.ai.np, "savez", lambda *a, **k: None)     # never overwrite the real model
    total, real, _ = routes.ai.retrain_model()
    assert real == 1 and ("把单子退了  谢谢", 1) in seen["ex"]
    assert not os.path.exists(fileapp.FEEDBACK_PATH)                    # nothing written to a file


def test_old_jsonl_is_imported_once(client, monkeypatch):
    rows = [{"text": "订单作废吧", "intent": "cancel", "time": 1791362161.68},
            {"text": "订单作废吧", "intent": "cancel", "time": 1791362161.68},          # exact duplicate line
            {"text": "13800138000 晚点到", "intent": "delay", "time": 1791362300.0},
            "not json"]
    with open(fileapp.FEEDBACK_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(r if isinstance(r, str) else json.dumps(r, ensure_ascii=False) for r in rows))
    assert fileapp.feedback_store().all() == [{"text": "订单作废吧", "intent": "cancel"},
                                              {"text": "晚点到", "intent": "delay"}]
    new_start(monkeypatch)                        # second start: same file, nothing added
    assert len(fileapp.feedback_store().all()) == 2
    assert fileapp.feedback_store().import_jsonl(fileapp.FEEDBACK_PATH) == 0


def test_trail_survives_a_new_start(client, monkeypatch):
    login_driver(client)
    uid = fileapp.users.by_phone("13900139000")["id"]

    def ms(ago):
        return int((time.time() - ago) * 1000)
    client.post("/api/driver/location", json={"points": [
        {"lat": 30.2500, "lng": 119.72, "accuracy": 8, "ts": ms(120)},
        {"lat": 30.2500, "lng": 119.72, "accuracy": 8, "ts": ms(90)},       # same spot: not kept, not stored
        {"lat": 30.2530, "lng": 119.72, "accuracy": 6, "ts": ms(5)}]})
    before = list(fileapp._TRAILS[uid])
    assert len(before) == 2 and len(fileapp.point_store().since(0)) == 2

    new_start(monkeypatch)
    assert fileapp._TRAILS == {}
    assert fileapp.restore_trails() == 2
    assert list(fileapp._TRAILS[uid]) == before          # same cache, so same privacy filters


def test_restart_only_restores_the_last_24_hours(client):
    now = time.time()
    fileapp.point_store().add_many([("d1", 30.1, 119.1, 5, now - 25 * 3600),
                                    ("d1", 30.2, 119.2, 5, now - 3600)])
    assert fileapp.restore_trails(now) == 1
    assert [p[1] for p in fileapp._TRAILS["d1"]] == [30.2]


def test_points_older_than_7_days_are_cleaned(client):
    now = time.time()
    fileapp.point_store().add_many([("d1", 30.1, 119.1, None, now - 8 * 86400),
                                    ("d1", 30.2, 119.2, None, now - 6 * 86400)])
    assert fileapp.cleanup_points(now) == 1
    assert [r[2] for r in fileapp.point_store().since(0)] == [30.2]


def test_cleanup_runs_in_the_background_loop_not_per_request(client, monkeypatch):
    calls = []
    monkeypatch.setattr(routes.driver, "cleanup_points", lambda now=None: calls.append(1) or 0)
    login_driver(client)
    client.post("/api/driver/location", json={"lat": 30.25, "lng": 119.72})
    assert calls == []                            # a GPS request never cleans
    ticks = iter([None, None])

    def sleep(s):
        if next(ticks, "stop") == "stop":
            raise SystemExit
    monkeypatch.setattr(routes.driver.time, "sleep", sleep)
    monkeypatch.setattr(fileapp, "gps_watch", lambda: [])
    with pytest.raises(SystemExit):
        routes.driver._gps_watch_loop()
    assert calls == [1]                           # two minutes of the loop: cleaned once (hourly)

