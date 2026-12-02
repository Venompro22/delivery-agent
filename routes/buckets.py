"""Empty buckets (押桶): the customer's balance, the guest's (signed link only), and the owner's list."""
from __future__ import annotations

import hmac

from flask import jsonify, request, session

import buckets
import fileapp as core


@core.app.route("/api/me/buckets")
@core.login_required
def my_buckets():
    """"You have N buckets from the shop (deposit ¥X)" on /me."""
    if core.current_role() != "customer":
        return jsonify({"ok": False, "error": "customers only"}), 403
    return jsonify({"ok": True, **buckets.balance(session["uid"])})


@core.app.route("/api/track/<order_id>/buckets")
def track_buckets(order_id):
    """The tracking page: only what concerns THIS order (buckets delivered, empties collected on it).
    Never a phone number's overall balance: anyone can place an order with someone else's phone.
    The full balance is for the logged-in account (/me) and the owner."""
    given = request.args.get("k", "").encode()
    order = core.store.get(order_id)
    if not order or not hmac.compare_digest(given, core.track_key(order_id).encode()):
        return jsonify({"ok": False, "error": "not found"}), 404
    return jsonify({"ok": True, **buckets.of_order(order_id)})


def _owner():
    if core.current_role() != "owner":
        return jsonify({"ok": False, "error": "owner only"}), 403
    if request.method == "POST" and not request.is_json:
        return core.bad_request("send JSON")              # CSRF: a cross-site form cannot send JSON
    return None


@core.app.route("/api/buckets")
@core.owner_required
def bucket_holders():
    """The Orders page "Buckets" tab: who holds buckets, most first, with their last delivery."""
    refused = _owner()
    return refused or jsonify({"ok": True, "holders": buckets.holders()})


@core.app.route("/api/buckets/returned", methods=["POST"])
@core.owner_required
def buckets_returned():
    refused = _owner()
    if refused:
        return refused
    body = request.get_json(silent=True) or {}
    try:
        n = int(body.get("n"))
    except (TypeError, ValueError):
        return core.bad_request("enter a whole number", "n")
    ok, msg = buckets.record_returned(str(body.get("customer", "")), n)
    return jsonify({"ok": True}) if ok else core.bad_request(msg, "n")


@core.app.route("/api/buckets/refund", methods=["POST"])
@core.owner_required
def buckets_refund():
    refused = _owner()
    if refused:
        return refused
    body = request.get_json(silent=True) or {}
    try:
        amount = round(float(body.get("amount")), 2)
    except (TypeError, ValueError):
        return core.bad_request("enter an amount", "amount")
    ok, msg = buckets.record_refund(str(body.get("customer", "")), amount)
    return jsonify({"ok": True}) if ok else core.bad_request(msg, "amount")
