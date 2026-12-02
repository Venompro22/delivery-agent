"""Public /shop page: guest orders without an account, priced by the server, REQUESTED for the
owner to Accept, with a signed tracking link, abuse limits, open/closed and a distance limit."""
import re

import fileapp
import pytest
from conftest import login, login_driver
from models import OrderStatus
from routes import shop
from test_customer_ordering import PW, owner_adds_products

ARABIC = re.compile("[؀-ۿݐ-ݿﭐ-﷿ﹰ-﻿]")


@pytest.fixture
def catalog(client, monkeypatch):
    """Water ¥18, tea ¥4.5 (active), an old product (hidden); Telegram pings captured."""
    pings = []
    monkeypatch.setattr(fileapp, "_notify_new_request", lambda order, summary: pings.append((order.id, summary)))
    water, tea, hidden = owner_adds_products(client)
    return {"water": water, "tea": tea, "hidden": hidden, "pings": pings}


def guest(client, items, ip="10.0.0.1", **extra):
    near = (fileapp.driver.lat + 0.002, fileapp.driver.lng)  # ~200 m from the shop (other tests move it)
    body = {"items": items, "lat": near[0], "lng": near[1], "address": "5号楼302", "name": "王芳",
            "phone": "13800138000", **extra}
    return client.post("/api/shop/order", json=body, environ_base={"REMOTE_ADDR": ip})


def settings(client, **values):
    login(client, "owner-pass")
    assert client.put("/api/settings/shop", json=values).status_code == 200
    client.post("/logout")


def test_page_and_info_are_public_chinese_first_and_never_arabic(client, catalog):
    page = client.get("/shop")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert '<html lang="zh-CN">' in html and "let lang = 'zh'" in html and not ARABIC.search(html)
    info = client.get("/api/shop/info").get_json()
    assert sorted(p["name"] for p in info["products"]) == ["桶装水", "茶"]          # hidden one left out
    assert info["accepting"] is True and not ARABIC.search(str(info))


def test_prices_are_computed_by_the_server(client, catalog):
    settings(client, delivery_fee="5", free_over="100")
    r = guest(client, [{"id": catalog["water"]["id"], "qty": 2, "price": 0},
                       {"id": catalog["tea"]["id"], "qty": 1, "price": 0}], total=1)
    d = r.get_json()
    assert r.status_code == 200 and d["total"] == 18 * 2 + 4.5 + 5 and d["fee"] == 5
    o = fileapp.store.get(d["id"])
    assert o.price == 45.5 and '"price": 18.0' in o.items


def test_inactive_and_unknown_products_are_refused(client, catalog):
    assert guest(client, [{"id": catalog["hidden"]["id"], "qty": 1}]).status_code == 400
    assert guest(client, [{"id": "nope", "qty": 1}]).status_code == 400
    assert fileapp.store.all() == [] and catalog["pings"] == []


def test_honeypot_is_dropped_silently(client, catalog):
    r = guest(client, [{"id": catalog["water"]["id"], "qty": 1}], website="http://spam.example")
    assert r.status_code == 200 and r.get_json() == {"ok": True}
    assert fileapp.store.all() == [] and catalog["pings"] == []


def test_order_is_requested_visible_to_the_owner_and_pings_telegram(client, catalog):
    d = guest(client, [{"id": catalog["water"]["id"], "qty": 1}]).get_json()
    o = fileapp.store.get(d["id"])
    assert o.status == OrderStatus.REQUESTED and o.customer_name == "王芳" and o.phone == "13800138000"
    assert "5号楼302" in o.note and o.driver_id is None
    assert catalog["pings"] == [(o.id, "桶装水 x1")]
    login(client, "owner-pass")
    listed = client.get("/api/orders").get_json()
    assert any(x["id"] == o.id and x["status"] == "requested" for x in listed)
    assert client.post(f"/api/orders/{o.id}/confirm").status_code == 200       # the owner accepts it
    assert fileapp.store.get(o.id).status == OrderStatus.PENDING


def test_tracking_link_works_only_for_that_order(client, catalog):
    a = guest(client, [{"id": catalog["water"]["id"], "qty": 1}]).get_json()
    b = guest(client, [{"id": catalog["tea"]["id"], "qty": 1}], phone="13800138001").get_json()
    key_a = a["track_url"].split("k=")[1]
    assert a["track_url"] == f"/track/{a['id']}?k={key_a}"
    assert client.get(a["track_url"]).status_code == 200
    track = client.get(f"/api/track/{a['id']}?k={key_a}")
    assert track.status_code == 200 and track.get_json()["status"] == "requested"
    assert client.get(f"/api/track/{b['id']}?k={key_a}").status_code == 404     # a's key never opens b
    assert client.get(f"/api/track/{a['id']}?k=wrong").status_code == 404


def test_guest_order_is_never_linked_to_an_account_by_phone(client, catalog):
    client.post("/signup", data={"role": "customer", "phone": "13800138000", "name": "Fang", "password": PW})
    client.post("/logout")
    d = guest(client, [{"id": catalog["water"]["id"], "qty": 1}]).get_json()
    uid = fileapp.users.by_phone("13800138000")["id"]
    assert d["id"] not in fileapp.users.customer_order_ids(uid)


