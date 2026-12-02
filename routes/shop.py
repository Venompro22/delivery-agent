"""Public shop page: new customers order without an account (/shop). The order is REQUESTED,
so the owner still has to Accept it; the guest gets a signed tracking link."""
from __future__ import annotations

import io
import os
import time

from flask import jsonify, render_template, request, send_file, session
from geo import haversine_km
from models import OrderStatus
from users import PHONE_RE

import db
import stock
import fileapp as core
from routes.customer import checked_cart, new_request
from settings import shop_point

MAX_OPEN_PER_PHONE = 3        # guest orders still waiting for the shop, per phone number
MAX_PER_IP_HOUR = 5           # guest orders per IP per hour
MAX_SHOP_HOUR = 20            # guest orders per hour, all guests together
CLOSED = "The shop is not taking orders right now / 本店暂停接单"
LIMIT_PHONE = "You already have 3 orders waiting for the shop / 你已有 3 个订单在等商家确认"
LIMIT_BUSY = "Too many orders right now, please try again later / 下单太频繁，请稍后再试"
SCHEMA = """CREATE TABLE IF NOT EXISTS guest_orders (
    order_id TEXT PRIMARY KEY,
    phone    TEXT NOT NULL,
    ip       TEXT NOT NULL,
    at       REAL NOT NULL
)"""


def shop_name() -> str:
    return os.environ.get("SHOP_NAME", "智送管家")


def _guest_db(sql: str, params: tuple = ()):
    con = db.connect(core.store.path)
    try:
        con.execute(SCHEMA)
        rows = con.execute(sql, params).fetchall() if sql.lstrip().upper().startswith("SELECT") \
            else con.execute(sql, params)
        con.commit()
        return rows
    finally:
        con.close()


def _limit_hit(phone: str, ip: str, now: float) -> str | None:
    """Which abuse limit this guest order would break, as the message to show (or None).
    ponytail: count then insert, not atomic; two processes can each let one extra order through."""
    ids = [r[0] for r in _guest_db("SELECT order_id FROM guest_orders WHERE phone = ?", (phone,))]
    open_ = [o for o in (core.store.get(i) for i in ids) if o and o.status == OrderStatus.REQUESTED]
    if len(open_) >= MAX_OPEN_PER_PHONE:
        return LIMIT_PHONE
    hour = now - 3600
    if _guest_db("SELECT COUNT(*) FROM guest_orders WHERE ip = ? AND at > ?", (ip, hour))[0][0] >= MAX_PER_IP_HOUR:
        return LIMIT_BUSY
    if _guest_db("SELECT COUNT(*) FROM guest_orders WHERE at > ?", (hour,))[0][0] >= MAX_SHOP_HOUR:
        return LIMIT_BUSY
    return None


def _is_demo() -> bool:
    """The public demo (viewer or demo customer) never places real guest orders."""
    return session.get("role") == "viewer" or bool(session.get("demo"))


@core.app.route("/shop")
def shop_page():
    return render_template("shop.html", shop_name=shop_name())


@core.app.route("/api/shop/info")
def shop_info_public():
    """What /shop needs: the active catalog and the shop rules. No login."""
    import slots
    s = core.settings_store().all()
    products = [{k: p[k] for k in ("id", "name", "price", "unit", "available")}      # available None = untracked
                for p in stock.with_available(core.product_store().all())]
    return jsonify({"ok": True, "name": shop_name(), "products": products,
                    "delivery_fee": s["delivery_fee"], "free_over": s["free_over"], "min_order": s["min_order"],
                    "max_km": s["max_km"], "accepting": s["accepting"],
                    "closed_message": s["closed_message"] or CLOSED,
                    "slots": slots.choices(s)})


@core.app.route("/api/shop/order", methods=["POST"])
def shop_place_order():
    """A guest order: name + China mobile, no password. Prices come from the catalog."""
    if _is_demo():
        return jsonify({"ok": False, "error": "not available in the demo"}), 403
    if not request.is_json:
        return core.bad_request("send JSON")
    body = request.get_json(silent=True) or {}
    if str(body.get("website", "")).strip():        # honeypot: people never see this field
        return jsonify({"ok": True})                 # dropped silently: nothing stored, nothing sent
    s = core.settings_store().all()
    if not s["accepting"]:
        return jsonify({"ok": False, "error": s["closed_message"] or CLOSED}), 403

    name = str(body.get("name", "")).strip()
    phone = str(body.get("phone", "")).strip()
    if not 1 <= len(name) <= 40:
        return core.bad_request("Please enter your name / 请填写姓名", "name")
    refused = core.arabic_refused(name=name)
    if refused:
        return refused
    if not PHONE_RE.fullmatch(phone):
        return core.bad_request("Please enter an 11-digit China mobile number / 请填写 11 位手机号", "phone")

    cart, refused = checked_cart(body)
    if refused:
        return refused
    if s["max_km"] > 0:
        # The saved shop location; until the owner sets one, the default driver start (as before).
        lat, lng = shop_point(s) or (core.driver.lat, core.driver.lng)
        km = haversine_km(lat, lng, cart["lat"], cart["lng"])
        if km > s["max_km"]:
            return core.bad_request(f"Too far: we deliver within {s['max_km']:g} km / "
                                    f"超出配送范围：{s['max_km']:g} 公里以内", "map")

    import slots
    slot, slot_error = slots.check(body, s)
    if slot_error:
        return core.bad_request(slot_error, "slot")

    now, ip = time.time(), core.client_ip()
    limit = _limit_hit(phone, ip, now)
    if limit:
        return jsonify({"ok": False, "error": limit}), 429
    # No _snap_to_learned here: a guest could type someone else's phone and see their home on the
    # tracking map. And never link the order to an account by phone number: only the signed link.
    order = new_request(name, phone, cart, slot=slot)
    if body.get("repeat") is True:                  # "repeat every week": same time next week, managed by the link
        import subscriptions
        subscriptions.create(order, 7, subscriptions._add_days(order.created_at, 7))
    _guest_db("INSERT INTO guest_orders (order_id, phone, ip, at) VALUES (?, ?, ?, ?)", (order.id, phone, ip, now))
    # No ticket preview here: it would reveal the balance of whatever phone was typed
    return jsonify({"ok": True, "id": order.id, "total": order.price, "fee": cart["fee"],
                    "track_url": f"/track/{order.id}?k={core.track_key(order.id)}"})


@core.app.route("/api/shop/qr.png")
@core.login_required
def shop_qr():
    """The /shop link as a QR code PNG for the owner to print. Owner only (not the demo)."""
    if core.current_role() != "owner":
        return jsonify({"ok": False, "error": "owner only"}), 403
    import qrcode
    buf = io.BytesIO()
    qrcode.make(request.url_root.rstrip("/") + "/shop", box_size=10, border=2).save(buf, format="PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png", download_name="shop-qr.png",
                     as_attachment=request.args.get("download") == "1")
