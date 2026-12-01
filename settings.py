"""
Shop settings the owner changes from the app: delivery fee, free delivery
threshold, minimum order, max delivery distance, and whether the public /shop
page takes orders (with the message shown when it doesn't). Stored as
key -> value rows so new settings can be added later without a migration.
"""
from __future__ import annotations

import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS shop_settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
)
"""

DEFAULTS = {"delivery_fee": 0.0, "free_over": 0.0, "min_order": 0.0,
            "max_km": 0.0,             # max delivery distance from the shop for /shop guests; 0 = no limit
            "bucket_alert": 5.0}       # Telegram when a customer holds more empty buckets than this
FLAGS = {"accepting": True}            # the public /shop page takes orders
TEXTS = {"closed_message": ""}         # shown on /shop when it doesn't
POINT = ("shop_lat", "shop_lng")       # fixed shop location (GCJ-02, like the map) for max_km; None = not set
MAX_VALUE = 10000
MAX_TEXT = 200


def clean(body: dict) -> tuple[dict, str | None]:
    """Validate the settings that were sent. Empty numbers mean 0. Returns (values, error)."""
    import owner_ai
    out = {}
    for key in DEFAULTS:
        if key not in body:
            continue
        raw = str(body[key]).strip() or "0"
        try:
            value = round(float(raw), 2)
        except ValueError:
            return {}, f"{key} must be a number"
        if not (0 <= value <= MAX_VALUE):          # also rejects nan and inf
            return {}, f"{key} is out of range"
        out[key] = value
    for key in FLAGS:
        if key in body:
            if not isinstance(body[key], bool):
                return {}, f"{key} must be true or false"
            out[key] = body[key]
    for key in TEXTS:
        if key in body:
            text = str(body[key] or "").strip()
            if len(text) > MAX_TEXT:
                return {}, f"{key} is too long (max {MAX_TEXT} characters)"
            if owner_ai.arabic_field(**{key: text}):
                return {}, owner_ai.NO_ARABIC
            out[key] = text
    if any(k in body for k in POINT):              # both together; both empty clears the point
        raw = [str(body.get(k) if body.get(k) is not None else "").strip() for k in POINT]
        if raw == ["", ""]:
            out.update(dict.fromkeys(POINT))
        else:
            try:
                lat, lng = float(raw[0]), float(raw[1])
            except ValueError:
                return {}, "shop location: latitude and longitude must be numbers"
            if not (-90 <= lat <= 90 and -180 <= lng <= 180):    # also rejects nan / inf
                return {}, "shop location is out of range"
            out.update(shop_lat=round(lat, 6), shop_lng=round(lng, 6))
    return out, None


def shop_point(settings: dict):
    """(lat, lng) of the saved shop location, or None when the owner never set it."""
    lat, lng = settings.get("shop_lat"), settings.get("shop_lng")
    return (lat, lng) if lat is not None and lng is not None else None


def delivery_fee_for(subtotal: float, settings: dict) -> float:
    """Delivery fee for a cart: free from the threshold up, when one is set."""
    if settings["free_over"] > 0 and subtotal >= settings["free_over"]:
        return 0.0
    return settings["delivery_fee"]


class SettingsStore:
    def __init__(self, path: str):
        self.path = path
        con = db.connect(self.path)
        try:
            con.execute(SCHEMA)
            con.commit()
        finally:
            con.close()

    def all(self) -> dict:
        """Every setting, with defaults for the ones never saved."""
        values = {**DEFAULTS, **FLAGS, **TEXTS, **dict.fromkeys(POINT)}
        con = db.connect(self.path)
        try:
            rows = con.execute("SELECT key, value FROM shop_settings").fetchall()
        finally:
            con.close()
        for key, value in rows:
            if key in TEXTS:
                values[key] = value
            elif key in FLAGS:
                values[key] = value == "1"
            elif key in DEFAULTS or key in POINT:
                try:
                    values[key] = float(value)
                except ValueError:
                    pass                               # keep the default
        return values

    def update(self, **values) -> dict:
        con = db.connect(self.path)
        try:
            for key, value in values.items():
                con.execute("DELETE FROM shop_settings WHERE key = ?", (key,))
                if value is None:
                    continue                           # cleared: no row means "not set"
                stored = ("1" if value else "0") if key in FLAGS else str(value)
                con.execute("INSERT INTO shop_settings (key, value) VALUES (?, ?)", (key, stored))
            con.commit()
        finally:
            con.close()
        return self.all()
