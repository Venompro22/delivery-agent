"""👀 Demo viewer: sees the dashboard read-only, and only demo data."""
import fileapp
from models import Order


def _viewer(client):
    client.get("/demo?k=" + fileapp.demo_key())
    return client


def test_wrong_demo_key_is_refused(client):
    assert client.get("/demo?k=WRONG").status_code == 404


def test_viewer_can_open_the_dashboard(client):
    assert _viewer(client).get("/").status_code == 200


def test_viewer_cannot_write(client):
    assert _viewer(client).post("/api/drivers/x/status", json={}).status_code == 403


def test_viewer_cannot_open_security_pages(client):
    c = _viewer(client)
    assert c.get("/security/2fa").status_code == 403
    assert c.get("/api/security-log").status_code == 403


def test_viewer_only_sees_demo_orders(client):
    fileapp.store.add(Order(customer_name="Real", lat=30.2, lng=120.2))
    fileapp.store.add(Order(customer_name="Demo", lat=30.2, lng=120.2,
                            note=fileapp.DEMO_TAG + " x"))
    names = [o["name"] for o in _viewer(client).get("/api/orders").get_json()]
    assert "Demo" in names and "Real" not in names


def test_viewer_gets_the_banner_and_others_dont(client):
    assert "demo-banner" in _viewer(client).get("/").get_data(as_text=True)
    other = fileapp.app.test_client()
    assert "demo-banner" not in other.get("/login").get_data(as_text=True)


def test_public_try_link_opens_read_only_demo(client):
    assert client.get("/try").status_code == 302
    assert client.post("/api/drivers/x/status", json={}).status_code == 403


def test_visitor_who_opens_login_leaves_the_demo(client):
    _viewer(client)
    assert client.get("/login").status_code == 200        # login form, not a redirect home
    with client.session_transaction() as s:
        assert s.get("role") is None


def test_public_demo_can_be_turned_off(client, monkeypatch):
    monkeypatch.setenv("PUBLIC_DEMO", "0")
    assert client.get("/try").headers["Location"].endswith("/login")


def test_visitor_order_is_always_demo_and_unassigned(client):
    _viewer(client)
    r = client.post("/api/orders", json={"name": "V", "lat": 30.25, "lng": 119.72})
    o = fileapp.store.get(r.get_json()["id"])
    assert o.note.startswith(fileapp.DEMO_TAG) and o.driver_id is None


def test_visitor_cannot_touch_real_orders(client):
    real = Order(customer_name="Real", lat=30.2, lng=120.2)
    fileapp.store.add(real)
    _viewer(client)
    assert client.post(f"/api/orders/{real.id}/deliver").status_code == 403
    assert client.post(f"/api/orders/{real.id}/cancel").status_code == 403


def test_visitor_can_deliver_a_demo_order(client):
    demo = Order(customer_name="D", lat=30.2, lng=120.2, note=fileapp.DEMO_TAG + " x")
    fileapp.store.add(demo)
    _viewer(client)
    assert client.post(f"/api/orders/{demo.id}/deliver").status_code == 200


def test_visitor_cannot_train_the_ai(client):
    _viewer(client)
    assert client.post("/api/retrain").status_code == 403
    assert client.post("/api/feedback", json={}).status_code == 403


def test_demo_fills_itself_for_a_visitor(client):
    client.get("/try")
    assert any(o.note.startswith(fileapp.DEMO_TAG) for o in fileapp.store.all())


def test_old_demo_is_reset_but_real_orders_stay(client):
    import time
    real = Order(customer_name="Real", lat=30.2, lng=120.2)
    old = Order(customer_name="Old", lat=30.2, lng=120.2,
                note=fileapp.DEMO_TAG + " x", created_at=time.time() - 2 * 86400)
    fileapp.store.add(real)
    fileapp.store.add(old)
    client.get("/try")
    assert fileapp.store.get(old.id) is None          # stale demo gone
    assert fileapp.store.get(real.id) is not None     # real order untouched


def test_demo_rebuilt_when_a_promise_is_long_past(client):
    import time
    late = Order(customer_name="Late", lat=30.2, lng=120.2, note=fileapp.DEMO_TAG + " x",
                 promised_by=time.time() - 3600)
    fileapp.store.add(late)
    client.get("/try")
    assert fileapp.store.get(late.id) is None


def test_demo_has_history_with_quiet_regulars(client):
    import customers
    import time
    client.get("/try")
    demo = [o for o in fileapp.store.all() if (o.note or "").startswith(fileapp.DEMO_TAG)]
    assert sum(o.status.value == "delivered" for o in demo) > 30
    quiet = [c["name"] for c in customers.quiet(demo, time.time())]
    assert "李明" in quiet and "周婷" in quiet
