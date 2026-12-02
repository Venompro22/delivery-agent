"""
GPS agent: a local, rule-based watcher (no external AI, no network inside a tick).

Every 10 s the background loop calls tick(): it builds ONE snapshot of the drivers, their
recent GPS points (the in-memory trail cache, rebuilt from driver_points on start), the open
orders and each driver's route, then runs every registered skill on it. Skills return Events;
events are de-duplicated (same driver + kind once per 10 min), stored in gps_events and the
important ones are sent to the owner on Telegram (English + Chinese).

Adding a skill = adding one file in gps_agent/skills/ that subclasses Skill with @register.
"""
from __future__ import annotations

import importlib
import json
import pkgutil
import re
import time
from dataclasses import dataclass, field

import db

DEDUP_S = 600                  # the same driver + kind is reported at most once per 10 min
POINTS_WINDOW_S = 900          # skills see the last 15 min of points
TELEGRAM_SEVERITIES = ("warn", "alert", "report")   # "info" events (e.g. arrivals) only go to the card
ONCE = float("inf")            # dedup_s for "once per order, ever"
TELEGRAM_MAX = 4000            # Telegram refuses messages over 4096 characters
BUTTONS = [("✅ Confirm / 确认", "ok"), ("✖ Cancel / 取消", "no")]
PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


@dataclass
class Event:
    driver_id: str
    kind: str
    severity: str                   # "info" | "warn" | "alert"
    message_en: str
    message_zh: str
    data: dict = field(default_factory=dict)
    demo: bool = False              # demo driver/orders: acted on, never stored or sent
    at: float = 0.0
    key: str = ""                   # de-duplication key (default: kind), e.g. "late_predicted:<order id>"
    dedup_s: float = DEDUP_S
    action: dict | None = None      # a suggestion: stored as an owner-AI preview, Confirm / Cancel buttons
    token: str = ""                 # set when the suggestion is stored
    on_sent: object = None          # called with True/False after run_tick sent it (Telegram said ok?)

    @property
    def dkey(self) -> str:
        return self.key or self.kind


@dataclass
class DriverState:
    id: str
    name: str
    lat: float | None
    lng: float | None
    located_at: float | None
    points: list                    # [(t, lat, lng, accuracy or None)], oldest first
    route: list                     # this driver's open orders, routed (sequence 1 = next stop)
    demo: bool = False

    @property
    def next_stop(self):
        return self.route[0] if self.route else None


@dataclass
class State:
    now: float
    drivers: dict                   # id -> DriverState
    open_orders: list


class Skill:
    """A skill looks at the snapshot and returns events. act() runs for each event it returned
    (before de-duplication), answer() lets a skill reply to an owner question.
    Lower `order` runs first in a tick (live_eta feeds the skills that read ETAs)."""
    name = "skill"
    order = 50

    def check(self, state: State, now: float) -> list:
        return []

    def act(self, event: Event) -> None:
        return None

    def answer(self, text: str, now: float):
        return None


REGISTRY: list = []


def register(cls):
    """Class decorator: one instance of every skill, in import order."""
    if not any(type(s) is cls for s in REGISTRY):
        REGISTRY.append(cls())
    return cls


def load_skills() -> list:
    """Import every module in gps_agent/skills (each registers itself)."""
    from gps_agent import skills
    for m in sorted(pkgutil.iter_modules(skills.__path__), key=lambda m: m.name):
        if not m.name.startswith("_"):
            importlib.import_module(f"gps_agent.skills.{m.name}")
    REGISTRY.sort(key=lambda s: (s.order, s.name))
    return REGISTRY


def skill(name: str):
    return next(s for s in load_skills() if s.name == name)


# ---------- What the customer views read (written by the arrival / live_eta skills) ----------
ARRIVED: dict = {}             # order id -> time the driver was confirmed at the door (30 s)
LIVE_ETA: dict = {}            # order id -> (eta epoch, computed at)
LIVE_ETA_FRESH_S = 60


def is_arrived(order_id: str) -> bool:
    return order_id in ARRIVED


def live_eta(order_id: str, now: float | None = None):
    """The ETA from the driver's real speed, or None (then the normal ETA is used)."""
    hit = LIVE_ETA.get(order_id)
    if hit and (now or time.time()) - hit[1] <= LIVE_ETA_FRESH_S:
        return hit[0]
    return None


def order_eta(o, now: float):
    """Best ETA for an open order: the driver's real speed (live_eta), else the routed ETA."""
    return live_eta(o.id, now) or o.eta_epoch


