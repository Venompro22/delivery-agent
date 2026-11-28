"""late_predictor: the driver's real speed says an order will miss its promise. Once per order.
Orders already past their promise are the minute watch's job, so they are skipped here."""
from __future__ import annotations

import math

from gps_agent.core import ONCE, Event, Skill, is_late, live_eta, register


@register
class LatePredictor(Skill):
    name = "late_predictor"
    order = 20

    def check(self, state, now):
        out = []
        for d in state.drivers.values():
            for o in d.route:
                eta = live_eta(o.id, now)            # phase 1 live ETA only (the model ETA is the watch's)
                if not o.promised_by or eta is None or is_late(o, now) or eta <= o.promised_by:
                    continue
                mins = math.ceil((eta - o.promised_by) / 60)
                out.append(Event(d.id, "late_predicted", "warn",
                                 f"{d.name}: order {o.id} will be about {mins} min late at the current speed",
                                 f"{d.name}：按现在的速度，订单 {o.id} 大约会晚 {mins} 分钟",
                                 {"order_id": o.id, "minutes_late": mins},
                                 demo=d.demo, key=f"late_predicted:{o.id}", dedup_s=ONCE))
        return out
