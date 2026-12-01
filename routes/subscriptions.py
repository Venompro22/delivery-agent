"""Repeat orders: the customer app (/me), guests through their signed tracking link, and the owner."""
from __future__ import annotations

import hmac

from flask import jsonify, request, session

import fileapp as core
import subscriptions as subs
from models import OrderStatus
from stock import lines

ACTIONS = ("pause", "resume", "skip", "unskip", "cancel")


def _is_demo() -> bool:
    """The public demo never creates or changes real subscriptions."""
    return session.get("role") == "viewer" or bool(session.get("demo"))


def _json_action():
    """The action of a POST, JSON only (CSRF: a cross-site form cannot send a JSON body)."""
    if not request.is_json:
        return None, core.bad_request("send JSON")
    action = str((request.get_json(silent=True) or {}).get("action", ""))
    return (action, None) if action in ACTIONS else (None, core.bad_request("unknown action"))


# ---------- the customer app ----------

def _customer():
    if core.current_role() != "customer":
        return None, (jsonify({"ok": False, "error": "customers only"}), 403)
    return session["uid"], None


@core.app.route("/api/me/subscriptions")
@core.login_required
def my_subscriptions():
    uid, refused = _customer()
    if refused:
        return refused
    return jsonify({"ok": True, "subscriptions": [subs.view(s) for s in subs.of_customer(uid)]})


@core.app.route("/api/me/subscriptions", methods=["POST"])
@core.login_required
def my_subscription_create():
    """"Repeat this order": one of MY new or delivered orders with catalog items."""
    uid, refused = _customer()
    if refused:
        return refused
    if _is_demo():
        return jsonify({"ok": False, "error": "not available in the demo"}), 403
    if not request.is_json:
        return core.bad_request("send JSON")
    body = request.get_json(silent=True) or {}
    oid = str(body.get("order_id", ""))
    order = core.store.get(oid) if oid in core.users.customer_order_ids(uid) else None
    if not order or order.status == OrderStatus.CANCELLED or not lines(order):
        return jsonify({"ok": False, "error": "order not found"}), 404
    values, error, field = subs.clean(body)
    if error:
        return core.bad_request(error, field)
    s = subs.create(order, values["every_days"], values["next_at"], values["time_window"], customer_id=uid)
    return jsonify({"ok": True, "subscription": subs.view(s)})


@core.app.route("/api/me/subscriptions/<sub_id>", methods=["POST"])
@core.login_required
def my_subscription_act(sub_id):
    uid, refused = _customer()
    if refused:
        return refused
    s = subs.get(sub_id)
    if not s or s["customer_id"] != uid:                    # never someone else's
        return jsonify({"ok": False, "error": "subscription not found"}), 404
    if _is_demo():
        return jsonify({"ok": False, "error": "not available in the demo"}), 403
    action, refused = _json_action()
    if refused:
        return refused
    ok, msg = subs.act(sub_id, action)
    return jsonify({"ok": True, "subscription": subs.view(subs.get(sub_id))}) if ok else core.bad_request(msg)


# ---------- guests: only with the signed tracking link of an order of the subscription ----------

def _guest_sub(order_id: str):
    given = request.args.get("k", "").encode()
    if not hmac.compare_digest(given, core.track_key(order_id).encode()):
        return None
    s = subs.for_order(order_id)
    return s if s and not s["customer_id"] else None       # an account's subscription: managed in the app


@core.app.route("/api/track/<order_id>/subscription")
def track_subscription(order_id):
    s = _guest_sub(order_id)
    if not s:
        return jsonify({"ok": False, "error": "not found"}), 404       # same answer for a bad key: no hints
    recent = [{"id": i, "track_url": f"/track/{i}?k={core.track_key(i)}"} for i in subs.orders_of(s["id"], 3)]
    return jsonify({"ok": True, "subscription": subs.view(s), "orders": recent})


@core.app.route("/api/track/<order_id>/subscription", methods=["POST"])
def track_subscription_act(order_id):
    s = _guest_sub(order_id)
    if not s:
        return jsonify({"ok": False, "error": "not found"}), 404
    action, refused = _json_action()
    if refused:
        return refused
    ok, msg = subs.act(s["id"], action)
    return jsonify({"ok": True, "subscription": subs.view(subs.get(s["id"]))}) if ok else core.bad_request(msg)


# ---------- the owner: Orders page "Subscriptions" tab ----------

def _owner():
    return None if core.current_role() == "owner" else (jsonify({"ok": False, "error": "owner only"}), 403)


@core.app.route("/api/subscriptions")
@core.owner_required
def owner_subscriptions():
    refused = _owner()
    if refused:
        return refused
    return jsonify({"ok": True, "subscriptions": [{**subs.view(s), "phone": s["phone"]} for s in subs.all_subs()]})


@core.app.route("/api/subscriptions/<sub_id>", methods=["POST"])
@core.owner_required
def owner_subscription_act(sub_id):
    refused = _owner()
    if refused:
        return refused
    action, refused = _json_action()
    if refused:
        return refused
    if action not in ("pause", "resume"):
        return core.bad_request("unknown action")
    ok, msg = subs.act(sub_id, action)
    return jsonify({"ok": True, "subscription": subs.view(subs.get(sub_id))}) if ok else core.bad_request(msg)


@core.app.route("/api/subscriptions/<sub_id>", methods=["PUT"])
@core.owner_required
def owner_subscription_next(sub_id):
    refused = _owner()
    if refused:
        return refused
    if not request.is_json:
        return core.bad_request("send JSON")
    ok, msg = subs.set_next(sub_id, str((request.get_json(silent=True) or {}).get("next_date", "")))
    if not ok:
        return core.bad_request(msg, "next_date")
    return jsonify({"ok": True, "subscription": subs.view(subs.get(sub_id))})
