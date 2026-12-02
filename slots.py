"""Delivery time slots: the ones a customer can still pick, and checking the one they sent.
Times are shop-local (the app runs in SHOP_TZ); time.time() is the clock, so tests can move it."""
from __future__ import annotations

import time
from datetime import datetime, timedelta

import settings

LEAD_MINUTES = 30          # a slot must start at least this long from now
DAYS = 2                   # today and tomorrow
TAKEN = "That delivery time is no longer available, please pick another / 该配送时间已不可选，请重新选择"


def _now() -> datetime:
    return datetime.fromtimestamp(time.time())


def choices(s: dict, now: datetime | None = None) -> list[dict]:
    """[{'day': '2026-12-03', 'start': '14:00', 'end': '17:00', 'today': True}, ...]; [] when slots are off."""
    if not s.get("slots_on"):
        return []
    slots, error = settings.parse_slots(s.get("slots", ""))
    if error:
        return []
    now = now or _now()
    out = []
    for offset in range(DAYS):
        day = now.date() + timedelta(days=offset)
        for start, end in slots:
            begins = datetime.combine(day, datetime.strptime(start, "%H:%M").time())
            if begins - now >= timedelta(minutes=LEAD_MINUTES):
                out.append({"day": day.isoformat(), "start": start, "end": end, "today": offset == 0})
    return out


def check(body: dict, s: dict, now: datetime | None = None) -> tuple[dict | None, str | None]:
    """The slot the customer sent: ({}, None) = as soon as possible; (slot fields, None); or (None, error).
    Only a slot from choices() is accepted, so an old page or a made-up time is refused."""
    day = str(body.get("slot_day") or "").strip()
    start = str(body.get("slot_start") or "").strip()
    if not day and not start:
        return {}, None
    for c in choices(s, now):
        if c["day"] == day and c["start"] == start:
            return {"slot_day": day, "slot_start": start, "slot_end": c["end"]}, None
    return None, TAKEN


def label(order) -> str:
    """' · 🕒 2026-12-03 14:00-17:00' for a chosen slot, '' for as soon as possible."""
    return f" · 🕒 {order.slot_day} {order.slot_start}-{order.slot_end}" if order.slot_day else ""
