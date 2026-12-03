"""3D map (Gaode JS API 2.0): the shop, open orders and drivers on a tilted map with 3D buildings.

AMAP_KEY is the Web (JS API) key; it is public by design and locked to app.zhisong.app in the
Gaode console. AMAP_SECURITY (the 安全密钥) never reaches the browser: map requests go through
/_AMapService here, which adds it on the server (the proxy setup Gaode recommends).
"""
import os

import requests
from flask import Response, jsonify, render_template, request

import fileapp as core
import settings

# Gaode's proxy rules: two paths go to their own hosts, everything else to restapi
AMAP_HOSTS = (("v4/map/styles", "https://webapi.amap.com/v4/map/styles"),
              ("v3/vectormap", "https://fmap01.amap.com/v3/vectormap"))
AMAP_REST = "https://restapi.amap.com/"
AMAP_TIMEOUT_S = 8

# The 3D map page loads Gaode's script, tiles and workers: only that page gets these extra sources
MAP3D_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://webapi.amap.com https://*.amap.com; "
    "style-src 'self' 'unsafe-inline' https://*.amap.com; "
    "img-src 'self' data: blob: https://*.amap.com https://*.autonavi.com https://*.alicdn.com; "
    "connect-src 'self' https://*.amap.com https://*.autonavi.com; "
    "worker-src 'self' blob:; "
    "font-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'"
)


def amap_key() -> str:
    return os.environ.get("AMAP_KEY", "").strip()


# Who sees what: the owner the whole shop, a driver their own route, a customer their own delivery.
# Each mode reads only the API that role already has (/api/orders, /api/route, /api/me/live).
MODES = {"owner": ("owner", "/", "Dashboard"), "viewer": ("owner", "/", "Dashboard"),
         "driver": ("driver", "/driver", "Driver"), "customer": ("customer", "/me", "My orders")}


@core.app.route("/map3d")
@core.login_required
def map3d_page():
    mode, back_url, back_label = MODES.get(core.current_role(), MODES["driver"])
    s = core.settings_store().all()
    point = settings.shop_point(s)
    lat, lng = point or (core.driver.lat, core.driver.lng)
    return render_template("map3d.html", amap_key=amap_key(), shop=[lat, lng], shop_set=point is not None,
                           mode=mode, back_url=back_url, back_label=back_label)


@core.app.route("/_AMapService/<path:sub>")
@core.login_required
def amap_proxy(sub):
    """Forward a Gaode map request with the security code added; the browser never sees it."""
    secret = os.environ.get("AMAP_SECURITY", "").strip()
    if not secret:
        return jsonify({"ok": False, "error": "map service not configured"}), 404
    url = next((host + sub[len(prefix):] for prefix, host in AMAP_HOSTS if sub.startswith(prefix)),
               AMAP_REST + sub)                     # a path only: the host is always Gaode's
    params = [(k, v) for k, v in request.args.items(multi=True) if k != "jscode"] + [("jscode", secret)]
    try:
        r = requests.get(url, params=params, timeout=AMAP_TIMEOUT_S)
    except requests.RequestException:
        return jsonify({"ok": False, "error": "map service unreachable"}), 502
    return Response(r.content, status=r.status_code,
                    content_type=r.headers.get("Content-Type", "application/json"))
