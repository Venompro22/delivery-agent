"""arrival: the driver has been at the next stop for 30 s → the customer's live view says "arrived"."""
from __future__ import annotations

from gps_agent.core import ARRIVED, Event, Skill, register

DWELL_S = 30


@register
class Arrival(Skill):
    name = "arrival"

    def __init__(self):
        self.near_since = {}                 # order id -> first tick the driver was at the door

    def check(self, state, now):
        import fileapp as app
        from routes import customer
        out, nexts = [], set()
        for d in state.drivers.values():
            o = d.next_stop
            if not o or d.id == "default":
                continue
            nexts.add(o.id)
            if not customer.driver_has_arrived(o, o, now=now):    # same rule as the tracking page
                self.near_since.pop(o.id, None)
                ARRIVED.pop(o.id, None)                      # left again without delivering
                continue
            since = self.near_since.setdefault(o.id, now)
            if now - since >= DWELL_S and o.id not in ARRIVED:
                out.append(Event(d.id, "arrived", "info",
                                 f"{d.name} arrived at the next stop (order {o.id})",
                                 f"{d.name} 已到达下一站（订单 {o.id}）",
                                 {"order_id": o.id}, demo=d.demo or (o.note or "").startswith(app.DEMO_TAG)))
        for oid in list(ARRIVED):            # delivered, cancelled or no longer next: forget
            if oid not in nexts:
                ARRIVED.pop(oid, None)
                self.near_since.pop(oid, None)
        return out

    def act(self, event):
        ARRIVED[event.data["order_id"]] = event.at
