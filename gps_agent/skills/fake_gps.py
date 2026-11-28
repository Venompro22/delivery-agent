"""fake_gps: positions no phone in a car could produce (teleports, ruler-straight robot tracks)."""
from __future__ import annotations

import numpy as np

from gps_agent.core import Event, Skill, register
from gps_agent.geometry import columns, dist_m, local_xy

MAX_KMH = 150              # faster than this between two points (after accuracy slack) = a jump
JUMP_WINDOW_S = 300
LINE_MIN_POINTS = 20       # a "robot" track: this many points ...
LINE_MIN_M = 300           # ... over at least 300 m ...
LINE_MAX_DEV_M = 0.3       # ... none of them more than 30 cm off one straight line ...
                           # ... and the very same accuracy on every point


@register
class FakeGps(Skill):
    name = "fake_gps"

    def check(self, state, now):
        out = []
        for d in state.drivers.values():
            pts = [p for p in d.points if p[0] >= now - JUMP_WINDOW_S]
            if len(pts) >= 2:
                t, lat, lng, acc = columns(pts)
                dt = np.diff(t)
                slack = np.nan_to_num(acc[:-1]) + np.nan_to_num(acc[1:])
                d_m = np.maximum(0, dist_m(lat[:-1], lng[:-1], lat[1:], lng[1:]) - slack)
                ok = dt >= 1
                kmh = np.where(ok, d_m / np.where(ok, dt, 1) * 3.6, 0)
                if kmh.max() > MAX_KMH:
                    out.append(Event(d.id, "fake_jump", "alert",
                                     f"{d.name}: impossible GPS jump ({kmh.max():.0f} km/h between two points)",
                                     f"{d.name}：GPS 位置异常跳动（两点之间 {kmh.max():.0f} 公里/小时）",
                                     {"kmh": round(float(kmh.max()))}, demo=d.demo))
                    continue
            if len(d.points) >= LINE_MIN_POINTS:
                t, lat, lng, acc = columns(d.points)
                if np.isnan(acc).any() or np.ptp(acc) > 0:
                    continue                 # real phones report a changing accuracy
                x, y = local_xy(lat, lng)
                length = float(np.hypot(x[-1], y[-1]))
                if length < LINE_MIN_M:
                    continue
                dev = np.abs(x * y[-1] - y * x[-1]) / length       # distance to the first→last line
                if dev.max() < LINE_MAX_DEV_M:
                    out.append(Event(d.id, "fake_line", "alert",
                                     f"{d.name}: GPS looks simulated ({len(d.points)} points on a perfect line, "
                                     f"same accuracy)",
                                     f"{d.name}：GPS 疑似模拟（{len(d.points)} 个点完全在一条直线上，误差值不变）",
                                     {"points": len(d.points)}, demo=d.demo))
        return out
