"""Real profit, not just revenue.

profit = revenue (delivered orders + water ticket sales) - cost of the goods delivered - expenses.
- Cost of goods: when an order turns delivered, each catalog line remembers the product's cost per unit
  ("cost" in its items JSON), so a later cost change never rewrites history. Units paid by water tickets
  keep their cost (their money came with the ticket sale). A product without a cost price is "cost
  unknown": its lines are listed, never guessed, and the gross margin % is not shown while there are any.
- Expenses: fuel / rent / salary / bottles / other, by day, owner only.
- Demo orders never count. Everything here is owner only.
"""
from __future__ import annotations

import json
import re
import time

import db
import fileapp as core
from models import OrderStatus

CATEGORIES = {"fuel": "油费", "rent": "房租", "salary": "工资", "bottles": "水桶", "other": "其他"}
ZH_CATEGORIES = {"油费": "fuel", "加油": "fuel", "房租": "rent", "租金": "rent", "工资": "salary", "薪水": "salary",
                 "水桶": "bottles", "桶": "bottles", "瓶子": "bottles", "其他": "other"}
EXPENSES = """
CREATE TABLE IF NOT EXISTS expenses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    day        TEXT NOT NULL,
    category   TEXT NOT NULL,
    amount     REAL NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    who        TEXT NOT NULL,
    created_at REAL NOT NULL
)
"""
BY_DAY = "CREATE INDEX IF NOT EXISTS expenses_day ON expenses (day)"
MAX_AMOUNT = 1000000

_ready = set()


def _con():
    path = core.store.path
    if path not in _ready:
        db.ensure_tables(path, EXPENSES, BY_DAY)
        _ready.add(path)
    return db.connect(path)


def _demo(order) -> bool:
    return (order.note or "").startswith(core.DEMO_TAG)


def _items(order) -> list:
    try:
        items = json.loads(order.items or "[]")
    except ValueError:
        return []
    return [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []


# ---------- the cost snapshot (store.STATUS_HOOKS) ----------

def on_orders_changed(changes: list) -> None:
    """An order that turns delivered: each line without a cost yet takes the product's cost now."""
    done = OrderStatus.DELIVERED.value
    for order, old, new in changes:
        if new != done or old == done or _demo(order):
            continue
        items = _items(order)
        if not items or all("cost" in it for it in items):
            continue                                   # a redelivery keeps the first snapshot
        costs = {p["id"]: p["cost"] for p in core.product_store().all(include_hidden=True)}
        for it in items:
            it.setdefault("cost", costs.get(str(it.get("id"))))      # None = cost unknown
        order.items = json.dumps(items, ensure_ascii=False)
        if core.store.get(order.id) is order:
            core.store.save()                          # re-entrant: the store holds its lock


# ---------- expenses ----------

def day_of(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


def clean_expense(body: dict) -> tuple[dict | None, str | None, str | None]:
    import owner_ai
    category = str(body.get("category", ""))
    if category not in CATEGORIES:
        return None, "choose a category", "category"
    try:
        amount = round(float(body.get("amount")), 2)
    except (TypeError, ValueError):
        return None, "amount must be a number", "amount"
    if not 0 < amount <= MAX_AMOUNT:
        return None, "amount is out of range", "amount"
    note = str(body.get("note", "") or "").strip()[:100]
    if owner_ai.arabic_field(note=note):
        return None, owner_ai.NO_ARABIC, "note"
    day = str(body.get("day") or day_of(time.time()))
    try:
        time.strptime(day, "%Y-%m-%d")
    except ValueError:
        return None, "date must be YYYY-MM-DD", "day"
    return {"day": day, "category": category, "amount": amount, "note": note}, None, None


def add_expense(values: dict, who: str = "owner") -> None:
    con = _con()
    try:
        con.execute("INSERT INTO expenses (day, category, amount, note, who, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (values["day"], values["category"], values["amount"], values["note"], who, time.time()))
        con.commit()
    finally:
        con.close()


def delete_expense(expense_id: int) -> bool:
    con = _con()
    try:
        n = con.execute("DELETE FROM expenses WHERE id = ?", (int(expense_id),)).rowcount
        con.commit()
    finally:
        con.close()
    return n == 1


def expenses(first_day: str, last_day: str) -> list[dict]:
    con = _con()
    try:
        rows = con.execute("SELECT id, day, category, amount, note, who FROM expenses WHERE day >= ? AND day <= ? "
                           "ORDER BY day DESC, id DESC", (first_day, last_day)).fetchall()
    finally:
        con.close()
    return [dict(zip(("id", "day", "category", "amount", "note", "who"), r, strict=False)) for r in rows]


# ---------- profit ----------

def _midnight(t: float) -> float:
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def windows(now: float) -> dict:
    """{name: (start, end)}: today, the last 7 days (like the Stats week) and this calendar month."""
    today = _midnight(now)
    lt = time.localtime(now)
    week = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - 6, 0, 0, 0, 0, 0, -1))
    month = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
    return {"today": (today, now), "week": (week, now), "month": (month, now)}


def compute(start: float, end: float, orders=None) -> dict:
    """Profit of [start, end]: revenue (orders + ticket sales), goods (known costs), expenses, unknown costs."""
    import tickets
    orders = orders if orders is not None else [o for o in core.store.all() if not _demo(o)]
    done = [o for o in orders if o.status == OrderStatus.DELIVERED and start <= (o.delivered_at or 0) <= end]
    order_revenue = round(sum(o.price or 0 for o in done), 2)
    goods, unknown = 0.0, {}
    for o in done:
        for it in _items(o):
            qty = int(it.get("qty") or 0)
            if it.get("cost") is None:
                if qty > 0:
                    unknown[it.get("name", "?")] = unknown.get(it.get("name", "?"), 0) + qty
            else:
                goods += float(it["cost"]) * qty
    ticket_sales = tickets.sales(start, end)["money"]
    spent = round(sum(e["amount"] for e in expenses(day_of(start), day_of(end))), 2)
    revenue = round(order_revenue + ticket_sales, 2)
    goods = round(goods, 2)
    return {"revenue": revenue, "order_revenue": order_revenue, "ticket_sales": ticket_sales, "goods": goods,
            "expenses": spent, "profit": round(revenue - goods - spent, 2),
            "margin_pct": round((revenue - goods) / revenue * 100) if revenue > 0 and not unknown else None,
            "unknown": [{"name": k, "qty": v} for k, v in sorted(unknown.items())]}


def summary(now: float | None = None) -> dict:
    """The Stats page: today / week / month and 30 days of revenue vs profit."""
    now = now or time.time()
    orders = [o for o in core.store.all() if not _demo(o)]
    out = {name: compute(s, e, orders) for name, (s, e) in windows(now).items()}
    lt = time.localtime(now)
    days = []
    for k in range(29, -1, -1):
        s = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - k, 0, 0, 0, 0, 0, -1))
        e = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - k + 1, 0, 0, 0, 0, 0, -1)) - 0.001
        c = compute(s, min(e, now), orders)
        days.append({"day": day_of(s)[5:], "revenue": c["revenue"], "profit": c["profit"]})
    out["days"] = days
    return out


