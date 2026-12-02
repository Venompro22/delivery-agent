"""Owner AI: the dashboard AI box, preview/confirm of owner commands, parse, feedback and intent-model retraining."""
from __future__ import annotations

from agent import handle_message
from flask import request, jsonify, has_request_context
from intent_nn import INTENTS, DATA, MODEL_PATH, train, load_feedback
from models import OrderStatus
from optimizer import optimize_route
from order_parser import parse_message
from products import clean as clean_product
from settings import clean as clean_settings
import numpy as np
import os
import owner_ai
import re
import buckets
import customers
import shop_report
import stock
import profit
import subscriptions
import tickets
import time

import fileapp as core
import gps_agent


@core.app.route("/api/parse", methods=["POST"])
@core.owner_required
def parse_order_text():
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", "")).strip()
    if not text:
        return core.bad_request("text is required")
    if len(text) > 500:
        return core.bad_request("text is too long")
    return jsonify(parse_message(text))


@core.app.route("/api/agent", methods=["POST"])
@core.owner_required
def agent_message():
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", "")).strip()
    if not text:
        return core.bad_request("text is required")
    if len(text) > 500:
        return core.bad_request("text is too long")

    # 💬 An owner question about the numbers ("今天收入多少?") is answered from the stats
    # GPS questions ("where is Ahmed") only for the real owner: demo visitors never see real drivers
    # "report" / "今日报告": today's shop report so far (real data: the real owner only, like GPS questions)
    question = ((shop_report.answer(text) or subscriptions.answer(text) or buckets.answer(text)
                 or tickets.answer(text) or profit.answer(text) or customers.answer(text)
                 or gps_agent.answer(text)
                 if core.current_role() == "owner" else None)
                or stock.answer(text) or owner_ai.answer(text, core.stats_data, core.late_now))
    if question:
        return jsonify(question)

    # 🛠️ An owner command ("李明 已付款 微信") → preview card; nothing changes before Confirm.
    # Deliver/cancel found by phone is a pasted WeChat message: the intent card below handles it.
    if core.current_role() == "owner":
        preview = core.owner_preview(text)
        if preview and preview.get("error") and preview["kind"] in ("restock", "fee", "add_product"):
            names = [p["name"] for p in core.product_store().all(include_hidden=True)]
            lang = preview.get("lang") or owner_ai.reply_lang(text)
            return jsonify({"action": "answer", "topic": "command_error", "lang": lang,
                            "reply": owner_ai.explain_error(preview["error"], lang, names)})
        if preview and not (preview.get("error") or
                            (preview["kind"] in ("deliver", "cancel") and preview["by"] == "phone")):
            return jsonify(preview)

    orders = [{"id": o.id, "name": o.customer_name, "phone": o.phone,
               "status": o.status.value} for o in core.orders_for_request()]
    result = handle_message(text, orders)
    result["intent"], result["confidence"] = core.predict_intent(text)

    if result.get("order_id"):
        order = core.store.get(result["order_id"])
        result["name"] = order.customer_name
        if result["action"] == "reply":
            route = optimize_route(core.driver, core.orders_for_request(), core.geo)
            me = next((r for r in route if r.id == order.id), None)
            if me:
                result["reply"] = f"您好{order.customer_name}，您的订单预计 {core.fmt(me.eta_epoch)}  送达"

    # 🎨 What the AI understood (for highlighting) and how many orders the message holds
    from order_parser import parse_message as _parse, parse_many as _many
    result["entities"] = _parse(text)["entities"]
    result["many"] = len(_many(text))

    # 🧠 A regular customer? Remember who they are, where "老地方" is, and how much they usually take.
    from order_parser import find_phone, find_address
    phone = find_phone(text)
    known = customers.profile(phone, core.orders_for_request())
    if known and (result.get("intent") == "new_order" or customers.wants_usual_place(text)):
        last = known["last_order"]
        result["regular"] = {
            "name": known["name"], "count": known["count"], "phone": phone,
            "note": core.public_note(last), "lat": last.lat, "lng": last.lng,
            "usual_place": customers.wants_usual_place(text) or not find_address(text),
            "qty": customers.quantity(text) or known["usual_qty"],
        }
    return jsonify(result)


