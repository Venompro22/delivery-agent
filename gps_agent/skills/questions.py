"""questions: owner questions answered from GPS — "where is <driver>", "who is closest to <order>",
"who drove the most today". Same reply-language rule as the rest of the owner AI."""
from __future__ import annotations

import re
from datetime import datetime
from html import escape

import numpy as np

from gps_agent.core import Skill, register
from gps_agent.geometry import dist_m

WHERE = re.compile(r"\bwhere(?:'s| is| are)\s+([^?？\n]+?)\s*(?:[?？]|$)|^([^?？\n]+?)\s*(?:现在)?在哪(?:里|儿)?", re.I)
CLOSEST = re.compile(r"\b(?:who(?:'s| is)?\s+)?(?:closest|nearest)(?:\s+driver)?\s+to\s+([^?？\n]+?)\s*(?:[?？]|$)"
                     r"|谁离(.+?)最近|离(.+?)最近的(?:司机|是谁)", re.I)
MOST = re.compile(r"\b(?:who\s+)?(?:drove|driven|drive)\s+(?:the\s+)?(?:most|farthest|furthest)"
                  r"|\bmost\s+(?:km|kilometers|kilometres|distance)\b"
                  r"|谁(?:今天)?(?:跑|开|骑)得?(?:最多|最远)|(?:跑|开|骑)(?:得)?最多|里程最多|公里最多", re.I)
FRESH_S = 600            # an older position is too old for "closest"
MAX_SEGMENT_KMH = 150    # GPS jumps do not count as kilometres driven

L = {
    "where": {"en": "{name}: {age} ago. {orders} open orders{nxt}.",
              "zh": "{name}：{age}前。未送订单 {orders} 单{nxt}。"},
    "map": {"en": "📍 Open in map", "zh": "📍 在地图上查看"},
    "where_next": {"en": "; next stop {customer} ({km:.1f} km away)",
                   "zh": "；下一站 {customer}（距离 {km:.1f} 公里）"},
    "where_none": {"en": "{name} has not sent a GPS position yet.", "zh": "{name} 还没有发送 GPS 位置。"},
    "closest_head": {"en": "Closest to {target}:", "zh": "离 {target} 最近的司机："},
    "closest_line": {"en": "• {name}: {km:.1f} km (GPS {age} ago)", "zh": "• {name}：{km:.1f} 公里（GPS {age}前）"},
    "closest_none": {"en": "No driver has a fresh GPS position right now.", "zh": "现在没有司机有最新的 GPS 位置。"},
    "no_target": {"en": "I can't find an order or customer called \"{target}\".",
                  "zh": "找不到叫“{target}”的订单或客户。"},
    "most_head": {"en": "Distance driven today:", "zh": "今天的行驶里程："},
    "most_line": {"en": "• {name}: {km:.1f} km", "zh": "• {name}：{km:.1f} 公里"},
    "most_none": {"en": "No driver has GPS points today yet.", "zh": "今天还没有司机的 GPS 记录。"},
    "owner": {"en": "You (owner)", "zh": "你（店主）"},
}


def map_link(lat, lng, name):
    """Gaode (Amap) link that opens the app or the web map; the points are raw phone GPS (WGS-84)."""
    from urllib.parse import quote
    return (f"https://uri.amap.com/marker?position={lng:.6f},{lat:.6f}"
            f"&name={quote(str(name))}&coordinate=wgs84&callnative=1")


def lang_without(text, name, owner_ai):
    """Reply language from the question itself, not from the name in it:
    "who is closest to 李娜?" is an English question."""
    rest = text.replace(name, " ") if name else text
    return owner_ai.reply_lang(rest)


def _age(seconds, lang):
    s = max(0, int(seconds))
    if s < 60:
        return f"{s} 秒" if lang == "zh" else f"{s} s"
    return f"{s // 60} 分钟" if lang == "zh" else f"{s // 60} min"


def km_by_driver(rows) -> dict:
    """rows [(driver_id, ts, lat, lng, ...)] in time order → {driver_id: km}, jumps ignored."""
    by = {}
    for r in rows:
        by.setdefault(r[0], []).append((r[1], r[2], r[3]))
    out = {}
    for uid, pts in by.items():
        if len(pts) < 2:
            out[uid] = 0.0                       # GPS on but standing still: 0 km, not "no GPS"
            continue
        a = np.array(pts, dtype=float)
        d = dist_m(a[:-1, 1], a[:-1, 2], a[1:, 1], a[1:, 2])
        dt = np.maximum(np.diff(a[:, 0]), 1e-6)
        out[uid] = float(d[d / dt * 3.6 <= MAX_SEGMENT_KMH].sum()) / 1000
    return out


