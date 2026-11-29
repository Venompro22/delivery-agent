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


def test_pro_js_defines_the_ui_kit():
    js = open(os.path.join(os.path.dirname(__file__), "..", "static", "pro.js"), encoding="utf-8").read()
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
