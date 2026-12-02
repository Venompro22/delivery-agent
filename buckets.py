"""Returnable containers (empty water buckets, 押桶): who holds how many, and the deposits paid.

bucket_log is a ledger: +n out with a delivery, -n empties collected or returned, deposit +paid / -refunded.
A customer's balance is the sum of their rows. The customer key is their account id when the order belongs
to an account, else the phone number (a guest).
- A delivery writes its "out" rows from the store's status hook (store.STATUS_HOOKS), like stock. A unique
  index on (order_id, kind, product_id) makes each delivery count exactly once, even across processes; an
  un-delivered order loses its "out" rows.
- The deliver button sends how many empties came back (and a first deposit); those rows are written just
  before the order turns delivered, so the alert below sees the real balance.
- Telegram alert when a customer holds more than the bucket_alert setting after a delivery, once until
  they are back at or under it (bucket_alerts row).
- Demo orders never write the ledger.
"""
from __future__ import annotations

import json
import re
import time

import db
import fileapp as core
from models import OrderStatus

LOG = """
CREATE TABLE IF NOT EXISTS bucket_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    customer   TEXT NOT NULL,
    product_id TEXT NOT NULL DEFAULT '',
    delta      INTEGER NOT NULL DEFAULT 0,
    deposit    REAL NOT NULL DEFAULT 0,
    order_id   TEXT,
    kind       TEXT NOT NULL,
    who        TEXT NOT NULL,
    created_at REAL NOT NULL
)
"""
# One row per delivery, kind and product: a second write of the same delivery is ignored (NULL order ids,
# the owner's "returned" / "refunded" rows, are never unique-checked)
ONCE = "CREATE UNIQUE INDEX IF NOT EXISTS bucket_log_once ON bucket_log (order_id, kind, product_id)"
BY_CUSTOMER = "CREATE INDEX IF NOT EXISTS bucket_log_customer ON bucket_log (customer)"
ALERTS = "CREATE TABLE IF NOT EXISTS bucket_alerts (customer TEXT PRIMARY KEY, at REAL NOT NULL)"
KINDS = ("out", "back", "deposit", "returned", "refund")
MAX_EMPTIES = 50

_ready = set()


def _con():
    path = core.store.path
    if path not in _ready:
        db.ensure_tables(path, LOG, ONCE, BY_CUSTOMER, ALERTS)
        _ready.add(path)
    return db.connect(path)


def _demo(order) -> bool:
    return (order.note or "").startswith(core.DEMO_TAG)


def customer_key(order) -> str | None:
    """The account the order belongs to, else its phone; None when there is neither."""
    return core.users.order_owner(order.id) or order.phone or None


def returnables(order) -> dict:
    """{product id: qty} of the order's returnable catalog items."""
    try:
        items = json.loads(order.items or "[]")
    except ValueError:
        return {}
    flags = {p["id"]: p for p in core.product_store().all(include_hidden=True)}
    out = {}
    for it in items if isinstance(items, list) else []:
        p = flags.get(str(it.get("id"))) if isinstance(it, dict) else None
        if p and p["returnable"]:
            out[p["id"]] = out.get(p["id"], 0) + int(it.get("qty") or 0)
    return {k: v for k, v in out.items() if v > 0}


def _add(con, customer, kind, who, delta=0, deposit=0.0, order_id=None, product_id="") -> bool:
    """One ledger row inside the caller's transaction. False when this delivery already wrote it."""
    assert kind in KINDS, kind
    return con.execute("INSERT OR IGNORE INTO bucket_log (customer, product_id, delta, deposit, order_id, kind, "
                       "who, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (customer, product_id, int(delta), float(deposit), order_id, kind, who,
                        time.time())).rowcount == 1


def balance(customer: str) -> dict:
    """{"held": buckets they have, "deposit": yuan of deposit we keep for them}."""
    con = _con()
    try:
        r = con.execute("SELECT COALESCE(SUM(delta), 0), COALESCE(SUM(deposit), 0) FROM bucket_log "
                        "WHERE customer = ?", (customer,)).fetchone()
    finally:
        con.close()
    return {"held": int(r[0]), "deposit": round(float(r[1]), 2)}


