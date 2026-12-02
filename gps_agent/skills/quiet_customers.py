"""quiet_customers: once a day at 10:00 shop time, Telegram to the owner with the regulars who went quiet
(customers.quiet_now: real orders, no open order, no active repeat order). Same scheduling as the 22:00
daily report: the day is claimed with a 10 min lease in gps_reports (key "quiet:<day>"), retried until
midnight, marked sent only when Telegram answers ok. A customer is never in the list twice within 7 days
(quiet_sent: phone -> last time they were in a sent list). Nothing to say = no message."""
from __future__ import annotations

import time

import db
from gps_agent.core import Event, Skill, register
from gps_agent.skills.daily_report import RETRY_S, _path, claim, mark_sent

HOUR = 10
AGAIN_S = 7 * 86400
SENT = "CREATE TABLE IF NOT EXISTS quiet_sent (phone TEXT PRIMARY KEY, at REAL NOT NULL)"


def recently_sent(now: float) -> set:
    """Phones that were in a list sent less than 7 days ago."""
    db.ensure_tables(_path(), SENT)
    con = db.connect(_path())
    try:
        rows = con.execute("SELECT phone FROM quiet_sent WHERE at > ?", (now - AGAIN_S,)).fetchall()
    finally:
        con.close()
    return {r[0] for r in rows}


def remember(phones: list, now: float) -> None:
    db.ensure_tables(_path(), SENT)
    con = db.connect(_path())
    try:
        with con:
            for p in phones:
                con.execute("DELETE FROM quiet_sent WHERE phone = ?", (p,))
                con.execute("INSERT INTO quiet_sent (phone, at) VALUES (?, ?)", (p, now))
    finally:
        con.close()


def todays_list(now: float) -> list:
    import customers
    seen = recently_sent(now)
    return [c for c in customers.quiet_now(now) if c["phone"] not in seen]


@register
class QuietCustomers(Skill):
    name = "quiet_customers"
    order = 91

    def __init__(self):
        self.wait = (None, 0.0)              # (day, time): skip the database until then (or for good: inf)

    def check(self, state, now):
        import customers
        lt = time.localtime(now)
        day = time.strftime("%Y-%m-%d", lt)
        key = f"quiet:{day}"
        if lt.tm_hour < HOUR or (self.wait[0] == day and now < self.wait[1]):
            return []
        self.wait = (day, now + RETRY_S)
        if not claim(key, now):
            return []                        # sent already, or another worker / attempt holds the lease
        rows = todays_list(now)
        if not rows:
            mark_sent(key)                   # nobody new is quiet today: no message
            self.wait = (day, float("inf"))
            return []
        en = ("🔕 Quiet customers (Dashboard → Quiet customers → Copy reminder):\n"
              + "\n".join(customers.lines(rows, "en")))
        zh = "🔕 好久没订的老顾客（调度台 → 复制提醒）：\n" + "\n".join(customers.lines(rows, "zh"))
        phones = [c["phone"] for c in rows]
        return [Event("all", "quiet_customers", "report", en, zh, {"day": day, "count": len(rows)},
                      key=key, dedup_s=0, on_sent=lambda ok: self.sent(key, day, phones, ok, now))]

    def sent(self, key, day, phones, ok, now):
        if ok:
            mark_sent(key)
            remember(phones, now)
            self.wait = (day, float("inf"))
