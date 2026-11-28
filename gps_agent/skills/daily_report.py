"""daily_report: once a day at 22:00 shop time (the app runs in SHOP_TZ), one message with each
driver's day: km driven, minutes stopped away from stops, deliveries, on-time %, late orders with
the agent's reason when it saw one. The day is claimed in gps_reports first, so a restart (or a
second worker) never sends it twice. Days without any activity are skipped."""
from __future__ import annotations

import os
import time

import db
from gps_agent.core import Event, Skill, register
from gps_agent.geometry import dist_m

REPORT_HOUR = 22
STILL_M = 50             # two points this close ...
STILL_MIN_S = 120        # ... this far apart in time = standing there
AWAY_M = 150             # farther than this from every stop of the day = "away from stops"
MAX_GAP_S = 3600         # ponytail: a gap can also be the phone switched off; count at most 1 h of it
REASONS = (("off_route", "off route", "偏离路线"), ("stopped", "long stop", "长时间停留"),
           ("gps_lost", "GPS lost", "GPS 信号丢失"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS gps_reports (
    day     TEXT PRIMARY KEY,
    at      REAL NOT NULL,
    sent    INTEGER NOT NULL DEFAULT 0
)
"""


def _path():
    import fileapp as app
    return getattr(app.store, "path", os.path.join(app.HERE, "orders.db"))


def claim(day: str, now: float) -> bool:
    """True only for the first caller for this day (the primary key makes it atomic)."""
    con = db.connect(_path())
    try:
        con.execute(SCHEMA)
        n = con.execute("INSERT OR IGNORE INTO gps_reports (day, at, sent) VALUES (?, ?, 0)", (day, now)).rowcount
        con.commit()
    finally:
        con.close()
    return n == 1


def mark_sent(day: str) -> None:
    con = db.connect(_path())
    try:
        con.execute("UPDATE gps_reports SET sent = 1 WHERE day = ?", (day,))
        con.commit()
    finally:
        con.close()


def reason_for(driver_id, start, end):
    """The first known cause (off route > long stop > GPS lost) the agent logged for this driver."""
    con = db.connect(_path())
    try:
        kinds = {r[0] for r in con.execute("SELECT DISTINCT kind FROM gps_events WHERE driver_id = ? "
                                           "AND at >= ? AND at <= ?", (driver_id, start, end)).fetchall()}
    except Exception:
        kinds = set()                        # no gps_events table yet
    finally:
        con.close()
    return next(((en, zh) for k, en, zh in REASONS if k in kinds), None)


def stopped_minutes(points, stops) -> float:
    """Minutes standing still farther than AWAY_M from all of the day's stops."""
    total = 0.0
    for (t1, la1, ln1), (t2, la2, ln2) in zip(points, points[1:], strict=False):
        if t2 - t1 >= STILL_MIN_S and float(dist_m(la1, ln1, la2, ln2)) < STILL_M and \
                all(float(dist_m(la1, ln1, o.lat, o.lng)) > AWAY_M for o in stops):
            total += min(t2 - t1, MAX_GAP_S)
    return total / 60


def build(start: float, now: float):
    """(english, chinese) report text, or None when nobody did anything today."""
    import fileapp as app
    from gps_agent.skills.questions import km_by_driver
    from models import OrderStatus
    rows = app.point_store().since(start)
    km = km_by_driver(rows)
    pts = {}
    for r in rows:
        pts.setdefault(r[0], []).append((r[1], r[2], r[3]))
    orders = [o for o in app.store.all() if not (o.note or "").startswith(app.DEMO_TAG)]
    day = time.strftime("%Y-%m-%d", time.localtime(start))
    en, zh = [f"📊 Daily report {day}"], [f"📊 {day} 日报"]
    for u in app.users.all():
        if u.get("role", "driver") != "driver" or u.get("status") != "approved":
            continue
        mine = [o for o in orders if o.driver_id == u["id"]]
        done = [o for o in mine if o.status == OrderStatus.DELIVERED and (o.delivered_at or 0) >= start]
        stops = [o for o in mine if o in done or o.status == OrderStatus.PENDING]
        dist, still = km.get(u["id"], 0.0), stopped_minutes(pts.get(u["id"], []), stops)
        promised = [o for o in done if o.promised_by]
        late = [o for o in promised if o.delivered_at > o.promised_by] + \
               [o for o in mine if o.status == OrderStatus.PENDING and o.promised_by and o.promised_by < now]
        if not done and dist < 0.05 and not late:
            continue                         # no activity for this driver today
        on_time = f"{round(100 * (len(promised) - len([o for o in late if o in done])) / len(promised))}%" \
            if promised else None
        late_en, late_zh = [], []
        for o in late:
            why = reason_for(u["id"], o.created_at, o.delivered_at or now)
            late_en.append(f"order {o.id}" + (f" ({why[0]})" if why else ""))
            late_zh.append(f"订单 {o.id}" + (f"（{why[1]}）" if why else ""))
        en.append(f"• {u['name']}: {dist:.1f} km, stopped {still:.0f} min away from stops, {len(done)} deliveries, "
                  f"on time {on_time or 'n/a'}" + (f"; late: {', '.join(late_en)}" if late_en else ""))
        zh.append(f"• {u['name']}：{dist:.1f} 公里，离开送货点停留 {still:.0f} 分钟，送达 {len(done)} 单，"
                  f"准时率 {on_time or '无'}" + (f"；迟到：{'、'.join(late_zh)}" if late_zh else ""))
    return ("\n".join(en), "\n".join(zh)) if len(en) > 1 else None


@register
class DailyReport(Skill):
    name = "daily_report"
    order = 90

    def __init__(self):
        self.done_day = None                 # in memory: after the claim, later ticks cost nothing

    def check(self, state, now):
        lt = time.localtime(now)
        day = time.strftime("%Y-%m-%d", lt)
        if lt.tm_hour < REPORT_HOUR or self.done_day == day:
            return []
        self.done_day = day
        if not claim(day, now):
            return []                        # already sent (or skipped) before a restart
        start = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
        text = build(start, now)
        if not text:
            return []                        # a day without activity: nothing to send
        return [Event("all", "daily_report", "report", text[0], text[1], {"day": day},
                      key=f"daily_report:{day}", dedup_s=0)]

    def act(self, event):
        mark_sent(event.data["day"])
