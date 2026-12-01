"""Owner pages use the in-page ui.* dialogs, never the browser's alert/confirm/prompt
(those are blocked in many installed phone apps and freeze the page)."""
import os
import re

from conftest import login

NATIVE = re.compile(r"(?<![\w.])(?:window\.)?(?:alert|confirm|prompt)\(")


def test_owner_pages_have_no_native_dialogs(client):
    login(client, "owner-pass")
    for page in ("/", "/orders", "/products", "/drivers"):
        html = client.get(page).get_data(as_text=True)
        scripts = "\n".join(re.findall(r"<script>(.*?)</script>", html, re.S))
        assert not NATIVE.search(scripts), page


def test_ui_js_defines_the_ui_kit():
    js = open(os.path.join(os.path.dirname(__file__), "..", "static", "ui.js"), encoding="utf-8").read()
    for name in ("window.ui", "function toast", "function confirmBox", "function show", "async function copy"):
        assert name in js


def test_products_page_has_the_edit_dialog_in_the_body(client):
    login(client, "owner-pass")
    html = client.get("/products").get_data(as_text=True)
    assert html.index('id="prod-dlg"') > html.index("<body")
    assert "prompt('Product name" not in html


def test_product_errors_name_their_field(client):
    login(client, "owner-pass")
    pid = client.post("/api/products", json={"name": "Water", "price": "18"}).get_json()["product"]["id"]
    r = client.put(f"/api/products/{pid}", json={"name": "Water", "price": "-3", "unit": ""})
    assert r.status_code == 400 and r.get_json()["field"] == "price"
    r = client.post("/api/products", json={"name": "Tea", "price": "abc"})
    assert r.status_code == 400 and r.get_json()["field"] == "price"


def test_every_page_that_calls_ui_loads_it(client):
    login(client, "owner-pass")
    for page in ("/", "/orders", "/products", "/drivers", "/stats"):
        html = client.get(page).get_data(as_text=True)
        assert "/static/ui.js" in html and "/static/css/ui.css" in html, page


def test_customer_screen_uses_in_page_dialogs(client):
    client.get("/try/customer")
    html = client.get("/me").get_data(as_text=True)
    assert "/static/ui.js" in html
    scripts = "\n".join(re.findall(r"<script>(.*?)</script>", html, re.S))
    assert not NATIVE.search(scripts)
    assert "keep: '保留'" in html


def test_orders_page_can_mark_delivered_and_stock_moves(client):
    import fileapp
    login(client, "owner-pass")
    html = client.get("/orders").get_data(as_text=True)
    assert "deliverOrder(" in html
    pid = client.post("/api/products", json={"name": "Water", "price": "18", "stock": "10"}).get_json()["product"]["id"]
    from models import Order
    import json
    o = Order(customer_name="Li", lat=30.25, lng=119.72,
              items=json.dumps([{"id": pid, "name": "Water", "unit": "", "price": 18, "qty": 3}]))
    fileapp.store.add(o)
    assert client.post(f"/api/orders/{o.id}/deliver").get_json()["ok"]
    stock = [p for p in client.get("/api/products?all=1").get_json() if p["id"] == pid][0]["stock"]
    assert stock == 7
