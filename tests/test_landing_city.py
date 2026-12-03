"""Landing page: the 3D city behind the hero is wired up, its files are served, and nothing
about it can block the page (it loads after the page, only with WebGL, and fails quietly)."""
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def test_the_hero_has_the_city_layer_and_the_loader(client):
    html = client.get("/login").get_data(as_text=True)
    assert 'class="city"' in html and "/static/city3d.js?v=" in html
    js = open(os.path.join(HERE, "static", "landing.js"), encoding="utf-8").read()
    assert "getContext('webgl2')" in js and "saveData" in js and ".catch(() => {})" in js


def test_the_city_and_three_js_are_served_from_our_own_server(client):
    city = client.get("/static/city3d.js")
    assert city.status_code == 200
    assert "./vendor/three/three.module.min.js" in city.get_data(as_text=True)    # no CDN: works in China
    assert client.get("/static/vendor/three/three.module.min.js").status_code == 200


def test_the_city_runs_only_while_seen():
    js = open(os.path.join(HERE, "static", "city3d.js"), encoding="utf-8").read()
    assert "IntersectionObserver" in js and "visibilitychange" in js and "still" in js
