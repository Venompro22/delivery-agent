"""live_eta: ETAs from the driver's real average speed over the last 10 min.
Without enough recent driving (or a silly speed) the normal ETA model stays in charge."""
from __future__ import annotations

from gps_agent.core import LIVE_ETA, Skill, register
from gps_agent.geometry import path_m

WINDOW_S = 600
MIN_SPAN_S = 300         # at least 5 min of points ...
MIN_KMH, MAX_KMH = 5, 80   # ... and a believable city speed


def average_kmh(points, now):
    pts = [p for p in points if p[0] >= now - WINDOW_S]
    if len(pts) < 2 or pts[-1][0] - pts[0][0] < MIN_SPAN_S:
        return None
    kmh = path_m(pts) / (pts[-1][0] - pts[0][0]) * 3.6
    return kmh if MIN_KMH <= kmh <= MAX_KMH else None


@register
class LiveEta(Skill):
    name = "live_eta"
    order = 10                               # first: late_predictor / reroute / reassign read its ETAs

    def check(self, state, now):
        seen = set()
        for d in state.drivers.values():
            kmh = average_kmh(d.points, now)
            if not kmh:
                continue
            elapsed_min = 0.0
            for o in d.route:                # route order, legs from the snapshot's routing
                elapsed_min += (o.leg_distance_km or 0) / kmh * 60
                LIVE_ETA[o.id] = (now + elapsed_min * 60, now)
                seen.add(o.id)
                elapsed_min += o.service_minutes
        for oid in [k for k in LIVE_ETA if k not in seen]:
            LIVE_ETA.pop(oid, None)          # no live speed any more: back to the ETA model
        return []