@register
class Questions(Skill):
    name = "questions"

    def answer(self, text, now):
        import fileapp as app
        import owner_ai
        lang = owner_ai.reply_lang(text)
        drivers = [u for u in app.users.all() if u.get("role", "driver") == "driver" and u.get("status") == "approved"]

        def reply(topic, body):
            return {"action": "answer", "topic": topic, "lang": lang, "reply": body}

        if MOST.search(text):
            midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
            km = km_by_driver(app.point_store().since(midnight))
            names = {u["id"]: u["name"] for u in drivers}
            names["default"] = L["owner"][lang]       # the owner's own GPS when they deliver themselves
            ranked = sorted(((k, names[u]) for u, k in km.items() if u in names), reverse=True)
            if not ranked:
                return reply("gps_most", L["most_none"][lang])
            lines = [L["most_head"][lang]] + [L["most_line"][lang].format(name=n, km=k) for k, n in ranked[:5]]
            return reply("gps_most", "\n".join(lines))

        m = CLOSEST.search(text)
        if m:
            target = next(g for g in m.groups() if g).strip(" ?？\"'“”")
            lang = lang_without(text, target, owner_ai)
            t = target.lower()
            orders = sorted(app.store.all(), key=lambda o: (not o.is_open, -o.created_at))
            o = next((o for o in orders if o.id.lower() == t), None) or \
                next((o for o in orders if t and t in (o.customer_name or "").lower()), None)
            if not o:
                return reply("gps_closest", L["no_target"][lang].format(target=target))
            fresh = [(float(dist_m(u["lat"], u["lng"], o.lat, o.lng)) / 1000, u) for u in drivers
                     if u.get("lat") is not None and now - (u.get("located_at") or 0) <= FRESH_S]
            if not fresh:
                return reply("gps_closest", L["closest_none"][lang])
            fresh.sort(key=lambda x: x[0])
            lines = [L["closest_head"][lang].format(target=o.customer_name or o.id)]
            lines += [L["closest_line"][lang].format(name=u["name"], km=k, age=_age(now - u["located_at"], lang))
                      for k, u in fresh[:3]]
            return reply("gps_closest", "\n".join(lines))

        m = WHERE.search(text.strip())
        if m:
            who_raw = next(g for g in m.groups() if g).strip(" ?？")
            who = who_raw.lower()
            lang = lang_without(text, who_raw, owner_ai)
            u = next((u for u in drivers if u["name"].lower() == who), None) or \
                next((u for u in drivers if who and (who in u["name"].lower() or u["name"].lower() in who)), None)
            if not u:
                return None                  # not a driver's name: let the rest of the owner AI handle it
            if u.get("lat") is None:
                return reply("gps_where", L["where_none"][lang].format(name=u["name"]))
            mine = [o for o in app.store.all() if o.is_open and o.driver_id == u["id"]]
            nxt = nxt_html = ""
            if mine:
                o = min(mine, key=lambda o: (o.sequence or 99, o.created_at))
                km = float(dist_m(u["lat"], u["lng"], o.lat, o.lng)) / 1000
                nxt = L["where_next"][lang].format(customer=o.customer_name, km=km)
                nxt_html = L["where_next"][lang].format(customer=escape(o.customer_name or ""), km=km)
            age = _age(now - (u.get("located_at") or now), lang)
            url, label = map_link(u["lat"], u["lng"], u["name"]), L["map"][lang]
            out = reply("gps_where", L["where"][lang].format(name=u["name"], age=age, orders=len(mine), nxt=nxt))
            # Telegram (parse_mode HTML): every name escaped, the long URL hidden behind a short link.
            # The dashboard shows map_url / map_label as a normal link.
            out["reply_html"] = (L["where"][lang].format(name=escape(u["name"]), age=age, orders=len(mine),
                                                         nxt=nxt_html)
                                 + f'\n<a href="{escape(url, quote=True)}">{escape(label)}</a>')
            out.update(map_url=url, map_label=label)
            return out
        return None