def owner_preview(text: str) -> dict | None:
    """Parse an owner command and store it for Confirm. Returns the preview card data,
    {"kind", "error"} when the command is incomplete, or None when it is not a command."""
    open_drivers = [u for u in core.users.all() if u["status"] == "approved"]
    open_orders = [o for o in core.orders_for_request() if o.status != OrderStatus.CANCELLED]
    a = (stock.parse_restock(text) or subscriptions.parse_pause(text) or tickets.parse_sell(text)
         or profit.parse_expense(text)
         or owner_ai.parse_action(text, open_orders, open_drivers))
    if not a or a.get("error"):
        return a
    order = core.store.get(a["order_id"]) if a.get("order_id") else None
    names = {}
    if order:
        names["order"] = order.customer_name + (f" ({order.phone})" if order.phone else "")
        names["old"] = f"{order.price:g}" if order.price is not None else "-"
    if a["kind"] == "assign":
        names["driver"] = (core.users.get(a["driver_id"]) or {}).get("name", "?")
    if a["kind"] == "fee":
        names["old"] = f"{core.settings_store().all()['delivery_fee']:g}"
    if a["kind"] == "ticket_sell" and a["lang"] == "zh":
        names["method"] = {"cash": "现金", "wechat": "微信", "alipay": "支付宝"}.get(a["method"], a["method"])
    if a["kind"] == "restock":
        p = core.product_store().get(a["product_id"]) or {}
        old = p.get("stock")
        names["old"] = "-" if old is None else str(old)
        names["new"] = str((old or 0) + a["qty"])
    summary = owner_ai.describe(a, **names)
    if a["kind"] == "deliver" and order is not None and buckets.returnables(order):
        zh = a["lang"] == "zh"
        if a.get("empties") is not None:
            summary += f"（收回 {a['empties']} 个空桶）" if zh else f" (+ {a['empties']} empty buckets collected)"
        else:
            summary += ("\n提示：加上“收回2个空桶”可记录回收的空桶。" if zh
                        else "\nTip: add \"2 empties\" to record the empty buckets collected.")
    return {"action": "preview", "kind": a["kind"], "lang": a["lang"], "by": a.get("by"),
            "summary": summary, "hint": owner_ai.CONFIRM_HINT[a["lang"]],
            "token": core.pending_actions().put({**a, "summary": summary})}


def run_owner_action(a: dict) -> tuple[bool, str]:
    """Carry out a confirmed action. Everything is checked again: the order may have
    changed between the preview and the Confirm press."""
    kind = a.get("kind")
    if kind == "reroute":
        return _apply_reroute(a)
    if kind == "expense_add":
        values, error, _ = profit.clean_expense(a)
        if error:
            return False, error
        profit.add_expense(values)
        return True, owner_ai.DONE.get(a.get("lang"), owner_ai.DONE["en"]) + a.get("summary", "")
    if kind == "ticket_sell":
        ok, msg = tickets.sell(str(a.get("customer", "")), str(a.get("plan_id", "")), str(a.get("method", "")))
        if not ok:
            return False, msg
        return True, owner_ai.DONE.get(a.get("lang"), owner_ai.DONE["en"]) + a.get("summary", "")
    if kind == "sub_pause":
        ok, msg = subscriptions.act(str(a.get("sub_id", "")), "pause")
        if not ok:
            return False, msg
        return True, owner_ai.DONE.get(a.get("lang"), owner_ai.DONE["en"]) + a.get("summary", "")
    if kind == "restock":
        ok, error = stock.run_restock(a)
        if not ok:
            return False, error
        return True, owner_ai.DONE.get(a.get("lang"), owner_ai.DONE["en"]) + a.get("summary", "")
    if kind == "add_product":
        fields, error, _ = clean_product(a.get("name"), a.get("price"), a.get("unit", ""))
        if error:
            return False, error
        core.product_store().create(fields["name"], fields["price"], fields["unit"])
    elif kind == "fee":
        values, error = clean_settings({"delivery_fee": a.get("fee")})
        if error:
            return False, error
        core.settings_store().update(**values)
    else:
        order = core.store.get(str(a.get("order_id", "")))
        if not order:
            return False, "order not found"
        if kind == "assign":
            u = core.users.get(str(a.get("driver_id", "")))
            if not u or u["status"] != "approved":
                return False, "unknown or not approved driver"
            order.driver_id = u["id"]
            order.route_rank = None                   # a new driver plans their own stop order
        elif kind == "reassign":                      # GPS agent suggestion, checked again now
            error = _check_reassign(order, a)
            if error:
                return False, error
            order.driver_id, order.route_rank = a["to_driver"], None
            gps_agent.ARRIVED.pop(order.id, None)
            gps_agent.LIVE_ETA.pop(order.id, None)
        elif kind == "accept":                       # a Telegram "Accept" button on a new request
            from routes.orders import accept_order
            ok, msg = accept_order(order, bool(a.get("use_tickets")))
            if not ok:
                return False, msg
        elif kind == "deliver":
            if order.status == OrderStatus.REQUESTED:
                order.status = OrderStatus.PENDING     # the owner saying "delivered" also accepts it
            if order.status != OrderStatus.PENDING:
                return False, "order is not open"
            if a.get("empties"):
                buckets.record_at_delivery(order, int(a["empties"]), None, "owner")
            core._mark_delivered(order)
        elif kind == "paid":
            if a.get("method") not in core.PAY_METHODS:
                return False, "unknown payment method"
            order.pay_method, order.paid_at = a["method"], time.time()
        elif kind == "cancel":
            if order.status == OrderStatus.DELIVERED:
                return False, "order is already delivered"
            order.status = OrderStatus.CANCELLED
        elif kind == "price":
            try:
                price = round(float(a.get("price")), 2)
            except (TypeError, ValueError):
                return False, "price must be a number"
            if not 0 <= price <= 100000:
                return False, "price is out of range"
            order.price = price
        else:
            return False, "unknown action"
        core.store.save()
        if kind == "deliver":
            core._learn_place(order)
    return True, owner_ai.DONE.get(a.get("lang"), owner_ai.DONE["en"]) + a.get("summary", "")