def is_late(o, now: float) -> bool:
    """Already past its promise."""
    return bool(o.promised_by) and o.promised_by <= now


def late_or_predicted(o, now: float) -> bool:
    """Past its promise, or its best ETA is after it."""
    eta = order_eta(o, now)
    return bool(o.promised_by) and (is_late(o, now) or (eta is not None and eta > o.promised_by))


# ---------- Snapshot ----------
_offline_geo = None


def offline_geo():
    """Straight-line distances only: a tick never calls a map API."""
    global _offline_geo
    if _offline_geo is None:
        from geo import GeoService
        _offline_geo = GeoService()
        _offline_geo.use_amap = _offline_geo.use_ors = False
    return _offline_geo


def is_demo_order(o, tag: str) -> bool:
    return (o.note or "").startswith(tag)


def build_state(now: float | None = None) -> State:
    import fileapp as app
    from models import Driver, OrderStatus
    from optimizer import optimize_route
    now = now or time.time()
    since = now - POINTS_WINDOW_S
    open_orders = [o for o in app.store.all() if o.status == OrderStatus.PENDING]
    by_driver = {}
    for o in open_orders:
        by_driver.setdefault(o.driver_id, []).append(o)

    def recent(key):
        return [p if len(p) == 4 else (*p, None) for p in app._TRAILS.get(key, ()) if p[0] >= since]

    drivers = {}
    for u in app.users.all():
        if u.get("role", "driver") != "driver" or u.get("status") != "approved":
            continue
        mine = by_driver.get(u["id"], [])
        start = Driver(name=u["name"], lat=u["lat"], lng=u["lng"]) if u.get("lat") is not None else app.driver
        route = optimize_route(start, mine, offline_geo(), start_time=now) if mine else []
        drivers[u["id"]] = DriverState(u["id"], u["name"], u.get("lat"), u.get("lng"), u.get("located_at"),
                                       recent(u["id"]), route,
                                       demo=bool(mine) and all(is_demo_order(o, app.DEMO_TAG) for o in mine))
    # The demo driver: the shop's default start point drives the unassigned demo orders.
    demo_orders = [o for o in by_driver.get(None, []) if is_demo_order(o, app.DEMO_TAG)]
    if demo_orders:
        route = optimize_route(app.driver, demo_orders, offline_geo(), start_time=now)
        drivers["default"] = DriverState("default", app.driver.name, app.driver.lat, app.driver.lng, None,
                                         recent("default"), route, demo=True)
    return State(now, drivers, open_orders)


# ---------- Events: de-duplication, storage, sending ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS gps_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    at         REAL NOT NULL,
    driver_id  TEXT NOT NULL,
    kind       TEXT NOT NULL,
    severity   TEXT NOT NULL,
    message_en TEXT NOT NULL,
    message_zh TEXT NOT NULL,
    data       TEXT NOT NULL DEFAULT '{}',
    dkey       TEXT
)
"""
INDEXES = ("CREATE INDEX IF NOT EXISTS gps_events_at ON gps_events (at)",                       # last N
           "CREATE INDEX IF NOT EXISTS gps_events_dkey ON gps_events (driver_id, dkey, at)")    # restart dedup


class EventStore:
    def __init__(self, path: str):
        self.path = path
        self.last = {}                       # (driver_id, dkey) -> last stored time (cache of the table)
        con = db.connect(path)
        try:
            con.execute(SCHEMA)
            if "dkey" not in {r[1] for r in con.execute("PRAGMA table_info(gps_events)")}:
                db.add_column(con, "gps_events", "dkey", "TEXT")      # migration: phase 1 tables
            con.execute("UPDATE gps_events SET dkey = kind WHERE dkey IS NULL")
            for ix in INDEXES:
                con.execute(ix)
            con.commit()
            # The whole de-dup index in one query, so a tick never asks the database per event.
            # ponytail: one row per driver+key ever seen; prune old gps_events if it ever gets large.
            for d, k, at in con.execute("SELECT driver_id, dkey, MAX(at) FROM gps_events GROUP BY driver_id, dkey"):
                self.last[(d, k)] = at
        finally:
            con.close()

    def last_at(self, driver_id: str, dkey: str) -> float | None:
        """When this driver + key was last stored, or None if never."""
        return self.last.get((driver_id, dkey))

    def recently(self, driver_id: str, dkey: str, now: float, window: float = DEDUP_S) -> bool:
        last = self.last_at(driver_id, dkey)
        return last is not None and now - last < window

    def add(self, e: Event) -> None:
        self.add_many([e])

    def add_many(self, events: list) -> None:
        """All of a tick's new events in one transaction."""
        if not events:
            return
        con = db.connect(self.path)
        try:
            con.executemany("INSERT INTO gps_events (at, driver_id, kind, severity, message_en, message_zh, data, "
                            "dkey) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            [(e.at, e.driver_id, e.kind, e.severity, e.message_en, e.message_zh,
                              json.dumps(e.data, ensure_ascii=False), e.dkey) for e in events])
            con.commit()
        finally:
            con.close()
        for e in events:
            self.last[(e.driver_id, e.dkey)] = e.at

    def recent(self, limit: int = 10) -> list:
        con = db.connect(self.path)
        try:
            rows = con.execute("SELECT at, driver_id, kind, severity, message_en, message_zh, data FROM gps_events "
                               "ORDER BY at DESC, id DESC LIMIT ?", (limit,)).fetchall()
        finally:
            con.close()
        keys = ("at", "driver_id", "kind", "severity", "message_en", "message_zh")
        return [{**dict(zip(keys, r, strict=False)), "data": json.loads(r[6] or "{}")} for r in rows]


