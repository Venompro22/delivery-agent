"""Product stock: what is left, what open orders hold, and the owner's alerts.

- stock (products.stock) goes down when an order with catalog items becomes DELIVERED and comes back
  if it ever stops being delivered. store.STATUS_HOOKS calls on_orders_changed for every status change,
  and the stock_moves table (one row per delivered order) makes it exactly once, even across processes.
- available = stock - quantities in open (requested + pending) orders. Customers and /shop guests can
  only order up to it; the owner may go over it with a warning.
- Telegram: one alert when available falls to or below the threshold, one when it hits 0; again
  only after a restock above the threshold (products.alert_level).
- Demo orders never move real stock and never reserve it. Untracked products (stock None) never block.
"""
from __future__ import annotations

import json
import re

import db
import fileapp as core
from models import OrderStatus

OPEN = (OrderStatus.REQUESTED, OrderStatus.PENDING)
MOVES = "CREATE TABLE IF NOT EXISTS stock_moves (order_id TEXT PRIMARY KEY, at REAL NOT NULL)"


def _demo(order) -> bool:
    return (order.note or "").startswith(core.DEMO_TAG)


def lines(order) -> dict:
    """{product id: qty} of an order's catalog items ({} for typed-in orders)."""
    try:
        items = json.loads(order.items or "[]")
    except ValueError:
        return {}
    out = {}
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and it.get("id"):
            out[str(it["id"])] = out.get(str(it["id"]), 0) + int(it.get("qty") or 0)
    return out


def reserved() -> dict:
    """{product id: qty} held by open, real (non-demo) orders."""
    out = {}
    for o in core.store.all():
        if o.status in OPEN and not _demo(o):
            for pid, n in lines(o).items():
                out[pid] = out.get(pid, 0) + n
    return out


def with_available(products: list) -> list:
    """The products with "reserved" and "available" added (available None = not tracked)."""
    held = reserved()
    return [{**p, "reserved": held.get(p["id"], 0),
             "available": None if p.get("stock") is None else p["stock"] - held.get(p["id"], 0)} for p in products]


def shortages(items: list) -> list:
    """[(name, available)] for each cart line asking more than a tracked product has available."""
    by_id = {p["id"]: p for p in with_available(core.product_store().all(include_hidden=True))}
    out = []
    for it in items:
        p = by_id.get(it["id"])
        if p and p["available"] is not None and it["qty"] > p["available"]:
            out.append((p["name"], max(0, p["available"])))
    return out


def short_message(short: list) -> str:
    """"Sold out / 已售罄: Water" or "Only 2 left / 只剩 2 件: Water" for every short line."""
    parts = [(f"Sold out / 已售罄: {name}" if n <= 0 else f"Only {n} left / 只剩 {n} 件: {name}") for name, n in short]
    return "; ".join(parts)


# ---------- deliveries move stock (store.STATUS_HOOKS) ----------

def on_orders_changed(changes: list) -> None:
    """Delivered → stock down once; delivered → anything else → stock back. For each order the ledger
    row (stock_moves), the stock and its stock_log row commit in ONE transaction: never one without
    the other. Then the alerts."""
    import time
    touched = False
    done = OrderStatus.DELIVERED.value
    con = db.connect(core.product_store().path)
    try:
        con.execute(MOVES)
        con.commit()
        for order, old, new in changes:
            items = lines(order)
            if not items or _demo(order):
                continue
            touched = True
            with con:
                if new == done and old != done:
                    if con.execute("INSERT OR IGNORE INTO stock_moves (order_id, at) VALUES (?, ?)",
                                   (order.id, time.time())).rowcount == 1:       # first time: count it
                        core.product_store().move_stock({pid: -n for pid, n in items.items()}, "delivered",
                                                        "system", order.id, con)
                elif old == done and new != done:
                    if con.execute("DELETE FROM stock_moves WHERE order_id = ?", (order.id,)).rowcount == 1:
                        core.product_store().move_stock(items, "undelivered", "system", order.id, con)
    finally:
        con.close()
    if touched:                                    # new / cancelled / delivered orders change "available"
        check_alerts()


# ---------- alerts ----------

def notify(text: str) -> None:
    """Telegram to the owner, in the background (nobody waits for it)."""
    import threading
    import alerts
    threading.Thread(target=alerts._telegram, args=(text,), daemon=True).start()


def check_alerts() -> None:
    """Send what is due: low (available <= threshold) and sold out (available <= 0), each once."""
    for p in with_available(core.product_store().all()):
        if p["available"] is None:
            continue
        level = 2 if p["available"] <= 0 else 1 if p["available"] <= p["low_at"] else 0
        if level == 0:
            if p["alert_level"]:
                core.product_store().reset_alert(p["id"])
        elif level > p["alert_level"] and core.product_store().raise_alert(p["id"], level):
            notify(f"🔴 Sold out: {p['name']}\n已售罄：{p['name']}" if level == 2 else
                   f"⚠️ Low stock: {p['name']}, {p['available']} left (alert at {p['low_at']})\n"
                   f"库存不足：{p['name']}，可售 {p['available']} 件（提醒线 {p['low_at']}）")


