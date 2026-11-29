"""GPS agent card: Confirm / Cancel for reroute and reassign suggestions, answered once from the
dashboard or Telegram (same server path), expiring after 15 min."""
import time

import db
import fileapp
import gps_agent
from conftest import login, login_driver
import test_gps_agent
import test_gps_agent_phase2 as phase2
from test_telegram_webhook import press, sent_texts

reassign_setup, reroute_setup = phase2.reassign_setup, phase2.reroute_setup
fresh_agent, _no_telegram_env, tg = test_gps_agent.fresh_agent, phase2._no_telegram_env, phase2.tg   # fixtures


def suggestion(kind):
    T = time.time()
    setup = reroute_setup(T) if kind == "reroute" else reassign_setup(T)
    e = next(e for e in gps_agent.tick(T) if e.kind == kind)
    return setup, e


def card(client, token):
    events = client.get("/api/gps-agent/events").get_json()["events"]
    return next(ev["suggestion"] for ev in events if (ev.get("suggestion") or {}).get("token") == token)


def answer(client, kind, token):
    return client.post(f"/api/agent/{kind}", json={"token": token})


def ranks():
    return sorted(o.route_rank or 0 for o in fileapp.store.all())


def test_card_shows_the_summary_and_confirm_applies_the_reroute(client):
    (uid, near, far), e = suggestion("reroute")
    login(client, "owner-pass")
    s = card(client, e.token)
    assert s["state"] == "pending" and "Ahmed: new stop order" in s["summary_en"] and "B" in s["summary_en"]
    assert "min saved" in s["summary_en"] and "节省" in s["summary_zh"]
    r = answer(client, "confirm", e.token)
    assert r.status_code == 200 and r.get_json()["ok"]
    assert [fileapp.store.get(i).route_rank for i in e.data["sequence"]] == [1, 2, 3, 4, 5]
    assert card(client, e.token)["state"] == "confirmed"


def test_cancel_from_the_dashboard_changes_nothing(client):
    (a, b, late), e = suggestion("reassign")
    login(client, "owner-pass")
    assert answer(client, "cancel", e.token).status_code == 200
    assert card(client, e.token)["state"] == "cancelled"
    r = answer(client, "confirm", e.token)
    assert r.status_code == 400 and "already handled" in r.get_json()["error"]
    assert fileapp.store.get(late.id).driver_id == a


def test_dashboard_then_telegram_changes_nothing_the_second_time(client, tg):
    (a, b, late), e = suggestion("reassign")
    login(client, "owner-pass")
    assert answer(client, "confirm", e.token).status_code == 200
    assert fileapp.store.get(late.id).driver_id == b
    press(client, f"no:{e.token}")                                 # Telegram Cancel after the dashboard Confirm
    press(client, f"ok:{e.token}")
    assert all("already handled" in t for t in sent_texts(tg))
    assert fileapp.store.get(late.id).driver_id == b
    assert card(client, e.token)["state"] == "confirmed"


def test_telegram_then_dashboard_changes_nothing_the_second_time(client, tg):
    _, e = suggestion("reroute")
    press(client, f"no:{e.token}")                                 # Telegram Cancel first
    assert "Cancelled" in sent_texts(tg)[-1]
    login(client, "owner-pass")
    r = answer(client, "confirm", e.token)
    assert r.status_code == 400 and "already handled: cancelled" in r.get_json()["error"]
    assert ranks() == [0] * 5
    assert card(client, e.token)["state"] == "cancelled"

    _, e2 = suggestion_again()
    press(client, f"ok:{e2.token}")                                # Telegram Confirm, then dashboard Cancel
    assert ranks() == [1, 2, 3, 4, 5]
    assert answer(client, "cancel", e2.token).status_code == 400
    assert ranks() == [1, 2, 3, 4, 5] and card(client, e2.token)["state"] == "confirmed"


def suggestion_again():
    """A new reroute suggestion for the same drivers (after the 10 min de-dup)."""
    T = time.time() + 700
    return None, next(e for e in gps_agent.tick(T) if e.kind == "reroute")


def test_an_answer_closes_the_telegram_buttons(client, tg):
    T = time.time()
    reroute_setup(T)
    gps_agent.core.run_tick(lambda text, buttons=None: {"message_id": 77}, T)
    token = _last_token()
    login(client, "owner-pass")
    assert answer(client, "confirm", token).status_code == 200
    edit = next(p for m, p in tg if m == "editMessageReplyMarkup")
    assert edit["message_id"] == 77 and "Confirmed by you" in edit["reply_markup"]["inline_keyboard"][0][0]["text"]


def _last_token():
    return next(ev["data"]["token"] for ev in gps_agent.event_store().recent() if ev["data"].get("token"))


def test_expired_suggestion_cannot_be_confirmed(client):
    _, e = suggestion("reroute")
    con = db.connect(fileapp.pending_actions().path)
    con.execute("UPDATE ai_pending SET created = created - 16 * 60 WHERE token = ?", (e.token,))
    con.commit()
    con.close()
    login(client, "owner-pass")
    assert card(client, e.token)["state"] == "expired"
    r = answer(client, "confirm", e.token)
    assert r.status_code == 400 and "expired" in r.get_json()["error"]
    assert ranks() == [0] * 5


def test_non_owner_gets_403_and_a_form_post_is_refused(client):
    _, e = suggestion("reroute")
    login_driver(client, "13900139001")
    assert answer(client, "confirm", e.token).status_code == 403
    assert answer(client, "cancel", e.token).status_code == 403
    client.post("/logout")
    login(client, "owner-pass")
    assert client.post("/api/agent/cancel", data={"token": e.token}).status_code == 400    # CSRF: JSON only
    assert card(client, e.token)["state"] == "pending" and ranks() == [0] * 5


def test_demo_sees_no_buttons(client):
    _, e = suggestion("reroute")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.get("/api/gps-agent/events").status_code == 403
    page = client.get("/").get_data(as_text=True)
    assert 'id="gps-events"' not in page and e.token not in page
    assert answer(client, "cancel", e.token).status_code == 403
    assert answer(client, "confirm", e.token).status_code == 403
    assert all(o.route_rank is None for o in fileapp.store.all())     # (the demo adds its own orders)


def test_reassigned_order_is_new_for_the_new_driver(client):
    (a, b, late), e = suggestion("reassign")
    login_driver(client, "13900139002")                            # Karim looked at his (empty) list
    client.post("/api/driver/mark-seen")
    assert client.get("/api/route").get_json()["summary"]["new_count"] == 0
    client.post("/logout")
    login(client, "owner-pass")
    assert answer(client, "confirm", e.token).status_code == 200
    client.post("/logout")
    login_driver(client, "13900139002")
    assert fileapp.store.get(late.id).assigned_at > fileapp.store.get(late.id).created_at
    assert client.get("/api/route").get_json()["summary"]["new_count"] == 1   # created before he looked: still new
