"""stop_detector: a working driver has stood still for 10 min, away from all of their stops."""
from __future__ import annotations

from gps_agent.core import Event, Skill, register
from gps_agent.geometry import columns, dist_m

STILL_S = 600            # 10 minutes ...
STILL_M = 50             # ... within 50 m
AWAY_M = 150             # farther than this from every one of the driver's stops
FRESH_S = 60             # the phone must still be sending (else it is signal_guard's "lost")


@register
class StopDetector(Skill):
    name = "stop_detector"

    def check(self, state, now):
        out = []
        for d in state.drivers.values():
            if not d.route or d.lat is None or d.located_at is None or now - d.located_at > FRESH_S:
                continue
            # The cache keeps a point only when the position changes, so "still" = the point that
            # was current 10 min ago and every point since are all close to where the driver is now.
            before = [p for p in d.points if p[0] <= now - STILL_S]
            if not before:
                continue                     # not watched for 10 min yet
            _, lat, lng, _ = columns([before[-1]] + [p for p in d.points if p[0] > now - STILL_S])
            if dist_m(d.lat, d.lng, lat, lng).max() > STILL_M:
                continue
            nearest = float(dist_m(d.lat, d.lng, [o.lat for o in d.route], [o.lng for o in d.route]).min())
            if nearest > AWAY_M:
                mins = int((now - before[-1][0]) // 60)
                out.append(Event(d.id, "stopped", "warn",
                                 f"{d.name}: stopped for {mins} min, {nearest:.0f} m from the nearest stop "
                                 f"({len(d.route)} open orders)",
                                 f"{d.name}：已停留 {mins} 分钟，离最近的送货点 {nearest:.0f} 米"
                                 f"（{len(d.route)} 单未送）",
                                 {"minutes": mins, "nearest_stop_m": round(nearest)}, demo=d.demo))
        return out
