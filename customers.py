"""🧠 Regular customers: what the shop already knows about a phone number, from past orders.
Pure functions (no Flask, no database), so they are easy to test; quiet_now() / answer() at the end
read the live store for the dashboard card, the 10:00 Telegram list and the owner AI."""
import re
import statistics
from collections import Counter
from typing import Optional

# Ways people say "the usual place" in a WeChat message
USUAL_PLACE = re.compile(r"老地方|老位置|老样子|老规矩|还是那[里儿边]|跟上次一样|和上次一样|同上次")
_QTY = re.compile(r"([一二两三四五六七八九十]|\d{1,2})\s*[桶箱瓶件]")
_CN = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def quantity(text: str) -> Optional[int]:
    """'两桶' -> 2, '3箱' -> 3, nothing -> None."""
    m = _QTY.search(text or "")
    if not m:
        return None
    v = m.group(1)
    return int(v) if v.isdigit() else _CN.get(v)


def wants_usual_place(text: str) -> bool:
    return bool(USUAL_PLACE.search(text or ""))


def profile(phone: str, orders) -> Optional[dict]:
    """Everything we know about this phone from its past orders, or None for a new customer."""
    if not phone:
        return None
    mine = [o for o in orders if o.phone == phone and o.status.value != "cancelled"]
    if not mine:
        return None
    last = max(mine, key=lambda o: o.created_at or 0)
    qtys = [q for q in (quantity(o.note) for o in mine) if q]
    return {"name": last.customer_name, "count": len(mine), "last_order": last,
            "usual_qty": Counter(qtys).most_common(1)[0][0] if qtys else None}


QUIET_FACTOR = 1.5          # quiet = last delivery longer ago than 1.5 x their usual gap ...
QUIET_MIN_DAYS = 3          # ... and at least 3 days ago
DAY = 86400


def quiet(orders, now: float, min_orders: int = 3, skip_phones=()) -> list:
    """Regulars who stopped ordering. Per phone with at least `min_orders` DELIVERED orders: the usual gap is
    the median time between their deliveries (one odd week doesn't fool it); they are quiet when the last
    delivery is more than QUIET_FACTOR x that gap ago and at least QUIET_MIN_DAYS days. skip_phones: phones
    with an open order or an active subscription (they are not quiet, just waiting). Most overdue first."""
    by_phone = {}
    for o in orders:
        if o.phone and o.delivered_at and o.status.value == "delivered" and o.phone not in skip_phones:
            by_phone.setdefault(o.phone, []).append(o)
    out = []
    for phone, mine in by_phone.items():
        if len(mine) < min_orders:
            continue
        mine.sort(key=lambda o: o.delivered_at)
        usual = statistics.median(b.delivered_at - a.delivered_at for a, b in zip(mine, mine[1:], strict=False))
        since = now - mine[-1].delivered_at
        if usual <= 0 or since <= QUIET_FACTOR * usual or since < QUIET_MIN_DAYS * DAY:
            continue
        out.append({"name": mine[-1].customer_name, "phone": phone, "every_days": max(1, round(usual / DAY)),
                    "since_days": int(since // DAY), "count": len(mine), "overdue": round(since / usual, 1)})
    return sorted(out, key=lambda c: -c["overdue"])


def reminder(name: str) -> str:
    """The casual WeChat message the owner copies (Chinese: the customers are in China)."""
    return f"{name}你好～最近需要送水吗？回我一下就给你送过去 😊"


def quiet_now(now: float | None = None) -> list:
    """Quiet customers among the REAL orders now (never demo), without anyone who has an open order
    (requested / pending) or an active repeat order."""
    import time
    import fileapp as core
    import subscriptions
    from models import OrderStatus
    orders = [o for o in core.store.all() if not (o.note or "").startswith(core.DEMO_TAG)]
    waiting = {o.phone for o in orders if o.phone and o.status in (OrderStatus.REQUESTED, OrderStatus.PENDING)}
    repeating = {s["phone"] for s in subscriptions.all_subs("active") if s["phone"]}
    return quiet(orders, now or time.time(), skip_phones=waiting | repeating)


def lines(rows: list, lang: str) -> list:
    """One line per quiet customer, in English or Chinese."""
    if lang == "zh":
        return [f"• {c['name']}：平时 {c['every_days']} 天一单，已经 {c['since_days']} 天没订了" for c in rows]
    return [f"• {c['name']}: usually every {c['every_days']} days, last order {c['since_days']} days ago"
            for c in rows]


QUIET_Q = r"who(?:'s| is)? (?:gone )?quiet|quiet customers|谁好久没订|谁很久没订|好久没订的|谁没来订"


def answer(text: str):
    """Owner AI / Telegram: "who is quiet?" / "谁好久没订了"."""
    import owner_ai
    if not re.search(QUIET_Q, text, re.I):
        return None
    lang = owner_ai.reply_lang(text)
    rows = quiet_now()
    if not rows:
        reply = {"zh": "老顾客都在正常下单。", "en": "Everyone is ordering as usual."}[lang]
    else:
        reply = "\n".join(lines(rows[:15], lang))
    return {"action": "answer", "topic": "quiet", "lang": lang, "reply": reply}
