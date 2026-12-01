"""signal_guard: the driver's GPS is lost, weak, or frozen (same exact coordinates)."""
from __future__ import annotations

from gps_agent.core import Event, Skill, register

LOST_S = 60              # no point for 60 s
LOST_MAX_S = 7200        # ... but not "never sent GPS today"
WEAK_ACC_M = 50          # accuracy worse than this ...
WEAK_FOR_S = 120         # ... for 2 minutes
FROZEN_S = 300           # exactly the same coordinates for 5 min while on a delivery run
# A phone that is simply standing still (at home, waiting at a door) also repeats the same
# position, so "frozen" is only an info line on the dashboard card, once per still period.
# Telegram alerts for a driver who stopped come from stop_detector, which knows the stops.


@register
class SignalGuard(Skill):
    name = "signal_guard"

    def __init__(self):
        self.same = {}                       # driver id -> (lat, lng, since)
        self.told = {}                       # driver id -> "since" already reported (once per still period)

    def check(self, state, now):
        out = []
        for d in state.drivers.values():
            if not d.route or d.lat is None or d.located_at is None:
                self.same.pop(d.id, None)    # not working, or never sent GPS: nothing to watch
                continue
            age = now - d.located_at
            if LOST_S < age < LOST_MAX_S:
                out.append(Event(d.id, "gps_lost", "alert",
                                 f"{d.name}: no GPS for {int(age)} s ({len(d.route)} open orders)",
                                 f"{d.name}：{int(age)} 秒没有 GPS 信号（{len(d.route)} 单未送）",
                                 {"age_s": int(age)}, demo=d.demo))
                continue
            recent = [p for p in d.points if p[0] >= now - WEAK_FOR_S - 30]
            if (recent and recent[-1][0] - recent[0][0] >= WEAK_FOR_S - 5
                    and all(p[3] is not None and p[3] > WEAK_ACC_M for p in recent)):
                worst = max(p[3] for p in recent)
                out.append(Event(d.id, "gps_weak", "warn",
                                 f"{d.name}: weak GPS for 2 min (accuracy up to {worst:.0f} m)",
                                 f"{d.name}：GPS 信号弱已 2 分钟（误差最大 {worst:.0f} 米）",
                                 {"accuracy_m": round(worst)}, demo=d.demo))
            here, prev = (d.lat, d.lng), self.same.get(d.id)
            if not prev or (prev[0], prev[1]) != here:
                self.same[d.id] = (d.lat, d.lng, now)
            elif now - prev[2] >= FROZEN_S and self.told.get(d.id) != prev[2]:
                self.told[d.id] = prev[2]
                out.append(Event(d.id, "gps_frozen", "info",
                                 f"{d.name}: GPS frozen, identical position for {int((now - prev[2]) // 60)} min",
                                 f"{d.name}：GPS 卡住了，{int((now - prev[2]) // 60)} 分钟位置完全不变",
                                 {"since": prev[2]}, demo=d.demo))
        return out
