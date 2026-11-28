"""reassign: a late (or predicted-late) order would be reached 10+ min sooner by another approved
driver with fresh GPS and fewer open orders. Suggested with Confirm / Cancel (kind "reassign").
An order the driver already has in hand (they are at its door) is never moved."""
from __future__ import annotations

from gps_agent.core import ARRIVED, Event, Skill, late_or_predicted, order_eta, register
from gps_agent.geometry import dist_m
from gps_agent.skills.live_eta import average_kmh

MIN_SAVED_MIN = 10
FRESH_S = 300            # the other driver's GPS must be this recent
FALLBACK_KMH = 25        # their speed when they have not driven enough lately
IN_HAND_M = 150          # the current driver this close to the order, as their next stop: handing it over


def in_hand(order, next_stop_id, lat, lng) -> bool:
    """The driver is at this order's door (their next stop), or the arrival skill says so."""
    if order.id in ARRIVED:
        return True
    return (order.id == next_stop_id and lat is not None
            and float(dist_m(lat, lng, order.lat, order.lng)) <= IN_HAND_M)


@register
class Reassign(Skill):
    name = "reassign"
    order = 40

    def check(self, state, now):
        out = []
        others = [b for b in state.drivers.values()
                  if not b.demo and b.id != "default" and b.lat is not None
                  and b.located_at is not None and now - b.located_at <= FRESH_S]
        for d in state.drivers.values():
            if d.demo or d.id == "default":
                continue
            nxt = d.next_stop.id if d.next_stop else None
            for o in d.route:
                eta = order_eta(o, now)
                if eta is None or not late_or_predicted(o, now) or in_hand(o, nxt, d.lat, d.lng):
                    continue
                mine_min = max(0.0, (eta - now) / 60)
                best = None
                for b in others:
                    if b.id == d.id or len(b.route) >= len(d.route):
                        continue
                    kmh = average_kmh(b.points, now) or FALLBACK_KMH
                    their_min = float(dist_m(b.lat, b.lng, o.lat, o.lng)) / 1000 / kmh * 60
                    if mine_min - their_min >= MIN_SAVED_MIN and (not best or their_min < best[1]):
                        best = (b, their_min)
                if not best:
                    continue
                b, their_min = best
                saved = round(mine_min - their_min)
                out.append(Event(d.id, "reassign", "warn",
                                 f"Suggestion: move order {o.id} from {d.name} to {b.name} "
                                 f"(about {saved} min sooner)",
                                 f"建议：把订单 {o.id} 从 {d.name} 改给 {b.name}（大约早 {saved} 分钟送到）",
                                 {"order_id": o.id, "to_driver": b.id, "saved_min": saved},
                                 key=f"reassign:{o.id}",
                                 action={"kind": "reassign", "order_id": o.id, "from_driver": d.id,
                                         "to_driver": b.id, "lang": "en"}))
        return out
