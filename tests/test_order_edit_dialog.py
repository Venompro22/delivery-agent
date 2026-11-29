"""Orders page: editing uses one dialog, and every server error names the field it belongs to."""
import fileapp
from conftest import login


def new_order(client):
    r = client.post("/api/orders", json={"name": "Li", "lat": 30.25, "lng": 119.72}).get_json()
    return r["id"]


def put(client, oid, **body):
    return client.put(f"/api/orders/{oid}", json={"name": "Li", "phone": "", "note": "", **body})


def test_errors_name_their_field(client):
    login(client, "owner-pass")
    oid = new_order(client)
    cases = [({"name": ""}, "name"), ({"phone": "abc"}, "phone"), ({"note": "x" * 201}, "note"),
             ({"price": "abc"}, "price"), ({"price": "-5"}, "price"), ({"name": "محمد"}, "name")]
    for body, field in cases:
        r = put(client, oid, **body)
        assert r.status_code == 400 and r.get_json()["field"] == field, body


def test_valid_edit_saves_every_field(client):
    login(client, "owner-pass")
    oid = new_order(client)
    r = put(client, oid, name="王芳", phone="13900000001", note="5号楼302", price="25.5")
    assert r.get_json()["ok"]
    o = fileapp.store.get(oid)
    assert (o.customer_name, o.phone, o.note, o.price) == ("王芳", "13900000001", "5号楼302", 25.5)


def test_page_has_the_dialog_and_no_prompt_edit(client):
    login(client, "owner-pass")
    html = client.get("/orders").get_data(as_text=True)
    assert 'id="edit-dlg"' in html and "showModal()" in html
    assert "prompt('Customer name" not in html


def test_general_error_box_is_not_a_field_tip(client):
    """fieldError() reuses the element right after an input if it has class field-err;
    the dialog's general error box must not have it, or field errors land in a hidden box."""
    login(client, "owner-pass")
    html = client.get("/orders").get_data(as_text=True)
    assert 'id="ed-error" class="dlg-error"' in html