def _apply_reroute(a: dict) -> tuple[bool, str]:
    """GPS agent suggestion: the driver's open stops in this order. Only if they are still exactly
    the driver's open orders (one delivered or added since = refuse, the plan is stale)."""
    seq = [str(x) for x in a.get("sequence") or []]
    uid = str(a.get("driver_id", ""))
    open_ids = {o.id for o in core.store.all() if o.driver_id == uid and o.status == OrderStatus.PENDING}
    if not seq or set(seq) != open_ids or len(seq) != len(open_ids):
        return False, "the driver's open orders changed since the suggestion"
    for rank, oid in enumerate(seq, start=1):
        core.store.get(oid).route_rank = rank
    core.store.save()
    return True, owner_ai.DONE.get(a.get("lang"), owner_ai.DONE["en"]) + a.get("summary", "")


def _check_reassign(order, a: dict) -> str | None:
    """Why this move can no longer be done, or None. Never a delivered/cancelled order, never one
    the driver has in hand (at its door), never to an unknown or unapproved driver."""
    from gps_agent.skills.reassign import in_hand
    if order.status != OrderStatus.PENDING:
        return "order is not open"
    if order.driver_id != a.get("from_driver"):
        return "order was given to someone else meanwhile"
    to = core.users.get(str(a.get("to_driver", "")))
    if not to or to["status"] != "approved" or to["id"] == order.driver_id:
        return "unknown or not approved driver"
    me = core.users.get(order.driver_id) or {}
    route = optimize_route(core.driver_for(order.driver_id),
                           [o for o in core.store.all() if o.driver_id == order.driver_id], core.geo)
    if in_hand(order, route[0].id if route else None, me.get("lat"), me.get("lng")):
        return "the driver already has this order in hand"
    return None


def close_telegram(token: str, state: str, msg_id=None) -> None:
    """After an answer (from any place): the Telegram message's Confirm / Cancel buttons become one
    button that says what happened. msg_id: the pressed message, else the one run_tick stored."""
    import alerts
    chat, msg_id = os.environ.get("TELEGRAM_CHAT_ID"), msg_id or core.pending_actions().msg_id(token)
    if chat and msg_id:
        alerts.telegram_api("editMessageReplyMarkup", {
            "chat_id": chat, "message_id": msg_id,
            "reply_markup": {"inline_keyboard": [[{"text": owner_ai.ANSWERED[state], "callback_data": "done:"}]]}})