def test_max_3_open_requests_per_phone(client, catalog):
    item = [{"id": catalog["water"]["id"], "qty": 1}]
    ids = [guest(client, item, ip=f"10.0.1.{i}").get_json()["id"] for i in range(3)]
    r = guest(client, item, ip="10.0.1.9")
    assert r.status_code == 429 and r.get_json()["error"] == shop.LIMIT_PHONE
    fileapp.store.get(ids[0]).status = OrderStatus.PENDING                     # the owner accepted one
    fileapp.store.save()
    assert guest(client, item, ip="10.0.1.9").status_code == 200


def test_max_5_guest_orders_per_ip_per_hour(client, catalog):
    item = [{"id": catalog["water"]["id"], "qty": 1}]
    for i in range(5):
        assert guest(client, item, phone=f"1380013810{i}").status_code == 200
    r = guest(client, item, phone="13800138109")
    assert r.status_code == 429 and r.get_json()["error"] == shop.LIMIT_BUSY
    assert len(fileapp.store.all()) == 5


def test_max_20_guest_orders_per_hour_shop_wide(client, catalog):
    item = [{"id": catalog["water"]["id"], "qty": 1}]
    for i in range(20):
        assert guest(client, item, ip=f"10.0.{2 + i // 5}.{i}", phone=f"138001382{i:02d}").status_code == 200
    r = guest(client, item, ip="10.9.9.9", phone="13800138299")
    assert r.status_code == 429 and r.get_json()["error"] == shop.LIMIT_BUSY
    assert len(fileapp.store.all()) == 20


def test_shop_closed_shows_the_message_and_refuses_orders(client, catalog):
    settings(client, accepting=False, closed_message="今天休息，明天 9:00 营业")
    info = client.get("/api/shop/info").get_json()
    assert info["accepting"] is False and info["closed_message"] == "今天休息，明天 9:00 营业"
    r = guest(client, [{"id": catalog["water"]["id"], "qty": 1}])
    assert r.status_code == 403 and r.get_json()["error"] == "今天休息，明天 9:00 营业"
    assert fileapp.store.all() == []
    settings(client, accepting=True)
    assert guest(client, [{"id": catalog["water"]["id"], "qty": 1}]).status_code == 200


def test_settings_reject_bad_values(client):
    login(client, "owner-pass")
    assert client.put("/api/settings/shop", json={"accepting": "no"}).status_code == 400
    r = client.put("/api/settings/shop", json={"closed_message": "مغلق"})
    assert r.status_code == 400 and r.get_json()["field"] == "closed_message"
    assert client.get("/api/settings/shop").get_json()["closed_message"] == ""


def test_distance_limit(client, catalog):
    item = [{"id": catalog["water"]["id"], "qty": 1}]
    settings(client, max_km="1")
    far = guest(client, item, lat=fileapp.driver.lat + 0.02)                      # ~2.2 km away
    assert far.status_code == 400 and "1 km" in far.get_json()["error"] and far.get_json()["field"] == "map"
    assert guest(client, item).status_code == 200                                # ~200 m: fine
    settings(client, max_km="")                                                   # empty = no limit
    assert guest(client, item, lat=fileapp.driver.lat + 0.02, phone="13800138001").status_code == 200


def test_contact_checks_and_no_arabic_in_replies(client, catalog):
    item = [{"id": catalog["water"]["id"], "qty": 1}]
    for extra, field in (({"name": ""}, "name"), ({"phone": "12345"}, "phone"), ({"name": "فاطمة"}, "name"),
                         ({"address": "عنوان"}, "address")):
        r = guest(client, item, **extra)
        assert r.status_code == 400 and r.get_json()["field"] == field, extra
        assert not ARABIC.search(r.get_data(as_text=True))
    assert client.post("/api/shop/order", data={"items": "x"}).status_code == 400   # JSON only
    assert fileapp.store.all() == []


def test_demo_cannot_place_real_guest_orders(client, catalog):
    item = [{"id": catalog["water"]["id"], "qty": 1}]
    client.get("/demo?k=" + fileapp.demo_key())                                  # the owner-side demo
    assert guest(client, item).status_code == 403
    client.get("/try/customer")                                                  # the customer-side demo
    assert guest(client, item).status_code == 403
    assert not [o for o in fileapp.store.all() if not (o.note or "").startswith(fileapp.DEMO_TAG)]
    assert catalog["pings"] == []


def test_qr_code_is_a_png_for_the_owner_only(client):
    assert client.get("/api/shop/qr.png").status_code == 401                     # not logged in
    login_driver(client)
    assert client.get("/api/shop/qr.png").status_code == 403
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.get("/api/shop/qr.png").status_code == 403
    client.get("/try/exit")
    login(client, "owner-pass")
    r = client.get("/api/shop/qr.png")
    assert r.status_code == 200 and r.mimetype == "image/png" and r.data.startswith(b"\x89PNG")
    assert "attachment" in client.get("/api/shop/qr.png?download=1").headers["Content-Disposition"]
    page = client.get("/products").get_data(as_text=True)
    assert "Shop link" in page and "/api/shop/qr.png" in page


