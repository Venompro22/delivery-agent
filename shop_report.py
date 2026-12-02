"""The daily shop report: money, orders, products, stock and drivers for one day, English then Chinese.

Sent by the GPS agent's daily_report skill at 22:00 shop time (once a day, retried until midnight),
and on demand with "report" / "今日报告". Demo orders never count. The numbers follow the same rules
as /api/stats (revenue = price of orders delivered that day; top products from their items).
"""
from __future__ import annotations

import time

import buckets
import fileapp as core
import profit
import tickets
import subscriptions
from models import OrderStatus

WEEKDAYS = (("Monday", "周一"), ("Tuesday", "周二"), ("Wednesday", "周三"), ("Thursday", "周四"),
            ("Friday", "周五"), ("Saturday", "周六"), ("Sunday", "周日"))
TOP = 5


def day_start(now: float) -> float:
    """Midnight (shop time) of the day `now` is in."""
    lt = time.localtime(now)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def week_before(t: float) -> float:
    """The same clock time 7 days earlier (by the calendar, so a DST change never shifts it)."""
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - 7, lt.tm_hour, lt.tm_min, lt.tm_sec, 0, 0, -1))


def yuan(x: float) -> str:
    return f"¥{x:g}" if x == int(x) else f"¥{x:.2f}"


def _real_orders() -> list:
    return [o for o in core.store.all() if not (o.note or "").startswith(core.DEMO_TAG)]


def _revenue(orders, start, end) -> tuple[float, float]:
    """(revenue, of which paid) of the orders delivered in [start, end]."""
    done = [o for o in orders if o.status == OrderStatus.DELIVERED and start <= (o.delivered_at or 0) <= end]
    return (round(sum(o.price or 0 for o in done), 2),
            round(sum(o.price or 0 for o in done if o.paid_at is not None), 2))


def numbers(start: float, now: float) -> dict:
    """Every number of the report for the day from `start` until `now` (tests compare them to /api/stats)."""
    from routes.stats import _count_items, _top_products
    orders = _real_orders()
    revenue, paid = _revenue(orders, start, now)
    # Same weekday last week, up to the same time of day, so an on-demand report at 15:00 compares fairly
    last, _ = _revenue(orders, week_before(start), week_before(now))
    delivered = [o for o in orders if o.status == OrderStatus.DELIVERED and start <= (o.delivered_at or 0) <= now]
    sold = {}
    for o in delivered:
        _count_items(o, sold)
    first = {}                                     # phone -> time of its first order ever
    for o in orders:
        if o.phone and o.created_at:
            first[o.phone] = min(first.get(o.phone, o.created_at), o.created_at)
    import stock
    return {
        "revenue": revenue, "paid": paid, "to_collect": round(revenue - paid, 2), "last_week": last,
        "change_pct": round((revenue - last) / last * 100) if last > 0 else None,
        "delivered": len(delivered),
        "cancelled": sum(1 for o in orders
                         if o.status == OrderStatus.CANCELLED and start <= (o.cancelled_at or 0) <= now),
        "open": sum(1 for o in orders if o.status in (OrderStatus.REQUESTED, OrderStatus.PENDING)),
        "created": sum(1 for o in orders if start <= (o.created_at or 0) <= now),
        "new_customers": sum(1 for t in first.values() if start <= t <= now),
        "top": _top_products(sold)[:TOP],
        "low_stock": [{**p, "restock": max(0, 2 * p["low_at"] - p["available"])} for p in stock.low_stock()],
    }


