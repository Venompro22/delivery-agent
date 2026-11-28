"""reroute: a driver has 2+ late (or predicted-late) orders and a different stop order would put
at least one more on time, or cut 10+ min of total lateness. Suggested with Confirm / Cancel;
nothing changes until the owner confirms (owner AI flow, kind "reroute")."""
from __future__ import annotations

from dataclasses import replace
from itertools import permutations

from gps_agent.core import Event, Skill, event_store, late_or_predicted, offline_geo, register

MIN_SAVED_MIN = 10
MAX_PERMUTE = 5          # up to 5 stops: try every order (120); more: deadline-first vs today's order


def evaluate(start, seq, now):
    """(late orders, minutes late in total, finish time) for this exact stop order, with the
    existing optimizer's ETAs: the stops are ranked, so optimize_route keeps them in this order."""
    from optimizer import optimize_route
    route = optimize_route(start, [replace(o, route_rank=i) for i, o in enumerate(seq)], offline_geo(),
                           start_time=now)
    late = [max(0.0, (o.eta_epoch - o.promised_by) / 60) for o in route if o.promised_by]
    return sum(1 for m in late if m > 0), sum(late), route[-1].eta_epoch if route else now


def candidates(route):
    if len(route) <= MAX_PERMUTE:
        return (list(p) for p in permutations(route))
    deadline_first = sorted(route, key=lambda o: (o.promised_by is None, o.promised_by or 0))
    return iter([deadline_first])


@register
class Reroute(Skill):
    name = "reroute"
    order = 30

    def check(self, state, now):
        import fileapp as app
        from models import Driver
        out = []
        for d in state.drivers.values():
            if d.demo or d.id == "default" or sum(late_or_predicted(o, now) for o in d.route) < 2:
                continue
            if event_store().recently(d.id, "reroute", now):
                continue                     # suggested a moment ago: do not redo the work every tick
            start = Driver(name=d.name, lat=d.lat, lng=d.lng) if d.lat is not None else app.driver
            cur = evaluate(start, d.route, now)
            best, best_score = None, cur
            for seq in candidates(d.route):
                score = evaluate(start, seq, now)
                # fewer late orders, then fewer minutes late, then the earlier finish
                if (score[0], round(score[1], 1), score[2]) < (best_score[0], round(best_score[1], 1), best_score[2]):
                    best, best_score = seq, score
            if not best or not (best_score[0] < cur[0] or cur[1] - best_score[1] >= MIN_SAVED_MIN):
                continue
            ids = [o.id for o in best]
            on_time, saved = cur[0] - best_score[0], round(cur[1] - best_score[1])
            path = " → ".join(ids)
            out.append(Event(d.id, "reroute", "warn",
                             f"Suggestion: reroute {d.name} as {path} "
                             f"({on_time} more on time, {saved} min less late in total)",
                             f"建议：{d.name} 改为按 {path} 送货（多 {on_time} 单准时，总共少晚 {saved} 分钟）",
                             {"sequence": ids, "more_on_time": on_time, "saved_min": saved},
                             action={"kind": "reroute", "driver_id": d.id, "sequence": ids, "lang": "en"}))
        return out