_events = None


def event_store() -> EventStore:
    """gps_events in the same database as the orders (follows store.path for tests)."""
    global _events
    import os

    import fileapp as app
    path = getattr(app.store, "path", os.path.join(app.HERE, "orders.db"))
    if _events is None or _events.path != path:
        _events = EventStore(path)
    return _events


def telegram_text(e: Event) -> str:
    """English + Chinese, never a phone number (skills never put addresses in messages).
    The daily report is the shop's report, not a GPS alert: no prefix, a blank line between languages."""
    if e.kind in ("daily_report", "quiet_customers"):     # the shop's own messages, not GPS alerts
        return PHONE_RE.sub("", f"{e.message_en}\n\n{e.message_zh}")
    return PHONE_RE.sub("", f"📍 GPS agent: {e.message_en}\n{e.message_zh}")


def tick(now: float | None = None) -> list:
    """Run every skill once. Returns the new (stored) events that should go to Telegram;
    the caller sends them, so the network is never part of a tick."""
    now = now or time.time()
    state = build_state(now)
    store, out, new = event_store(), [], []
    for s in load_skills():
        for e in s.check(state, now) or []:
            e.at = e.at or now
            s.act(e)
            if e.demo:
                continue                     # demo drivers / demo orders: never stored or sent
            if store.recently(e.driver_id, e.dkey, now, e.dedup_s):
                continue
            if e.action:                     # a suggestion: the owner-AI preview/confirm flow runs it
                import fileapp as app
                e.token = app.pending_actions().put({**e.action, "summary": e.message_en})
                e.data = {**e.data, "token": e.token}     # the dashboard card finds the answer by it
            store.last[(e.driver_id, e.dkey)] = e.at      # de-dup within this tick too
            new.append(e)
            if e.severity in TELEGRAM_SEVERITIES:
                out.append(e)
    store.add_many(new)
    return out


def buttons(e: Event) -> list | None:
    """Telegram inline buttons for a suggestion (the same callback as owner-AI previews)."""
    return [{"text": t, "callback_data": f"{c}:{e.token}"} for t, c in BUTTONS] if e.token else None


def run_tick(send, now: float | None = None) -> None:
    """One background tick: the skills, then Telegram for whatever is new.
    send(text) for alerts, send(text, buttons) for suggestions; send returns True when Telegram said ok."""
    for e in tick(now):
        b, text = buttons(e), telegram_text(e)
        if len(text) > TELEGRAM_MAX:         # a long daily report: cut cleanly between sections / lines
            import alerts
            ok = all([send(part) for part in alerts.split_text(text, TELEGRAM_MAX)])
        elif b:
            ok = send(text, b)
            if isinstance(ok, dict) and ok.get("message_id"):   # closed later, when answered anywhere
                import fileapp as app
                app.pending_actions().set_msg(e.token, ok["message_id"])
        else:
            ok = send(text)
        if e.on_sent:
            e.on_sent(bool(ok))


def answer(text: str, now: float | None = None):
    """The first skill that recognises an owner question answers it (dict like owner_ai.answer)."""
    now = now or time.time()
    for s in load_skills():
        reply = s.answer(text, now)
        if reply:
            return reply
    return None
