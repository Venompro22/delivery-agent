"""Prepaid water tickets (水票): customers pay ahead for a bundle; each delivery uses tickets instead of cash.

- ticket_plans: what the owner sells (name, product, number of tickets, price, active).
- ticket_log: the ledger per customer (account id, else phone) and product: +n bought (with the amount
  paid: that is the revenue, counted on the day of the sale), -n used by a delivery, +n back when a
  delivery is undone. Balance = sum of delta.
- A delivered order with that product uses one ticket per unit, as many as the customer has: the order's
  price drops by those units (they were paid with the bundle, so delivered-order revenue never counts
  them twice) and, when nothing is left to pay, the order is paid "tickets". Exactly once per delivery:
  a partial unique index on (order_id, product_id) for "use" rows. An undone delivery turns its "use"
  row into "use_undone" and writes "+n back", so a later delivery can use tickets again.
- The owner gets a Telegram note when a customer drops to 1 ticket. Demo orders never write the ledger.
"""
from __future__ import annotations

import json
import re
import secrets
import time

import db
import fileapp as core
from models import OrderStatus

PLANS = """
CREATE TABLE IF NOT EXISTS ticket_plans (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    product_id TEXT NOT NULL,
    tickets    INTEGER NOT NULL,
    price      REAL NOT NULL,
    active     INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL
)
"""
LOG = """
CREATE TABLE IF NOT EXISTS ticket_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    customer   TEXT NOT NULL,
    product_id TEXT NOT NULL,
    delta      INTEGER NOT NULL,
    amount     REAL NOT NULL DEFAULT 0,
    method     TEXT NOT NULL DEFAULT '',
    order_id   TEXT,
    kind       TEXT NOT NULL,
    who        TEXT NOT NULL,
    created_at REAL NOT NULL
)
"""
# One "use" per delivery and product (works on SQLite and Postgres: both have partial indexes)
ONCE = "CREATE UNIQUE INDEX IF NOT EXISTS ticket_log_use ON ticket_log (order_id, product_id) WHERE kind = 'use'"
BY_CUSTOMER = "CREATE INDEX IF NOT EXISTS ticket_log_customer ON ticket_log (customer, product_id)"
KINDS = ("buy", "use", "use_undone", "back")
METHODS = ("cash", "wechat", "alipay")
PLAN_COLS = ("id", "name", "product_id", "tickets", "price", "active", "created_at")

_ready = set()


def _con():
    path = core.store.path
    if path not in _ready:
        db.ensure_tables(path, PLANS, LOG, ONCE, BY_CUSTOMER)
        _ready.add(path)
    return db.connect(path)


def _demo(order) -> bool:
    return (order.note or "").startswith(core.DEMO_TAG)


def customer_key(order) -> str | None:
    """The account the order belongs to, else the account of its phone, else the phone itself
    (a sale typed in by the owner goes to the account of that phone too: key_for_phone)."""
    return core.users.order_owner(order.id) or (key_for_phone(order.phone) if order.phone else None)


def may_use(order) -> bool:
    """Tickets are used on their own only for a logged-in customer's order or one the owner made. A guest
    order (matched by phone only: anyone can type a phone) needs the owner's "Yes" at Accept (tickets_ok)."""
    return bool(core.users.order_owner(order.id) or order.tickets_ok)


def offer(order) -> dict:
    """For the owner's Accept question on a guest request: {"have": tickets that number holds for the
    order's products, "uses": how many this order would use}. Zero for account orders (automatic)."""
    if core.users.order_owner(order.id) or not order.phone or _demo(order):
        return {"have": 0, "uses": 0}
    have = balance(key_for_phone(order.phone))
    units = _unit_prices(order)
    return {"have": sum(have.get(pid, 0) for pid in units),
            "uses": sum(min(n, have.get(pid, 0)) for pid, (n, _) in units.items())}


def key_for_phone(phone: str) -> str:
    """A sale typed in by the owner: the customer's account when that phone has one, else the phone."""
    u = core.users.by_phone(phone)
    return u["id"] if u and u.get("role") == "customer" else phone


# ---------- plans ----------

def plans(active_only: bool = False) -> list[dict]:
    con = _con()
    try:
        rows = con.execute(f"SELECT {', '.join(PLAN_COLS)} FROM ticket_plans "
                           + ("WHERE active = 1 " if active_only else "") + "ORDER BY created_at").fetchall()
    finally:
        con.close()
    names = {p["id"]: p for p in core.product_store().all(include_hidden=True)}
    return [{**dict(zip(PLAN_COLS, r, strict=False)), "active": bool(r[5]),
             "product": (names.get(r[2]) or {}).get("name", "?")} for r in rows]


