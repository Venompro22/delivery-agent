"""Recurring orders (subscriptions) for regular customers.

A subscription repeats a catalog order every 7 / 14 / 30 days (or on chosen weekdays) in a time
window. The background loop calls run_due(): 2 hours before next_at it creates the real order as
REQUESTED (the owner accepts it, Telegram says "🔁 repeat order"), then moves next_at forward.
- Exactly once per cycle, even with two processes: sub_runs has PRIMARY KEY (sub_id, cycle); only the
  process whose INSERT wins creates the order, and next_at moves with a compare-and-set.
- Prices always come from the current catalog; a product that became inactive or sold out is left out
  of the order and the owner gets a Telegram note. Stock is reserved like any order.
- skip_next skips one cycle; paused / cancelled create nothing. Demo sessions never create one.
- Owner: a customer account (customer_id) or a guest (phone; managed only with the signed tracking
  link of an order of the subscription, never by phone alone).
"""
from __future__ import annotations

import json
import re
import secrets
import time

import db
import fileapp as core

EVERY = (7, 14, 30)
WINDOWS = ("09:00-12:00", "12:00-15:00", "15:00-18:00", "18:00-21:00")
LEAD_S = 2 * 3600                     # the order is created this long before the delivery window
STATUSES = ("active", "paused", "cancelled")
SCHEMA = """
CREATE TABLE IF NOT EXISTS subscriptions (
    id           TEXT PRIMARY KEY,
    customer_id  TEXT,
    phone        TEXT NOT NULL DEFAULT '',
    name         TEXT NOT NULL,
    items        TEXT NOT NULL,
    address      TEXT NOT NULL DEFAULT '',
    lat          REAL NOT NULL,
    lng          REAL NOT NULL,
    every_days   INTEGER,
    weekdays     TEXT,
    time_window  TEXT NOT NULL DEFAULT '',
    next_at      REAL NOT NULL,
    status       TEXT NOT NULL DEFAULT 'active',
    skip_next    INTEGER NOT NULL DEFAULT 0,
    source_order TEXT,
    created_at   REAL NOT NULL
)
"""
RUNS = """
CREATE TABLE IF NOT EXISTS sub_runs (
    sub_id   TEXT NOT NULL,
    cycle    TEXT NOT NULL,
    order_id TEXT,
    at       REAL NOT NULL,
    PRIMARY KEY (sub_id, cycle)
)
"""
COLUMNS = ("id", "customer_id", "phone", "name", "items", "address", "lat", "lng", "every_days", "weekdays",
           "time_window", "next_at", "status", "skip_next", "source_order", "created_at")


def _path() -> str:
    return core.store.path


_ready = set()


def _con():
    """A connection to the orders database, with the two tables there (created once per path)."""
    path = _path()
    if path not in _ready:
        db.ensure_tables(path, SCHEMA, RUNS)
        _ready.add(path)
    return db.connect(path)


def _rows(sql: str, params=()) -> list[dict]:
    con = _con()
    try:
        rows = con.execute(sql, params).fetchall()
    finally:
        con.close()
    return [dict(zip(COLUMNS, r, strict=False)) for r in rows]


def _write(sql: str, params=()) -> int:
    con = _con()
    try:
        n = con.execute(sql, params).rowcount
        con.commit()
    finally:
        con.close()
    return n


def get(sub_id: str) -> dict | None:
    rows = _rows(f"SELECT {', '.join(COLUMNS)} FROM subscriptions WHERE id = ?", (str(sub_id),))
    return rows[0] if rows else None


def all_subs(status: str | None = None) -> list[dict]:
    where, params = ("WHERE status = ?", (status,)) if status else ("WHERE status != 'cancelled'", ())
    return _rows(f"SELECT {', '.join(COLUMNS)} FROM subscriptions {where} ORDER BY next_at", params)


def of_customer(uid: str) -> list[dict]:
    return _rows(f"SELECT {', '.join(COLUMNS)} FROM subscriptions WHERE customer_id = ? AND status != 'cancelled' "
                 "ORDER BY next_at", (uid,))


