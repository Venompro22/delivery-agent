"""Water tickets (水票): plans and sales (owner), balances for customers and guests (signed link only)."""
from __future__ import annotations

import hmac

from flask import jsonify, request, session

import fileapp as core
import tickets


def _owner():
    if core.current_role() != "owner":
        return jsonify({"ok": False, "error": "owner only"}), 403
    if request.method in ("POST", "PUT") and not request.is_json:
        return core.bad_request("send JSON")              # CSRF: a cross-site form cannot send JSON
    return None


# ---------- plans (products page) ----------

@core.app.route("/api/ticket-plans")
@core.owner_required
def ticket_plans():
    refused = _owner()
    return refused or jsonify({"ok": True, "plans": tickets.plans()})


@core.app.route("/api/ticket-plans", methods=["POST"])
@core.owner_required
def ticket_plan_create():
    refused = _owner()
    if refused:
        return refused
    values, error, field = tickets.clean_plan(request.get_json(silent=True) or {})
    if error:
        return core.bad_request(error, field)
    return jsonify({"ok": True, "plan": tickets.create_plan(values)})


@core.app.route("/api/ticket-plans/<plan_id>", methods=["PUT"])
@core.owner_required
def ticket_plan_active(plan_id):
    refused = _owner()
    if refused:
        return refused
    active = (request.get_json(silent=True) or {}).get("active")
    if not isinstance(active, bool):
        return core.bad_request("active must be true or false", "active")
    p = tickets.set_plan_active(plan_id, active)
    return jsonify({"ok": True, "plan": p}) if p else (jsonify({"ok": False}), 404)


# ---------- sales and holders (Orders page "Tickets" tab) ----------

@core.app.route("/api/tickets")
@core.owner_required
def ticket_holders():
    refused = _owner()
    return refused or jsonify({"ok": True, "holders": tickets.holders(), "plans": tickets.plans(active_only=True)})


@core.app.route("/api/tickets/sell", methods=["POST"])
@core.owner_required
def ticket_sell():
    """"Sell tickets": customer phone (their account when they have one), plan, payment method."""
    refused = _owner()
    if refused:
        return refused
    from users import PHONE_RE
    body = request.get_json(silent=True) or {}
    phone = str(body.get("phone", "")).strip()
    if not PHONE_RE.fullmatch(phone):
        return core.bad_request("enter the customer's 11-digit mobile number", "phone")
    ok, msg = tickets.sell(tickets.key_for_phone(phone), str(body.get("plan_id", "")), str(body.get("method", "")))
    return jsonify({"ok": True}) if ok else core.bad_request(msg, "plan_id")


# ---------- customers ----------

@core.app.route("/api/me/tickets")
@core.login_required
def my_tickets():
    """"水票: 7 left (桶装水)" on /me; checkout counts "uses N tickets" from it."""
    if core.current_role() != "customer":
        return jsonify({"ok": False, "error": "customers only"}), 403
    return jsonify({"ok": True, "tickets": tickets.balance_view(session["uid"])})


@core.app.route("/api/track/<order_id>/tickets")
def track_tickets(order_id):
    """The tracking page: how many tickets THIS order used. Never the phone number's balance (anyone can
    order with someone else's phone); the balance is for the logged-in account (/me) and the owner."""
    given = request.args.get("k", "").encode()
    order = core.store.get(order_id)
    if not order or not hmac.compare_digest(given, core.track_key(order_id).encode()):
        return jsonify({"ok": False, "error": "not found"}), 404
    return jsonify({"ok": True, "used": order.tickets})