def plan(plan_id: str) -> dict | None:
    return next((p for p in plans() if p["id"] == plan_id), None)


def clean_plan(body: dict) -> tuple[dict | None, str | None, str | None]:
    """(values, error, field) for a new plan."""
    import owner_ai
    name = str(body.get("name", "")).strip()
    if not 1 <= len(name) <= 40:
        return None, "name must be 1-40 characters", "name"
    if owner_ai.arabic_field(name=name):
        return None, owner_ai.NO_ARABIC, "name"
    if not core.product_store().get(str(body.get("product_id", ""))):
        return None, "choose a product", "product_id"
    try:
        n, price = int(body.get("tickets")), round(float(body.get("price")), 2)
    except (TypeError, ValueError):
        return None, "tickets and price must be numbers", "tickets"
    if not 1 <= n <= 1000:
        return None, "tickets must be 1-1000", "tickets"
    if not 0 <= price <= 100000:
        return None, "price is out of range", "price"
    return {"name": name, "product_id": str(body["product_id"]), "tickets": n, "price": price}, None, None


def create_plan(values: dict) -> dict:
    pid = secrets.token_hex(5)
    con = _con()
    try:
        con.execute("INSERT INTO ticket_plans (id, name, product_id, tickets, price, active, created_at) "
                    "VALUES (?, ?, ?, ?, ?, 1, ?)", (pid, values["name"], values["product_id"], values["tickets"],
                                                     values["price"], time.time()))
        con.commit()
    finally:
        con.close()
    return plan(pid)


def set_plan_active(plan_id: str, active: bool) -> dict | None:
    con = _con()
    try:
        con.execute("UPDATE ticket_plans SET active = ? WHERE id = ?", (1 if active else 0, plan_id))
        con.commit()
    finally:
        con.close()
    return plan(plan_id)


# ---------- the ledger ----------

def _add(con, customer, product_id, kind, who, delta, amount=0.0, method="", order_id=None) -> bool:
    assert kind in KINDS, kind
    return con.execute("INSERT OR IGNORE INTO ticket_log (customer, product_id, delta, amount, method, order_id, "
                       "kind, who, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (customer, product_id, int(delta), float(amount), method, order_id, kind, who,
                        time.time())).rowcount == 1


def balance(customer: str) -> dict:
    """{product id: tickets left} (only products with tickets left)."""
    con = _con()
    try:
        rows = con.execute("SELECT product_id, SUM(delta) FROM ticket_log WHERE customer = ? GROUP BY product_id",
                           (customer,)).fetchall()
    finally:
        con.close()
    return {pid: int(n) for pid, n in rows if (n or 0) > 0}


def balance_view(customer: str) -> list[dict]:
    """[{"product", "left"}] for the customer screens."""
    names = {p["id"]: p["name"] for p in core.product_store().all(include_hidden=True)}
    return [{"product_id": pid, "product": names.get(pid, "?"), "left": n} for pid, n in balance(customer).items()]


def sell(customer: str, plan_id: str, method: str, who: str = "owner") -> tuple[bool, str]:
    """The owner records a sale: +tickets, and the money is that day's ticket-sales revenue."""
    p = plan(plan_id)
    if not p or not p["active"]:
        return False, "choose an active ticket plan"
    if method not in METHODS:
        return False, "unknown payment method"
    if not customer:
        return False, "customer phone is required"
    con = _con()
    try:
        with con:
            _add(con, customer, p["product_id"], "buy", who, p["tickets"], amount=p["price"], method=method)
    finally:
        con.close()
    return True, "ok"


def _unit_prices(order) -> dict:
    """{product id: (units, unit price)} of the order's catalog items."""
    try:
        items = json.loads(order.items or "[]")
    except ValueError:
        return {}
    out = {}
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and it.get("id"):
            n = int(it.get("qty") or 0) + out.get(str(it["id"]), (0, 0))[0]
            out[str(it["id"])] = (n, float(it.get("price") or 0))
    return out


def preview(customer: str | None, items: list) -> int:
    """How many tickets an order with these cart lines would use now (checkout's "uses N tickets")."""
    if not customer:
        return 0
    have = balance(customer)
    return sum(min(int(it["qty"]), have.get(it["id"], 0)) for it in items)