def for_order(order_id: str) -> dict | None:
    """The subscription an order belongs to: it started it, or the subscription created it."""
    rows = _rows(f"SELECT {', '.join(COLUMNS)} FROM subscriptions WHERE source_order = ? AND status != 'cancelled'",
                 (order_id,))
    if rows:
        return rows[0]
    con = _con()
    try:
        r = con.execute("SELECT sub_id FROM sub_runs WHERE order_id = ?", (order_id,)).fetchone()
    finally:
        con.close()
    s = get(r[0]) if r else None
    return s if s and s["status"] != "cancelled" else None


def orders_of(sub_id: str, limit: int = 5) -> list[str]:
    """The newest orders a subscription created."""
    con = _con()
    try:
        rows = con.execute("SELECT order_id FROM sub_runs WHERE sub_id = ? AND order_id IS NOT NULL "
                           "ORDER BY at DESC LIMIT ?", (sub_id, limit)).fetchall()
    finally:
        con.close()
    return [r[0] for r in rows]


# ---------- schedule ----------

def window_bounds(day_start: float, window: str) -> tuple[float, float | None]:
    """(start, end) of the delivery window on that day; no window = 10:00 and no end."""
    m = re.fullmatch(r"(\d\d):(\d\d)-(\d\d):(\d\d)", window or "")
    lt = time.localtime(day_start)

    def at(h, mi):
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, mi, 0, 0, 0, -1))
    if not m:
        return at(10, 0), None
    return at(int(m[1]), int(m[2])), at(int(m[3]), int(m[4]))


def _add_days(t: float, days: int) -> float:
    """Same clock time `days` later by the calendar (a DST change never shifts the window)."""
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + days, lt.tm_hour, lt.tm_min, 0, 0, 0, -1))


def following(s: dict, after: float) -> float:
    """The next delivery time after `after` (a cycle's next_at)."""
    if s.get("weekdays"):
        days = {int(d) for d in s["weekdays"].split(",") if d.strip().isdigit()}
        for k in range(1, 8):
            t = _add_days(after, k)
            if time.localtime(t).tm_wday in days:
                return t
    return _add_days(after, int(s.get("every_days") or 7))


def first_time(date: str, window: str) -> float | None:
    """next_at for a first delivery on YYYY-MM-DD in `window`, or None for a bad date."""
    try:
        t = time.mktime(time.strptime(date, "%Y-%m-%d"))
    except (ValueError, TypeError):
        return None
    return window_bounds(t, window)[0]


def cycle_of(next_at: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(next_at))


# ---------- create / change ----------

def clean(body: dict) -> tuple[dict | None, str | None, str | None]:
    """every_days, window and first date from a request. (values, error, field)."""
    try:
        every = int(body.get("every_days", 7))
    except (TypeError, ValueError):
        every = 0
    if every not in EVERY:
        return None, "choose every week, 2 weeks or month / 请选择每周、每两周或每月", "every_days"
    window = str(body.get("window", "") or "")
    if window and window not in WINDOWS:
        return None, "choose a delivery time / 请选择送货时间", "window"
    next_at = first_time(str(body.get("start_date", "")), window)
    if next_at is None or next_at < time.time() + LEAD_S:
        return None, "choose a day from tomorrow on / 请选择明天或以后的日期", "start_date"
    if next_at > time.time() + 62 * 86400:
        return None, "choose a day within 2 months / 请选择两个月内的日期", "start_date"
    return {"every_days": every, "time_window": window, "next_at": next_at}, None, None


def create(order, every_days: int, next_at: float, window: str = "", customer_id: str | None = None) -> dict:
    """A subscription that repeats this order's catalog items to its address."""
    from stock import lines
    items = [{"id": pid, "qty": n} for pid, n in lines(order).items()]
    address = (order.note or "").split(" | ")[0]
    sub = {"id": secrets.token_hex(6), "customer_id": customer_id, "phone": order.phone or "",
           "name": order.customer_name, "items": json.dumps(items), "address": address[:120],
           "lat": order.lat, "lng": order.lng, "every_days": every_days, "weekdays": None,
           "time_window": window, "next_at": next_at, "status": "active", "skip_next": 0,
           "source_order": order.id, "created_at": time.time()}
    _write(f"INSERT INTO subscriptions ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
           tuple(sub[c] for c in COLUMNS))
    return sub