def confirm_owner_action(token: str, who: str, msg_id=None) -> tuple[bool, str]:
    """Confirm button (web or Telegram): run the stored action once, and log it.
    The token is answered first (atomic), so a second Confirm or a Cancel elsewhere changes nothing."""
    a, why = core.pending_actions().answer(token, "confirmed")
    if not a:
        if why != "unknown":
            close_telegram(token, why, msg_id)
        return False, owner_ai.ALREADY[why]
    ok, message = core.run_owner_action(a)
    if ok:
        core.audit.add("ai_action", core.client_ip() if has_request_context() else "", who, a.get("summary", "")[:200])
    else:
        core.pending_actions().mark(token, "failed")      # answered, but the road changed: never retried
    close_telegram(token, "confirmed" if ok else "failed", msg_id)
    return ok, message


def cancel_owner_action(token: str, msg_id=None) -> tuple[bool, str]:
    """Cancel button (web or Telegram): nothing changes, and the token can't be confirmed any more."""
    a, why = core.pending_actions().answer(token, "cancelled")
    if not a:
        if why != "unknown":
            close_telegram(token, why, msg_id)
        return False, owner_ai.ALREADY[why]
    close_telegram(token, "cancelled", msg_id)
    return True, owner_ai.DROPPED.get(a.get("lang"), owner_ai.DROPPED["en"])   # old "darija" tokens → English


def _answer_route(fn):
    """Owner only; JSON body only (CSRF: SameSite=Lax cookie + a cross-site form can't send JSON)."""
    if core.current_role() != "owner":
        return jsonify({"ok": False, "error": "owner only"}), 403
    if not request.is_json:
        return core.bad_request("send JSON")
    ok, message = fn(str((request.get_json(silent=True) or {}).get("token", "")))
    return jsonify({"ok": True, "reply": message}) if ok else core.bad_request(message)


@core.app.route("/api/agent/confirm", methods=["POST"])
@core.owner_required
def agent_confirm():
    return _answer_route(lambda t: core.confirm_owner_action(t, "owner"))


@core.app.route("/api/agent/cancel", methods=["POST"])
@core.owner_required
def agent_cancel():
    return _answer_route(core.cancel_owner_action)


@core.app.route("/api/feedback", methods=["POST"])
@core.owner_required
def save_feedback():
    """🎡 Data flywheel: every confirmed/corrected message becomes a training example."""
    body = request.get_json(silent=True) or {}
    text = str(body.get("text", "")).strip()
    intent = str(body.get("intent", "")).strip()
    if not text or len(text) > 500:
        return core.bad_request("text must be 1-500 characters")
    if intent not in INTENTS:
        return core.bad_request("unknown intent")
    text = re.sub(r"1[3-9]\d{9}", "", text).strip()   # 🔒 never store phone numbers
    count = core.feedback_store().add(text, intent)     # a table, so it survives deploys
    print(f"🎡 Feedback #{count}: {intent} ← {text}", flush=True)
    return jsonify({"ok": True, "count": count})


def retrain_model():
    """🧠 Re-learn the intent model from built-in DATA + every feedback example."""
    rows = core.feedback_store().all()
    examples = DATA + load_feedback(real_rows=rows)
    W, b, vocab = train(examples, verbose=False)
    np.savez(MODEL_PATH, W=W, b=b, vocab=vocab)
    real = len(load_feedback(include_synthetic=False, real_rows=rows))
    return len(examples), real, len(examples) - len(DATA) - real


# Train on start; even when skipping is asked (tests), a fresh clone has no model file yet
if os.environ.get("SKIP_AUTO_RETRAIN") != "1" or not os.path.exists(MODEL_PATH):
    try:   # on every start/deploy, include the feedback collected on this server
        _n, _fb, _syn = retrain_model()
        print(f"🧠 Intent model ready: {_n} examples ({_fb} real feedback + {_syn} synthetic)", flush=True)
    except Exception as e:
        print(f"⚠️ Could not retrain at start: {e}", flush=True)


@core.app.route("/api/retrain", methods=["POST"])
@core.owner_required
def retrain():
    total, from_feedback, synthetic = retrain_model()
    print(f"🧠 Retrained: {total} examples ({from_feedback} real feedback + {synthetic} synthetic)", flush=True)
    return jsonify({"ok": True, "examples": total, "from_feedback": from_feedback})