def of_order(order_id: str) -> dict:
    """{"delivered", "collected"} buckets on one order (its own ledger rows only)."""
    con = _con()
    try:
        out_n, back_n = con.execute(
            "SELECT COALESCE(SUM(CASE WHEN kind = 'out' THEN delta END), 0), "
            "COALESCE(SUM(CASE WHEN kind = 'back' THEN -delta END), 0) FROM bucket_log WHERE order_id = ?",
            (order_id,)).fetchone()
    finally:
        con.close()
    return {"delivered": int(out_n), "collected": int(back_n)}


def has_history(customer: str) -> bool:
    con = _con()
    try:
        return con.execute("SELECT 1 FROM bucket_log WHERE customer = ? LIMIT 1", (customer,)).fetchone() is not None
    finally:
        con.close()


# ---------- deliveries (store.STATUS_HOOKS) ----------

def on_orders_changed(changes: list) -> None:
    """Delivered → +qty out (once per delivery); delivered → anything else → those rows removed."""
    done = OrderStatus.DELIVERED.value
    touched = set()
    for order, old, new in changes:
        if _demo(order) or (new == done) == (old == done):
            continue
        items = returnables(order)
        key = customer_key(order) if items else None
        if not key:
            continue
        con = _con()
        try:
            with con:
                if new == done:
                    for pid, n in items.items():
                        _add(con, key, "out", "system", delta=n, order_id=order.id, product_id=pid)
                else:
                    con.execute("DELETE FROM bucket_log WHERE order_id = ? AND kind = 'out'", (order.id,))
        finally:
            con.close()
        touched.add(key)
    for key in touched:
        check_alert(key)


def record_at_delivery(order, empties: int, deposit: float | None, who: str) -> None:
    """The deliver button's answers: empties collected (-n) and a first deposit, once per delivery."""
    items = returnables(order)
    key = customer_key(order) if items else None
    if not key or _demo(order):
        return
    first = next(iter(items))                                  # empties are counted on the order's bucket product
    con = _con()
    try:
        with con:
            if empties:
                _add(con, key, "back", who, delta=-int(empties), order_id=order.id, product_id=first)
            if deposit:
                _add(con, key, "deposit", who, deposit=float(deposit), order_id=order.id)
    finally:
        con.close()


def stop_info(order) -> dict | None:
    """What the deliver dialog needs, or None when nothing returnable is on the order:
    qty out now, held before, max empties to offer, first-time customer and the deposit to prefill."""
    items = returnables(order)
    key = customer_key(order) if items else None
    if not key or _demo(order):
        return None
    held = balance(key)["held"]
    if order.status == OrderStatus.DELIVERED:
        held -= sum(items.values())                            # already counted: "before" this delivery
    deposits = {p["id"]: p["deposit"] or 0 for p in core.product_store().all(include_hidden=True)}
    first = not has_history(key)
    qty, held = sum(items.values()), max(0, held)
    return {"qty": qty, "held": held, "max_empties": min(MAX_EMPTIES, held + qty), "first": first,
            "deposit": round(sum(deposits.get(pid, 0) * n for pid, n in items.items()), 2) if first else 0}


def check_alert(key: str) -> None:
    """Telegram once when a customer holds more than the threshold; re-armed once they are back under it."""
    limit = core.settings_store().all()["bucket_alert"]
    held = balance(key)["held"]
    con = _con()
    try:
        if held > limit:
            sent = con.execute("INSERT OR IGNORE INTO bucket_alerts (customer, at) VALUES (?, ?)",
                               (key, time.time())).rowcount == 1
        else:
            con.execute("DELETE FROM bucket_alerts WHERE customer = ?", (key,))
            sent = False
        con.commit()
    finally:
        con.close()
    if sent:
        name = who_is(key)["name"]
        notify(f"🪣 {name} holds {held} buckets (more than {limit:g})\n"
               f"🪣 {name} 手上有 {held} 个桶（超过 {limit:g} 个）")


def notify(text: str) -> None:
    import threading
    import alerts
    threading.Thread(target=alerts._telegram, args=(text,), daemon=True).start()


# ---------- the owner ----------

def who_is(key: str) -> dict:
    """{"name", "phone"} of a customer key: their account, else their latest order."""
    u = core.users.get(key)
    if u:
        return {"name": u["name"], "phone": u["phone"]}
    named = [o for o in core.store.all() if o.phone == key]
    latest = max(named, key=lambda o: o.created_at or 0, default=None)
    return {"name": latest.customer_name if latest else key, "phone": key}