def act(sub_id: str, action: str) -> tuple[bool, str]:
    """pause / resume / skip / unskip / cancel. (ok, message)."""
    s = get(sub_id)
    if not s or s["status"] == "cancelled":
        return False, "subscription not found"
    if action == "pause":
        _write("UPDATE subscriptions SET status = 'paused' WHERE id = ? AND status = 'active'", (sub_id,))
    elif action == "resume":
        nxt = s["next_at"]
        while nxt < time.time() + LEAD_S:              # paused past its dates: the next one still ahead
            nxt = following(s, nxt)
        _write("UPDATE subscriptions SET status = 'active', next_at = ? WHERE id = ? AND status = 'paused'",
               (nxt, sub_id))
    elif action in ("skip", "unskip"):
        _write("UPDATE subscriptions SET skip_next = ? WHERE id = ?", (1 if action == "skip" else 0, sub_id))
    elif action == "cancel":
        _write("UPDATE subscriptions SET status = 'cancelled' WHERE id = ?", (sub_id,))
    else:
        return False, "unknown action"
    return True, "ok"


def set_next(sub_id: str, date: str) -> tuple[bool, str]:
    """The owner moves the next delivery to another day (same time window)."""
    s = get(sub_id)
    if not s or s["status"] == "cancelled":
        return False, "subscription not found"
    t = first_time(date, s["time_window"])
    if t is None or t < time.time() + LEAD_S or t > time.time() + 62 * 86400:
        return False, "choose a day from tomorrow on, within 2 months / 请选择明天起两个月内的日期"
    _write("UPDATE subscriptions SET next_at = ? WHERE id = ?", (t, sub_id))
    return True, "ok"


# ---------- the background job ----------

def run_due(now: float | None = None) -> list:
    """Create the orders that are due (next_at - LEAD_S has come). Returns the orders it created.
    Safe to call every minute from every process: one order per subscription and cycle."""
    now = now if now is not None else time.time()
    made = []
    for s in _rows(f"SELECT {', '.join(COLUMNS)} FROM subscriptions WHERE status = 'active' AND next_at <= ?",
                   (now + LEAD_S,)):
        nxt = following(s, s["next_at"])
        cycle = cycle_of(s["next_at"])
        con = _con()
        try:
            won = con.execute("INSERT OR IGNORE INTO sub_runs (sub_id, cycle, order_id, at) VALUES (?, ?, NULL, ?)",
                              (s["id"], cycle, now)).rowcount == 1
            con.commit()
        finally:
            con.close()
        if won and not s["skip_next"] and s["next_at"] > now:     # a delivery time already gone: no order
            order = _make_order(s)
            if order:
                _write("UPDATE sub_runs SET order_id = ? WHERE sub_id = ? AND cycle = ?", (order.id, s["id"], cycle))
                made.append(order)
        # Move on, once: only from the next_at this process saw (another process may have moved it)
        _write("UPDATE subscriptions SET next_at = ?, skip_next = 0 WHERE id = ? AND next_at = ?",
               (nxt, s["id"], s["next_at"]))
    return made


def _make_order(s: dict):
    """The REQUESTED order for one cycle, priced from today's catalog. Unavailable lines are left out
    (Telegram note to the owner); nothing available = no order."""
    from routes.customer import new_request
    from settings import delivery_fee_for
    import stock
    catalog = {p["id"]: p for p in stock.with_available(core.product_store().all())}     # active only
    try:
        wanted = json.loads(s["items"] or "[]")
    except ValueError:
        wanted = []
    every = {p["id"]: p for p in core.product_store().all(include_hidden=True)}   # names of hidden ones too
    items, missing = [], []
    for it in wanted:
        p = catalog.get(str(it.get("id")))
        qty = int(it.get("qty") or 0)
        if not p or qty <= 0:
            gone = (every.get(str(it.get("id"))) or {}).get("name") or it.get("name") or "?"
            missing.append(f"{gone} (not sold any more / 已下架)")
        elif p["available"] is not None and p["available"] < qty:
            missing.append(f"{p['name']} (sold out / 已售罄)")
        else:
            items.append({"id": p["id"], "name": p["name"], "unit": p["unit"], "price": p["price"], "qty": qty})
    if missing:
        note_owner(f"🔁 Repeat order for {s['name']}: left out {', '.join(missing)}\n"
                   f"🔁 {s['name']} 的定期订单：未包含 {', '.join(missing)}")
    if not items:
        return None
    total = sum(i["price"] * i["qty"] for i in items)
    cart = {"items": items, "total": total, "fee": delivery_fee_for(total, core.settings_store().all()),
            "lat": s["lat"], "lng": s["lng"], "address": "🔁 " + s["address"]}
    order = new_request(s["name"], s["phone"], cart, repeat=True)
    start, end = window_bounds(s["next_at"], s["time_window"])
    if end:
        order.promised_by = end
        core.store.save()
    if s["customer_id"]:
        core.users.link_order(s["customer_id"], order.id)        # it shows in their app like any order
    return order


