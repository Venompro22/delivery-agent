"""3D map (Gaode JS API): owner page, its own CSP, and the proxy that adds the security code
on the server so the browser never sees it."""
from conftest import login, login_driver
from test_customer_ordering import as_customer
from routes import map3d


class FakeResp:
    def __init__(self):
        self.content, self.status_code, self.headers = b'{"status":"1"}', 200, {"Content-Type": "application/json"}


def test_page_needs_a_login_and_says_when_the_key_is_missing(client, monkeypatch):
    monkeypatch.delenv("AMAP_KEY", raising=False)
    assert client.get("/map3d").status_code in (302, 401, 403)
    login(client, "owner-pass")
    r = client.get("/map3d")
    html = r.get_data(as_text=True)
    assert r.status_code == 200 and "needs a Gaode key" in html and 'data-key=""' in html
    assert 'data-role="owner"' in html and 'href="/"' in html


def test_driver_and_customer_get_their_own_view(client, monkeypatch):
    monkeypatch.setenv("AMAP_KEY", "public-web-key")
    login_driver(client)
    html = client.get("/map3d").get_data(as_text=True)
    assert 'data-role="driver"' in html and 'href="/driver"' in html
    assert 'href="/map3d"' in client.get("/driver").get_data(as_text=True)          # the 3D button
    client.post("/logout")
    as_customer(client)
    r = client.get("/map3d")
    assert r.status_code == 200 and 'data-role="customer"' in r.get_data(as_text=True)   # allowed for customers
    assert 'href="/map3d"' in client.get("/me").get_data(as_text=True)
    assert client.get("/api/orders").status_code in (302, 401, 403)                 # still only their own data


def test_page_with_a_key_gets_gaode_in_its_csp_and_never_the_secret(client, monkeypatch):
    monkeypatch.setenv("AMAP_KEY", "public-web-key")
    monkeypatch.setenv("AMAP_SECURITY", "very-secret-code")
    login(client, "owner-pass")
    r = client.get("/map3d")
    html = r.get_data(as_text=True)
    assert 'data-key="public-web-key"' in html and "very-secret-code" not in html
    assert "https://webapi.amap.com" in r.headers["Content-Security-Policy"]
    assert r.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"     # whitelist check needs it
    other = client.get("/orders").headers["Content-Security-Policy"]
    assert "webapi.amap.com" not in other and "unsafe-eval" not in other         # only the map page is relaxed


def test_proxy_adds_the_security_code_and_keeps_gaode_hosts(client, monkeypatch):
    monkeypatch.setenv("AMAP_SECURITY", "very-secret-code")
    calls = []
    monkeypatch.setattr(map3d.requests, "get", lambda url, params, timeout: calls.append((url, params)) or FakeResp())
    assert client.get("/_AMapService/v3/log/init?key=k").status_code in (302, 401, 403)   # logged in only
    login(client, "owner-pass")
    assert client.get("/_AMapService/v3/log/init?key=k&jscode=fake").status_code == 200
    assert client.get("/_AMapService/v4/map/styles?id=1").status_code == 200
    (u1, p1), (u2, p2) = calls
    assert u1 == "https://restapi.amap.com/v3/log/init" and ("jscode", "very-secret-code") in p1
    assert ("jscode", "fake") not in p1                                  # the browser cannot set it
    assert u2 == "https://webapi.amap.com/v4/map/styles"


def test_proxy_without_a_security_code_is_off(client, monkeypatch):
    monkeypatch.delenv("AMAP_SECURITY", raising=False)
    login(client, "owner-pass")
    assert client.get("/_AMapService/v3/log/init").status_code == 404


def test_dashboard_links_to_the_3d_map(client):
    login(client, "owner-pass")
    assert 'href="/map3d"' in client.get("/").get_data(as_text=True)
