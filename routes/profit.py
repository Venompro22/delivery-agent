"""Profit and expenses on the Stats page. Owner only (never the demo viewer)."""
from __future__ import annotations

from flask import jsonify, request

import fileapp as core
import profit


def _owner():
    if core.current_role() != "owner":
        return jsonify({"ok": False, "error": "owner only"}), 403
    if request.method == "POST" and not request.is_json:
        return core.bad_request("send JSON")              # CSRF: a cross-site form cannot send JSON
    return None


@core.app.route("/api/profit")
@core.owner_required
def profit_summary():
    refused = _owner()
    return refused or jsonify({"ok": True, **profit.summary()})


@core.app.route("/api/expenses")
@core.owner_required
def expenses_this_month():
    refused = _owner()
    if refused:
        return refused
    import time
    start, end = profit.windows(time.time())["month"]
    rows = profit.expenses(profit.day_of(start), profit.day_of(end))
    return jsonify({"ok": True, "expenses": rows, "total": round(sum(r["amount"] for r in rows), 2),
                    "categories": list(profit.CATEGORIES)})


@core.app.route("/api/expenses", methods=["POST"])
@core.owner_required
def expense_add():
    refused = _owner()
    if refused:
        return refused
    values, error, field = profit.clean_expense(request.get_json(silent=True) or {})
    if error:
        return core.bad_request(error, field)
    profit.add_expense(values)
    return jsonify({"ok": True})


@core.app.route("/api/expenses/<int:expense_id>", methods=["DELETE"])
@core.owner_required
def expense_delete(expense_id):
    refused = _owner()
    if refused:
        return refused
    return jsonify({"ok": True}) if profit.delete_expense(expense_id) else (jsonify({"ok": False}), 404)