def yuan(x: float) -> str:
    return f"¥{x:g}" if x == int(x) else f"¥{x:.2f}"


# ---------- owner AI / Telegram ----------

PROFIT_Q = (r"^\s*(?:profit|profits)\s*(today|this week|week|this month|month)?\s*[?？]?\s*$|"
            r"^\s*(今天|今日|本周|这周|本月|这个月)\s*(?:的)?\s*利润\s*[?？]?\s*$")
EXPENSES_Q = r"^\s*(?:expenses?\s+(?:this\s+)?month|本月支出|这个月支出|本月开支)\s*[?？]?\s*$"
EXPENSE_EN = r"^\s*expense\s+(fuel|rent|salary|bottles|other)\s+(\d+(?:\.\d+)?)\s*(.*)$"
EXPENSE_ZH = r"^\s*(油费|加油|房租|租金|工资|薪水|水桶|瓶子|其他)\s*(\d+(?:\.\d+)?)\s*(?:元|块)?\s*(.*)$"


def answer(text: str) -> dict | None:
    import owner_ai
    lang = owner_ai.reply_lang(text)
    m = re.match(PROFIT_Q, text, re.I)
    if m:
        word = (m.group(1) or m.group(2) or "today").lower()
        which = "week" if word in ("this week", "week", "本周", "这周") else \
            "month" if word in ("this month", "month", "本月", "这个月") else "today"
        c = compute(*windows(time.time())[which])
        label = {"today": ("today", "今天"), "week": ("this week", "本周"), "month": ("this month", "本月")}[which]
        unknown = ", ".join(f"{u['name']} ×{u['qty']}" for u in c["unknown"])
        if lang == "zh":
            reply = (f"{label[1]}利润 {yuan(c['profit'])}（收入 {yuan(c['revenue'])}，货品成本 {yuan(c['goods'])}，"
                     f"支出 {yuan(c['expenses'])}）" + (f"\n成本未知：{unknown}" if unknown else ""))
        else:
            reply = (f"Profit {label[0]}: {yuan(c['profit'])} (revenue {yuan(c['revenue'])}, goods {yuan(c['goods'])}, "
                     f"expenses {yuan(c['expenses'])})" + (f"\nCost unknown: {unknown}" if unknown else ""))
        return {"action": "answer", "topic": "profit", "lang": lang, "reply": reply}
    if re.match(EXPENSES_Q, text, re.I):
        s, e = windows(time.time())["month"]
        rows = expenses(day_of(s), day_of(e))
        total = round(sum(r["amount"] for r in rows), 2)
        if lang == "zh":
            lines = [f"本月支出 {yuan(total)}"] + [f"• {r['day'][5:]} {CATEGORIES[r['category']]} {yuan(r['amount'])}"
                                                + (f" {r['note']}" if r["note"] else "") for r in rows[:20]]
        else:
            lines = [f"Expenses this month: {yuan(total)}"] + [f"• {r['day'][5:]} {r['category']} {yuan(r['amount'])}"
                                                            + (f" {r['note']}" if r["note"] else "") for r in rows[:20]]
        return {"action": "answer", "topic": "expenses", "lang": lang, "reply": "\n".join(lines)}
    return None


def parse_expense(text: str) -> dict | None:
    """"expense fuel 50" / "油费 50" → a Confirm card's action, else None."""
    import owner_ai
    m = re.match(EXPENSE_EN, text, re.I)
    if m:
        category, amount, note = m.group(1).lower(), m.group(2), m.group(3)
    else:
        m = re.match(EXPENSE_ZH, text)
        if not m:
            return None
        category, amount, note = ZH_CATEGORIES[m.group(1)], m.group(2), m.group(3)
    values, error, _ = clean_expense({"category": category, "amount": amount, "note": note})
    lang = owner_ai.reply_lang(text)
    if error:
        return {"kind": "expense_add", "lang": lang, "error": error}
    return {"kind": "expense_add", "lang": lang, **values,
            "category_label": CATEGORIES[category] if lang == "zh" else category}