def build(start: float, now: float, driver_lines=None) -> tuple[str, str] | None:
    """(english, chinese) report, or None for a day without activity. driver_lines(start, now) gives
    the GPS agent's per-driver lines ([en], [zh]); empty sections are left out."""
    n = numbers(start, now)
    drv_en, drv_zh = driver_lines(start, now) if driver_lines else ([], [])
    t = tickets.sales(start, now)                  # a day with only a ticket sale still has a report
    p = profit.compute(start, now)
    if not (n["delivered"] or n["cancelled"] or n["created"] or drv_en or t["sold"]):
        return None                                # nothing happened today: no report
    day = time.strftime("%Y-%m-%d", time.localtime(start))
    wd_en, wd_zh = WEEKDAYS[time.localtime(start).tm_wday]
    en, zh = [f"📊 Daily report {day}"], [f"📊 {day} 日报"]

    if n["delivered"] or n["last_week"]:
        vs_en = vs_zh = ""
        if n["change_pct"] is not None:
            vs_en = f"\nvs last {wd_en} {yuan(n['last_week'])}: {n['change_pct']:+d}%"
            vs_zh = f"\n上{wd_zh} {yuan(n['last_week'])}：{n['change_pct']:+d}%"
        elif n["revenue"]:
            vs_en, vs_zh = f"\nvs last {wd_en}: no sales then", f"\n上{wd_zh}：没有收入"
        en.append(f"💰 Money\nRevenue {yuan(n['revenue'])} (paid {yuan(n['paid'])}, "
                  f"to collect {yuan(n['to_collect'])}){vs_en}")
        zh.append(f"💰 收入\n营业额 {yuan(n['revenue'])}（已收 {yuan(n['paid'])}，"
                  f"待收 {yuan(n['to_collect'])}）{vs_zh}")

    if n["delivered"] or n["cancelled"] or n["open"] or n["new_customers"]:
        en.append(f"📦 Orders\nDelivered {n['delivered']} · cancelled {n['cancelled']} · open {n['open']} · "
                  f"new customers {n['new_customers']}")
        zh.append(f"📦 订单\n送达 {n['delivered']} · 取消 {n['cancelled']} · 进行中 {n['open']} · "
                  f"新顾客 {n['new_customers']}")

    if p["revenue"] or p["expenses"]:
        en.append(f"💰 Profit today: {yuan(p['profit'])} (revenue {yuan(p['revenue'])}, goods {yuan(p['goods'])}, "
                  f"expenses {yuan(p['expenses'])})" + (" (some costs unknown)" if p["unknown"] else ""))
        zh.append(f"💰 今日利润：{yuan(p['profit'])}（收入 {yuan(p['revenue'])}，货品成本 {yuan(p['goods'])}，"
                  f"支出 {yuan(p['expenses'])}）" + ("（部分成本未知）" if p["unknown"] else ""))

    if t["sold"] or t["used"]:
        en.append(f"🎫 Tickets: sold {t['sold']} ({yuan(t['money'])}), used {t['used']} today; "
                  f"customers hold {t['held']} in total")
        zh.append(f"🎫 水票：今天卖出 {t['sold']} 张（{yuan(t['money'])}），用掉 {t['used']} 张；"
                  f"顾客手上共 {t['held']} 张")

    b = buckets.today(start, now)
    if b["out"] or b["back"]:
        en.append(f"🪣 Buckets: {b['out']} out, {b['back']} back today; {b['held']} held by customers in total")
        zh.append(f"🪣 水桶：今天送出 {b['out']} 个，收回 {b['back']} 个；顾客手上共 {b['held']} 个")

    repeat = subscriptions.tomorrow(now)
    if repeat:
        what = "; ".join(f"{v['name']}: {subscriptions.items_text(v)}" for v in repeat)
        en.append(f"🔁 Repeat orders tomorrow: {len(repeat)} ({what})")
        zh.append(f"🔁 明天的定期订单：{len(repeat)}（{what}）")

    if n["top"]:
        en.append("🏆 Top products\n" + "\n".join(
            f"• {p['name']} ×{p['qty']}{' ' + p['unit'] if p['unit'] else ''}: {yuan(p['revenue'])}" for p in n["top"]))
        zh.append("🏆 热销商品\n" + "\n".join(
            f"• {p['name']} ×{p['qty']}{p['unit']}：{yuan(p['revenue'])}" for p in n["top"]))

    if n["low_stock"]:
        en.append("📉 Low stock\n" + "\n".join(
            f"• {p['name']}: {p['available']} available (alert at {p['low_at']})"
            + (f" → restock {p['restock']}" if p["restock"] else "") for p in n["low_stock"]))
        zh.append("📉 库存不足\n" + "\n".join(
            f"• {p['name']}：可售 {p['available']}（提醒线 {p['low_at']}）"
            + (f" → 建议补货 {p['restock']}" if p["restock"] else "") for p in n["low_stock"]))

    if drv_en:
        en.append("🚚 Drivers\n" + "\n".join(drv_en))
        zh.append("🚚 司机\n" + "\n".join(drv_zh))
    return "\n\n".join(en), "\n\n".join(zh)


def report_now(now: float | None = None) -> str:
    """Today's report so far, English then Chinese (the "report" / "今日报告" command)."""
    from gps_agent.skills.daily_report import driver_lines
    now = now or time.time()
    text = build(day_start(now), now, driver_lines)
    if not text:
        return "📊 No activity today yet.\n📊 今天还没有业务。"
    return text[0] + "\n\n" + text[1]


REPORT_Q = r"^\s*(?:report|daily report|today'?s report|今日报告|今天报告|日报|今日日报)\s*[?？!！。.]*\s*$"


def answer(text: str) -> dict | None:
    """The on-demand command: {"action": "answer", "topic": "report", "reply"} or None."""
    import re
    if not re.match(REPORT_Q, text, re.I):
        return None
    import owner_ai
    return {"action": "answer", "topic": "report", "lang": owner_ai.reply_lang(text), "reply": report_now()}
