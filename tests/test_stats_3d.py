"""3D views on the stats page: delivered orders of the last 4 weeks by weekday x hour, and where
they went in 250 m squares around the shop. Owner only; the page wires both boxes up."""
import time
from datetime import datetime

import fileapp
from conftest import login
from models import Order, OrderStatus


def _delivered(lat, lng, ago_days=1, **extra):
    now = time.time() - ago_days * 86400
    o = Order(customer_name="A", lat=lat, lng=lng, status=OrderStatus.DELIVERED, delivered_at=now,
              created_at=now - 600, **extra)
    fileapp._store_add(o)
    return o


def test_owner_gets_the_grid_and_the_cells(client):
    lat, lng = fileapp.driver.lat, fileapp.driver.lng          # no shop location yet: the default start
    a = _delivered(lat + 0.009, lng)                           # ~1 km north
    _delivered(lat + 0.009, lng)                               # same square
    _delivered(lat, lng + 0.5)                                 # ~50 km away: not on the 3D map
    _delivered(lat, lng, ago_days=40)                          # too old: left out of both
    login(client, "owner-pass")
    d = client.get("/api/stats/3d").get_json()
    done = datetime.fromtimestamp(a.delivered_at)
    assert d["total"] == 3 and d["grid"][done.weekday()][done.hour] >= 2
    assert len(d["cells"]) == 1
    x, z, n = d["cells"][0]
    assert n == 2 and abs(x) < 0.2 and -1.25 <= z <= -0.75      # north = negative z, like a map
    assert d["shop_set"] is False


def test_3d_numbers_are_owner_only(client):
    assert client.get("/api/stats/3d").status_code in (302, 401, 403)


def test_the_stats_page_has_both_3d_boxes_in_the_body(client):
    login(client, "owner-pass")
    html = client.get("/stats").get_data(as_text=True)
    assert 'id="s3d-week"' in html and 'id="s3d-map"' in html and "/static/stats3d.js?v=" in html
    assert html.index('class="quiet-wrap"') > html.index("<body")      # not inside <head> any more