# ---------- fixed shop location (the point max_km is measured from) ----------

def test_distance_is_measured_from_the_saved_shop_location(client, catalog):
    item = [{"id": catalog["water"]["id"], "qty": 1}]
    start = (fileapp.driver.lat, fileapp.driver.lng)
    shop_at = (start[0] + 0.05, start[1])                                       # ~5.5 km north of the driver start
    settings(client, max_km="1", shop_lat=str(shop_at[0]), shop_lng=str(shop_at[1]))
    r = guest(client, item)                                                     # ~200 m from the driver start
    assert r.status_code == 400 and r.get_json()["field"] == "map"
    assert guest(client, item, lat=shop_at[0] + 0.002, lng=shop_at[1]).status_code == 200
    assert (fileapp.driver.lat, fileapp.driver.lng) == start                     # drivers' routes start as before


def test_without_a_saved_location_the_driver_start_is_used_and_the_owner_sees_a_hint(client, catalog):
    item = [{"id": catalog["water"]["id"], "qty": 1}]
    settings(client, max_km="1")
    assert guest(client, item).status_code == 200                               # near the driver start
    assert guest(client, item, lat=fileapp.driver.lat + 0.05, phone="13800138001").status_code == 400
    login(client, "owner-pass")
    s = client.get("/api/settings/shop").get_json()
    assert s["shop_lat"] is None and s["shop_lng"] is None
    assert "Set your shop location" in client.get("/products").get_data(as_text=True)


def test_only_the_owner_can_set_the_shop_location(client):
    body = {"shop_lat": "30.3", "shop_lng": "119.7"}
    assert client.put("/api/settings/shop", json=body).status_code == 401       # not logged in
    login_driver(client)
    assert client.put("/api/settings/shop", json=body).status_code == 403
    client.post("/logout")
    client.get("/demo?k=" + fileapp.demo_key())
    assert client.put("/api/settings/shop", json=body).status_code == 403       # demo viewer
    client.get("/try/exit")
    login(client, "owner-pass")
    assert client.get("/api/settings/shop").get_json()["shop_lat"] is None
    s = client.put("/api/settings/shop", json=body).get_json()["settings"]
    assert (s["shop_lat"], s["shop_lng"]) == (30.3, 119.7)


def test_shop_location_is_validated(client):
    login(client, "owner-pass")
    for body in ({"shop_lat": "91", "shop_lng": "119"}, {"shop_lat": "30", "shop_lng": "181"},
                 {"shop_lat": "abc", "shop_lng": "119"}, {"shop_lat": "30"}, {"shop_lat": "30", "shop_lng": ""},
                 {"shop_lat": "nan", "shop_lng": "119"}, {"shop_lat": "inf", "shop_lng": "119"}):
        assert client.put("/api/settings/shop", json=body).status_code == 400, body
    assert client.get("/api/settings/shop").get_json()["shop_lat"] is None       # nothing saved
    client.put("/api/settings/shop", json={"shop_lat": "30.3", "shop_lng": "119.7"})
    s = client.put("/api/settings/shop", json={"shop_lat": "", "shop_lng": ""}).get_json()["settings"]
    assert s["shop_lat"] is None and s["shop_lng"] is None                     # both empty clears it


def test_products_page_has_the_shop_location_map(client):
    login(client, "owner-pass")
    html = client.get("/products").get_data(as_text=True)
    assert 'id="shop-map"' in html and "height: 220px" in html
    assert html.index("vendor/leaflet/leaflet.js") < html.index("L.map('shop-map'")    # Leaflet before the map
    assert f"setView([{fileapp.driver.lat}, {fileapp.driver.lng}], 15)" in html        # unset: the driver start
    assert "scrollWheelZoom: false" in html and "dragging: !L.Browser.mobile" in html  # no scroll hijack
    assert "webrd0{s}.is.autonavi.com" in html and "World_Light_Gray_Base" in html     # dashboard tiles
    assert 'id="s-lat"' in html and 'id="s-lng"' in html                               # typed fallback kept


def test_demo_visitor_opening_the_shop_leaves_the_demo(client):
    """A demo customer (or demo viewer) who opens /shop gets the real shop, not /me of the demo."""
    for entry in ("/try/customer", "/try/driver"):
        client.get(entry)
        r = client.get("/shop")
        assert r.status_code == 200 and "shop" in r.get_data(as_text=True).lower()
        with client.session_transaction() as sess:
            assert not sess.get("demo") and sess.get("role") is None


def test_real_customer_still_goes_to_their_page(client):
    client.post("/signup", data={"role": "customer", "phone": "13900000077", "name": "Kehu",
                                 "password": "Str0ng!Pass2026"})
    client.post("/login", data={"phone": "13900000077", "password": "Str0ng!Pass2026"})
    r = client.get("/shop")
    assert r.status_code == 302 and r.headers["Location"].endswith("/me")