def holders() -> list[dict]:
    """Customers holding buckets (or a deposit), most held first, with their last delivery date."""
    con = _con()
    try:
        rows = con.execute("SELECT customer, SUM(delta), SUM(deposit), MAX(CASE WHEN kind = 'out' "
                           "THEN created_at END) FROM bucket_log GROUP BY customer").fetchall()
    finally:
        con.close()
    out = [{"key": k, **who_is(k), "held": int(h or 0), "deposit": round(float(d or 0), 2), "last_delivery": last}
           for k, h, d, last in rows if (h or 0) > 0 or (d or 0) > 0]
    return sorted(out, key=lambda r: (-r["held"], -(r["last_delivery"] or 0)))


def record_returned(key: str, n: int, who: str = "owner") -> tuple[bool, str]:
    held = balance(key)["held"]
    if not 0 < n <= held:
        return False, f"they hold {held} / 对方只有 {held} 个"
    con = _con()
    try:
        with con:
            _add(con, key, "returned", who, delta=-n)
    finally:
        con.close()
    check_alert(key)
    return True, "ok"


def record_refund(key: str, amount: float, who: str = "owner") -> tuple[bool, str]:
    paid = balance(key)["deposit"]
    if not 0 < amount <= paid:
        return False, f"deposit held is ¥{paid:g} / 押金只有 ¥{paid:g}"
    con = _con()
    try:
        with con:
            _add(con, key, "refund", who, deposit=-amount)
    finally:
        con.close()
    return True, "ok"


def today(start: float, now: float) -> dict:
    """The daily report's line: out and back in [start, now], and everything held by customers."""
    con = _con()
    try:
        out_n, back_n = con.execute(
            "SELECT COALESCE(SUM(CASE WHEN delta > 0 THEN delta END), 0), "
            "COALESCE(SUM(CASE WHEN delta < 0 THEN -delta END), 0) FROM bucket_log "
            "WHERE created_at >= ? AND created_at <= ?", (start, now)).fetchone()
        held = con.execute("SELECT COALESCE(SUM(delta), 0) FROM bucket_log").fetchone()[0]
    finally:
        con.close()
    return {"out": int(out_n), "back": int(back_n), "held": int(held)}


# ---------- owner AI / Telegram ----------

OWES = r"who owes (?:me |us )?buckets|who (?:has|holds) (?:our |the )?buckets|谁欠桶|谁欠.{0,4}桶|欠桶的"
ONE_EN = r"^\s*buckets?\s+(?:of\s+|for\s+)?(.+?)\s*[?？]?\s*$"
ONE_ZH = r"^\s*(.+?)\s*(?:欠几个桶|欠多少桶|有几个桶|的桶)\s*[?？]?\s*$"


def answer(text: str) -> dict | None:
    import owner_ai
    lang = owner_ai.reply_lang(text)
    if re.search(OWES, text, re.I):
        rows = [r for r in holders() if r["held"] > 0]
        if not rows:
            reply = {"zh": "现在没有人欠桶。", "en": "Nobody holds buckets right now."}[lang]
        else:
            reply = "\n".join((f"• {r['name']}：{r['held']} 个桶，押金 ¥{r['deposit']:g}" if lang == "zh" else
                               f"• {r['name']}: {r['held']} buckets, deposit ¥{r['deposit']:g}") for r in rows[:20])
        return {"action": "answer", "topic": "buckets", "lang": lang, "reply": reply}
    m = re.match(ONE_ZH, text) or re.match(ONE_EN, text, re.I)
    if not m:
        return None
    who = m.group(1).strip().lower()
    hits = [r for r in holders() if r["name"].lower() == who or r["phone"] == who]
    if not hits:
        known = {r["name"].lower() for r in holders()} | {o.customer_name.lower() for o in core.store.all()}
        if who not in known:
            return None                                      # not a customer name: not this question
        reply = {"zh": f"{m.group(1).strip()} 没有欠桶。", "en": f"{m.group(1).strip()} holds no buckets."}[lang]
    else:
        r = hits[0]
        reply = (f"{r['name']}：{r['held']} 个桶，押金 ¥{r['deposit']:g}" if lang == "zh" else
                 f"{r['name']}: {r['held']} buckets, deposit ¥{r['deposit']:g}")
    return {"action": "answer", "topic": "buckets", "lang": lang, "reply": reply}