def low_stock() -> list:
    """The stats card: tracked, visible products at or below their threshold, emptiest first."""
    low = [p for p in with_available(core.product_store().all())
           if p["available"] is not None and p["available"] <= p["low_at"]]
    return [{"name": p["name"], "unit": p["unit"], "available": p["available"], "low_at": p["low_at"]}
            for p in sorted(low, key=lambda p: p["available"])]


# ---------- owner AI / Telegram: "how much water is left?" and "restock water 20" ----------

RESTOCK = r"restock|re-stock|add stock|补货|进货|补库存|加库存"
HISTORY = r"stock history|stock log|库存记录|库存历史|库存明细"
LABELS = {"delivered": ("Delivered", "送达"), "undelivered": ("Delivery undone", "取消送达"),
          "restock": ("Restock", "补货"), "adjust": ("Adjusted", "调整"), "set": ("Set in Edit", "编辑设定"),
          "created": ("Created", "新建"), "ai_restock": ("Restock (AI)", "补货（AI）")}


def history_line(row: dict, lang: str) -> str:
    """"12-01 14:03  -2 → 28  Delivered (order ab12cd34)" in English or Chinese."""
    import time
    when = time.strftime("%m-%d %H:%M", time.localtime(row["created_at"]))
    en, zh = LABELS.get(row["reason"], (row["reason"], row["reason"]))
    after = "-" if row["stock_after"] is None else row["stock_after"]
    ref = (f"（订单 {row['ref']}）" if lang == "zh" else f" (order {row['ref']})") if row["ref"] else ""
    return f"{when}  {row['delta']:+d} → {after}  {zh if lang == 'zh' else en}{ref}"
STOCK_Q = r"库存|还剩|剩多少|剩下多少|\bstock\b|\bleft\b|inventory|how many .* (?:have|left)"


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def _product_in(text: str, products: list):
    """The product named in the text (longest name wins), or None."""
    lowered = text.lower()
    hits = [p for p in products if p["name"] and p["name"].lower() in lowered]
    return max(hits, key=lambda p: len(p["name"]), default=None)


def answer(text: str) -> dict | None:
    """Stock question → {"action": "answer", "topic": "stock", "lang", "reply"}, else None."""
    import owner_ai
    lang = owner_ai.reply_lang(text)
    if _has(HISTORY, text):
        p = _product_in(text, core.product_store().all(include_hidden=True))
        if not p:
            reply = {"zh": "哪个商品？例如：桶装水 库存记录",
                     "en": "Which product? For example: stock history Water"}[lang]
        else:
            rows = core.product_store().history(p["id"], 10)
            reply = "\n".join([f"{p['name']}:"] + [history_line(r, lang) for r in rows]) if rows else \
                {"zh": f"{p['name']}：还没有库存记录。", "en": f"{p['name']}: no stock changes yet."}[lang]
        return {"action": "answer", "topic": "stock_history", "lang": lang, "reply": reply}
    if _has(RESTOCK, text) or not _has(STOCK_Q, text):
        return None
    products = with_available(core.product_store().all())
    one = _product_in(text, products)
    rows = [one] if one else [p for p in products if p["available"] is not None]
    if not rows:
        reply = {"zh": "还没有记录库存的商品。在商品页面给商品填上库存。",
                 "en": "No product has a stock yet. Set one on the Products page."}[lang]
        return {"action": "answer", "topic": "stock", "lang": lang, "reply": reply}
    out = []
    for p in rows:
        if p["available"] is None:
            out.append(f"{p['name']}：不记录库存" if lang == "zh" else f"{p['name']}: stock not tracked")
        elif lang == "zh":
            out.append(f"{p['name']}：库存 {p['stock']}，已预订 {p['reserved']}，可售 {p['available']}")
        else:
            out.append(f"{p['name']}: {p['stock']} in stock, {p['reserved']} reserved, {p['available']} available")
    return {"action": "answer", "topic": "stock", "lang": lang, "reply": "\n".join(out)}


def parse_restock(text: str) -> dict | None:
    """"restock water 20" / "水 补货 20" → {"kind": "restock", "product_id", "qty", "name", "lang"},
    {"kind": "restock", "error"} when the product or the amount is missing, None when not a restock."""
    import owner_ai
    if not _has(RESTOCK, text):
        return None
    lang = owner_ai.reply_lang(text)
    p = _product_in(text, core.product_store().all(include_hidden=True))
    if not p:
        return {"kind": "restock", "lang": lang, "error": "product not found"}
    nums = re.findall(r"\d+", text.replace(p["name"], " "))
    if not nums or not 0 < int(nums[-1]) <= 100000:
        return {"kind": "restock", "lang": lang, "error": "no amount"}
    return {"kind": "restock", "product_id": p["id"], "name": p["name"], "qty": int(nums[-1]), "lang": lang}


def run_restock(a: dict) -> tuple[bool, str | None]:
    """Confirmed restock: checked again (the product may have changed since the preview)."""
    p = core.product_store().get(str(a.get("product_id", "")))
    if not p:
        return False, "product not found"
    # One atomic UPDATE (COALESCE: an untracked product starts tracking from 0), logged with it
    core.product_store().move_stock({p["id"]: int(a.get("qty", 0))}, "ai_restock", "owner", start_tracking=True)
    check_alerts()
    return True, None
