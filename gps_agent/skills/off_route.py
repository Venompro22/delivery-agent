"""off_route: the driver is moving but keeps getting farther from their next stop."""
from __future__ import annotations

import numpy as np

from gps_agent.core import Event, Skill, register
from gps_agent.geometry import columns, dist_m, path_m

WINDOW_S = 180           # 3 minutes ...
MIN_KMH = 8              # ... of real movement ...
GROWN_M = 500            # ... and now 500 m+ farther than the closest point of the window
NOISE_M = 20             # a few metres back and forth is GPS noise, not "getting closer"
AT_STOP_M = 80           # at any of their stops (same distance as "arrived"): never off route


@register
class OffRoute(Skill):
    name = "off_route"

    def check(self, state, now):
        out = []
        for d in state.drivers.values():
            nxt = d.next_stop
            pts = [p for p in d.points if p[0] >= now - WINDOW_S]
            if not nxt or len(pts) < 3 or pts[-1][0] - pts[0][0] < WINDOW_S - 10:
                continue
            t, lat, lng, _ = columns(pts)
            if path_m(pts) / (t[-1] - t[0]) * 3.6 <= MIN_KMH:
                continue
            here = (lat[-1], lng[-1])
            if min(float(dist_m(here[0], here[1], o.lat, o.lng)) for o in d.route) <= AT_STOP_M:
                continue
            to_next = dist_m(lat, lng, nxt.lat, nxt.lng)
            if np.all(np.diff(to_next) > -NOISE_M) and to_next[-1] - to_next.min() >= GROWN_M:
                grown = float(to_next[-1] - to_next.min())
                out.append(Event(d.id, "off_route", "alert",
                                 f"{d.name} looks off route: {grown:.0f} m farther from the next stop "
                                 f"(order {nxt.id}) in 3 min",
                                 f"{d.name} 可能走错路了：3 分钟内离下一站（订单 {nxt.id}）远了 {grown:.0f} 米",
                                 {"order_id": nxt.id, "grown_m": round(grown)}, demo=d.demo))
        return out