# ---------- deliveries (store.STATUS_HOOKS) ----------

def on_orders_changed(changes: list) -> None:
    """Delivered → use tickets (once) and lower the price; delivered → anything else → tickets back."""
    done = OrderStatus.DELIVERED.value
    for order, old, new in changes:
        if _demo(order) or (new == done) == (old == done):
            continue
        if new == done:
            _use(order)
        else:
            _give_back(order)


def _use(order) -> None:
    if order.paid_at is not None or not may_use(order):
        return                                       # paid another way, or a guest order without the owner's Yes
    key = customer_key(order)
    have = balance(key) if key else {}
    lines = {pid: v for pid, v in _unit_prices(order).items() if have.get(pid)}
    if not lines:
        return
    used, covered, low = 0, 0.0, []
    con = _con()
    try:
        with con:
            for pid, (units, unit_price) in lines.items():
                n = min(units, have[pid])
                if _add(con, key, pid, "use", "system", -n, order_id=order.id):   # first time for this delivery
                    used += n
                    covered += n * unit_price
                    if have[pid] - n == 1:
                        low.append(pid)
    finally:
        con.close()
    if not used:
        return
    order.tickets = used
    order.price = round(max(0.0, (order.price or 0) - covered), 2)
    if order.price == 0:
        order.pay_method, order.paid_at = "tickets", time.time()
    _save(order)
    for pid in low:
        _note_low(key, pid)


def _give_back(order) -> None:
    key = customer_key(order)
    if not key:
        return
    prices = _unit_prices(order)
    back, restored = 0, 0.0
    con = _con()
    try:
        with con:
            rows = con.execute("SELECT id, product_id, delta FROM ticket_log WHERE order_id = ? AND kind = 'use'",
                               (order.id,)).fetchall()
            for row_id, pid, delta in rows:
                if con.execute("UPDATE ticket_log SET kind = 'use_undone' WHERE id = ? AND kind = 'use'",
                               (row_id,)).rowcount == 1:         # atomic: one undo per use
                    _add(con, key, pid, "back", "system", -delta, order_id=order.id)
                    back += -delta
                    restored += -delta * prices.get(pid, (0, 0))[1]
    finally:
        con.close()
    if not back:
        return
    order.tickets = 0
    order.price = round((order.price or 0) + restored, 2)
    if order.pay_method == "tickets":
        order.pay_method, order.paid_at = "", None
    _save(order)


def _save(order) -> None:
    """The order's new price / payment, written by the store that holds it (re-entrant lock)."""
    if core.store.get(order.id) is order:
        core.store.save()


def _note_low(key: str, pid: str) -> None:
    import buckets
    name = buckets.who_is(key)["name"]
    product = (core.product_store().get(pid) or {}).get("name", "")
    notify(f"🎫 {name} has 1 water ticket left ({product}): offer a new pack\n"
           f"🎫 {name} 只剩 1 张水票（{product}），可以推荐再买一套")


def notify(text: str) -> None:
    """Telegram to the owner, in the background (customers cannot be reached on Telegram)."""
    import threading
    import alerts
    threading.Thread(target=alerts._telegram, args=(text,), daemon=True).start()


# ---------- the owner ----------

def holders() -> list[dict]:
    """Customers holding tickets, most first."""
    import buckets
    con = _con()
    try:
        rows = con.execute("SELECT customer, product_id, SUM(delta), MAX(CASE WHEN kind = 'buy' THEN created_at END) "
                           "FROM ticket_log GROUP BY customer, product_id").fetchall()
    finally:
        con.close()
    names = {p["id"]: p["name"] for p in core.product_store().all(include_hidden=True)}
    out = [{"key": k, **buckets.who_is(k), "product_id": pid, "product": names.get(pid, "?"), "left": int(n or 0),
            "last_bought": last} for k, pid, n, last in rows if (n or 0) > 0]
    return sorted(out, key=lambda r: -r["left"])