def note_owner(text: str) -> None:
    import threading
    import alerts
    threading.Thread(target=alerts._telegram, args=(text,), daemon=True).start()


# ---------- what people see ----------

def view(s: dict) -> dict:
    """A subscription for the customer app, the guest page and the owner tab."""
    try:
        items = json.loads(s["items"] or "[]")
    except ValueError:
        items = []
    names = {p["id"]: p for p in core.product_store().all(include_hidden=True)}
    return {"id": s["id"], "name": s["name"], "status": s["status"], "skip_next": bool(s["skip_next"]),
            "every_days": s["every_days"], "weekdays": s["weekdays"], "window": s["time_window"],
            "next_at": s["next_at"], "next_date": cycle_of(s["next_at"]), "address": s["address"],
            "guest": not s["customer_id"],
            "items": [{"id": it["id"], "qty": it["qty"], "name": (names.get(it["id"]) or {}).get("name", "?"),
                       "unit": (names.get(it["id"]) or {}).get("unit", "")} for it in items]}


def items_text(v: dict) -> str:
    return ", ".join(f"{i['name']} ×{i['qty']}" for i in v["items"])


def every_text(v: dict, lang: str) -> str:
    return {7: ("every week", "每周"), 14: ("every 2 weeks", "每两周"),
            30: ("every month", "每月")}.get(v["every_days"], (f"every {v['every_days']} days",
                                                              f"每 {v['every_days']} 天"))[lang == "zh"]


def tomorrow(now: float) -> list[dict]:
    """Active subscriptions delivering tomorrow (and not skipped): the daily report's line."""
    import shop_report
    start = shop_report.day_start(now) + 86400 + 3600        # +1 h: a DST night is never "today"
    start, end = shop_report.day_start(start), shop_report.day_start(start + 86400 + 3600)
    return [view(s) for s in all_subs("active") if start <= s["next_at"] < end and not s["skip_next"]]


# ---------- owner AI / Telegram ----------

LIST_Q = r"^\s*(?:subscriptions?|repeat orders?|recurring orders?|定期订单|订阅|周期订单)\s*[?？]?\s*$"
PAUSE = r"^\s*(?:pause|暂停)\s+(.+?)\s*$"


def answer(text: str) -> dict | None:
    """"subscriptions" / "定期订单": the active ones."""
    import owner_ai
    if not re.match(LIST_Q, text, re.I):
        return None
    lang = owner_ai.reply_lang(text)
    rows = [view(s) for s in all_subs("active")]
    if not rows:
        reply = {"zh": "现在没有定期订单。", "en": "No active repeat orders."}[lang]
    else:
        reply = "\n".join(
            (f"• {v['name']}：{items_text(v)}，{every_text(v, lang)}，下次 {v['next_date']}"
             + ("（跳过一次）" if v["skip_next"] else "")) if lang == "zh" else
            (f"• {v['name']}: {items_text(v)}, {every_text(v, lang)}, next {v['next_date']}"
             + (" (next one skipped)" if v["skip_next"] else "")) for v in rows)
    return {"action": "answer", "topic": "subscriptions", "lang": lang, "reply": reply}


def parse_pause(text: str) -> dict | None:
    """"pause Karim" / "暂停 王芳" → {"kind": "sub_pause", "sub_id", "name"} (or an error), else None."""
    import owner_ai
    m = re.match(PAUSE, text, re.I)
    if not m:
        return None
    lang = owner_ai.reply_lang(text)
    who = m.group(1).lower()
    hits = [s for s in all_subs("active") if s["name"].lower() == who or s["name"].lower() in who]
    if len(hits) != 1:
        return {"kind": "sub_pause", "lang": lang,
                "error": "no active repeat order for that name" if not hits else "several repeat orders match"}
    return {"kind": "sub_pause", "sub_id": hits[0]["id"], "name": hits[0]["name"], "lang": lang}
