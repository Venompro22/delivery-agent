"""Saved text is refused when it has Arabic script ("Please use Chinese or English / 请使用中文或英文"),
so the database never holds it. Text the AI only reads (Darija questions/commands) still works."""
import fileapp
import owner_ai
from conftest import login
from models import Order
from test_customer_ordering import PW, as_customer, owner_adds_products, place

MSG = "Please use Chinese or English / 请使用中文或英文"
AR = "كريم"


def refused(r, field):
    d = r.get_json()
    return r.status_code == 400 and d["error"] == MSG and d.get("field") == field


def test_message_is_the_shared_one():
    assert owner_ai.NO_ARABIC == MSG


def test_signup_names_are_refused_next_to_the_field(client):
    for role, phone in (("customer", "13900000011"), ("driver", "13900000012")):
        page = client.post("/signup", data={"role": role, "phone": phone, "name": f"Li {AR}",
                                            "password": PW}).get_data(as_text=True)
        assert f'<div class="field-err">{MSG}</div>' in page, role
        assert fileapp.users.by_phone(phone) is None                       # nothing stored
    client.post("/signup", data={"role": "customer", "phone": "13900000013", "name": "李明", "password": PW})
    assert fileapp.users.by_phone("13900000013")["name"] == "李明"          # Chinese is fine


def test_owner_order_form_name_and_note(client):
    login(client, "owner-pass")
    base = {"name": "Li", "lat": 30.25, "lng": 119.72}
    assert refused(client.post("/api/orders", json={**base, "name": AR}), "name")
    assert refused(client.post("/api/orders", json={**base, "note": f"5号楼 {AR}"}), "note")
    assert fileapp.store.all() == []
    assert client.post("/api/orders", json={**base, "note": "5号楼302"}).status_code == 200


def test_order_edit_name_and_note(client):
    login(client, "owner-pass")
    o = fileapp.store.add(Order(customer_name="Li", lat=30.25, lng=119.72, note="5号楼"))
    assert refused(client.put(f"/api/orders/{o.id}", json={"name": AR}), "name")
    assert refused(client.put(f"/api/orders/{o.id}", json={"note": AR}), "note")
    fileapp.store.load()
    o = fileapp.store.get(o.id)
    assert (o.customer_name, o.note) == ("Li", "5号楼")


def test_customer_order_address(client):
    water, _, _ = owner_adds_products(client)
    as_customer(client)
    assert refused(place(client, [{"id": water["id"], "qty": 1}], address=f"5号楼 {AR}"), "address")
    assert fileapp.store.all() == []


def test_product_name_and_unit(client):
    login(client, "owner-pass")
    assert refused(client.post("/api/products", json={"name": AR, "price": "2"}), "name")
    assert refused(client.post("/api/products", json={"name": "Water", "price": "2", "unit": AR}), "unit")
    assert fileapp.product_store().all(include_hidden=True) == []
    p = client.post("/api/products", json={"name": "Water", "price": "2", "unit": "瓶"}).get_json()["product"]
    assert refused(client.put(f"/api/products/{p['id']}", json={"name": AR}), "name")
    assert refused(client.put(f"/api/products/{p['id']}", json={"unit": AR}), "unit")
    assert [(x["name"], x["unit"]) for x in fileapp.product_store().all(include_hidden=True)] == [("Water", "瓶")]


def test_owner_ai_add_product_with_an_arabic_name_is_refused_on_confirm(client):
    login(client, "owner-pass")
    r = client.post("/api/agent", json={"text": f"add product {AR} 2 yuan bottle"}).get_json()
    assert r["token"]                                                       # previewed: refused on Confirm
    done = client.post("/api/agent/confirm", json={"token": r["token"]})
    assert done.status_code == 400 and MSG in done.get_json()["error"]
    assert fileapp.product_store().all(include_hidden=True) == []


def test_darija_in_the_ai_boxes_still_works(client):
    login(client, "owner-pass")
    fileapp.store.add(Order(customer_name="Karim", lat=30.25, lng=119.72, phone="13700001111"))
    r = client.post("/api/agent", json={"text": "شحال دخلنا اليوم؟"}).get_json()
    assert r["topic"] == "revenue_today" and r["reply"].startswith("Revenue today")
    r = client.post("/api/agent", json={"text": "الغي Karim"}).get_json()          # Darija command
    assert r["action"] == "preview"
    assert client.post("/api/agent/confirm", json={"token": r["token"]}).status_code == 200
    assert fileapp.store.all()[0].status.value == "cancelled"
    r = client.post("/api/agent", json={"text": "زيد سلعة Water 2 bottle"}).get_json()
    assert r["action"] == "preview"
    assert client.post("/api/agent/confirm", json={"token": r["token"]}).status_code == 200
    assert [p["name"] for p in fileapp.product_store().all()] == ["Water"]   # Darija command, English name
    client.post("/logout")
    owner_adds_products(client)
    as_customer(client, "13900000021")
    assert client.post("/api/me/ai-order", json={"text": "جوج د الما"}).status_code == 200