def sales(start: float, end: float) -> dict:
    """Tickets sold (count, money) and used in [start, end], and everything customers still hold."""
    con = _con()
    try:
        sold_n, money = con.execute("SELECT COALESCE(SUM(delta), 0), COALESCE(SUM(amount), 0) FROM ticket_log "
                                    "WHERE kind = 'buy' AND created_at >= ? AND created_at <= ?",
                                    (start, end)).fetchone()
        used = con.execute("SELECT COALESCE(SUM(-delta), 0) FROM ticket_log WHERE kind = 'use' "
                           "AND created_at >= ? AND created_at <= ?", (start, end)).fetchone()[0]
        held = con.execute("SELECT COALESCE(SUM(delta), 0) FROM ticket_log").fetchone()[0]
    finally:
        con.close()
    return {"sold": int(sold_n), "money": round(float(money), 2), "used": int(used), "held": int(held)}


# ---------- owner AI / Telegram ----------

WHO_HAS = r"who has (?:water )?tickets|谁有水票|谁还有水票"
ONE_EN = r"^\s*tickets?\s+(?:of\s+|for\s+)?(.+?)\s*[?？]?\s*$"
ONE_ZH = r"^\s*(.+?)\s*(?:的)?\s*水票\s*[?？]?\s*$"
SELL_EN = r"^\s*sell\s+(\d+)\s+(?:water\s+)?tickets?\s+to\s+(.+?)(?:\s+(cash|wechat|alipay))?\s*$"
SELL_ZH = r"^\s*卖给\s*(.+?)\s*(\d+)\s*张\s*水票\s*(现金|微信|支付宝)?\s*$"
ZH_METHODS = {"现金": "cash", "微信": "wechat", "支付宝": "alipay"}


def _find_customer(name: str) -> dict | None:
    """{key, name} for a customer named like this (an account, or the latest order with that name)."""
    want = name.strip().lower()
    for u in core.users.all():
        if u.get("role") == "customer" and u["name"].lower() == want:
            return {"key": u["id"], "name": u["name"]}
    named = [o for o in core.store.all() if o.customer_name.lower() == want and o.phone
             and not _demo(o)]
    latest = max(named, key=lambda o: o.created_at or 0, default=None)
    return {"key": customer_key(latest), "name": latest.customer_name} if latest else None


def answer(text: str) -> dict | None:
    import owner_ai
    lang = owner_ai.reply_lang(text)
    if re.search(WHO_HAS, text, re.I):
        rows = holders()
        reply = "\n".join((f"• {r['name']}：{r['left']} 张（{r['product']}）" if lang == "zh" else
                           f"• {r['name']}: {r['left']} tickets ({r['product']})") for r in rows[:20]) or \
            {"zh": "现在没有人有水票。", "en": "Nobody holds tickets right now."}[lang]
        return {"action": "answer", "topic": "tickets", "lang": lang, "reply": reply}
    if re.match(SELL_EN, text, re.I) or re.match(SELL_ZH, text):
        return None                                   # a sale: the Confirm card handles it
    m = re.match(ONE_ZH, text) or re.match(ONE_EN, text, re.I)
    if not m:
        return None
    c = _find_customer(m.group(1))
    if not c:
        return None                                   # not a customer name: not this question
    view = balance_view(c["key"])
    if not view:
        reply = {"zh": f"{c['name']} 没有水票。", "en": f"{c['name']} has no tickets."}[lang]
    else:
        reply = "\n".join((f"{c['name']}：水票 {v['left']} 张（{v['product']}）" if lang == "zh" else
                           f"{c['name']}: {v['left']} tickets left ({v['product']})") for v in view)
    return {"action": "answer", "topic": "tickets", "lang": lang, "reply": reply}


def parse_sell(text: str) -> dict | None:
    """"sell 10 tickets to Li wechat" / "卖给李明 10张水票 微信" → a Confirm card's action, or None."""
    import owner_ai
    m = re.match(SELL_EN, text, re.I)
    if m:
        n, who, method = int(m.group(1)), m.group(2), (m.group(3) or "cash").lower()
    else:
        m = re.match(SELL_ZH, text)
        if not m:
            return None
        who, n, method = m.group(1), int(m.group(2)), ZH_METHODS.get(m.group(3) or "现金", "cash")
    lang = owner_ai.reply_lang(text)
    c = _find_customer(who)
    if not c:
        return {"kind": "ticket_sell", "lang": lang, "error": "customer not found"}
    p = next((p for p in plans(active_only=True) if p["tickets"] == n), None)
    if not p:
        return {"kind": "ticket_sell", "lang": lang, "error": f"no active plan with {n} tickets"}
    return {"kind": "ticket_sell", "customer": c["key"], "name": c["name"], "plan_id": p["id"], "qty": n,
            "plan": p["name"], "price": p["price"], "method": method, "lang": lang}
