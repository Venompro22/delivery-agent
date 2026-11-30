"""
Product catalog: what the shop sells and for how much.

The owner manages the list (name, price, unit, optional stock). Products are never
deleted, only hidden, so old orders that mention them still make sense.
Stock: None = not tracked (e.g. a service). stock.py keeps it in step with deliveries.
"""
from __future__ import annotations

import re
import time
import uuid

import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    price      REAL NOT NULL,
    unit       TEXT NOT NULL DEFAULT '',
    active     INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL,
    stock      INTEGER,
    low_at     INTEGER NOT NULL DEFAULT 5,
    alert_level INTEGER NOT NULL DEFAULT 0
)
"""
# Added after the first release (databases made before stock tracking)
MIGRATIONS = (("stock", "INTEGER"),                                   # None = not tracked
              ("low_at", "INTEGER NOT NULL DEFAULT 5"),               # low-stock alert threshold
              ("alert_level", "INTEGER NOT NULL DEFAULT 0"))          # 0 none, 1 low sent, 2 sold-out sent

COLUMNS = ("id", "name", "price", "unit", "active", "created_at", "stock", "low_at", "alert_level")
MAX_NAME, MAX_UNIT, MAX_PRICE, MAX_STOCK = 60, 20, 100000, 1000000
LOW_AT = 5


def clean(name=None, price=None, unit=None, stock=None, low_at=None) -> tuple[dict, str | None, str | None]:
    """Validate the fields that were given. Returns (fields, error message or None, the field it is about).
    stock: "" = not tracked (stored as None); low_at: "" = the default threshold."""
    import owner_ai
    bad = owner_ai.arabic_field(name=name, unit=unit)
    if bad:
        return {}, owner_ai.NO_ARABIC, bad
    out = {}
    if name is not None:
        name = str(name).strip()
        if not name:
            return {}, "name is required", "name"
        if len(name) > MAX_NAME:
            return {}, f"name is too long (max {MAX_NAME} characters)", "name"
        out["name"] = name
    if price is not None:
        try:
            value = round(float(str(price).strip()), 2)
        except ValueError:
            return {}, "price must be a number", "price"
        if not (0 <= value <= MAX_PRICE):           # also rejects nan and inf
            return {}, "price is out of range", "price"
        out["price"] = value
    if unit is not None:
        unit = str(unit).strip()
        if len(unit) > MAX_UNIT:
            return {}, f"unit is too long (max {MAX_UNIT} characters)", "unit"
        out["unit"] = unit
    for key, empty in (("stock", None), ("low_at", LOW_AT)):
        raw = {"stock": stock, "low_at": low_at}[key]
        if raw is None:
            continue
        raw = str(raw).strip()
        if raw == "":
            out[key] = empty
            continue
        if not re.fullmatch(r"\d+", raw) or int(raw) > MAX_STOCK:
            return {}, f"{key.replace('_at', ' stock alert')} must be a whole number from 0 to {MAX_STOCK}", key
        out[key] = int(raw)
    return out, None, None


class ProductStore:
    def __init__(self, path: str):
        self.path = path
        con = db.connect(self.path)
        try:
            con.execute(SCHEMA)
            cols = {r[1] for r in con.execute("PRAGMA table_info(products)")}
            for col, decl in MIGRATIONS:
                if col not in cols:
                    db.add_column(con, "products", col, decl)
            con.commit()
        finally:
            con.close()

    def _rows(self, sql: str, params=()) -> list[dict]:
        con = db.connect(self.path)
        try:
            rows = con.execute(sql, params).fetchall()
        finally:
            con.close()
        return [dict(zip(COLUMNS, r, strict=False), active=bool(r[4])) for r in rows]

    def all(self, include_hidden: bool = False) -> list[dict]:
        """Products sorted by name; hidden ones only when asked."""
        where = "" if include_hidden else "WHERE active = 1"
        return self._rows(f"SELECT {', '.join(COLUMNS)} FROM products {where} ORDER BY name")

    def get(self, product_id: str) -> dict | None:
        rows = self._rows(f"SELECT {', '.join(COLUMNS)} FROM products WHERE id = ?", (product_id,))
        return rows[0] if rows else None

    def create(self, name: str, price: float, unit: str = "", stock: int | None = None, low_at: int = LOW_AT) -> dict:
        product = {"id": uuid.uuid4().hex[:8], "name": name, "price": price, "unit": unit,
                   "active": True, "created_at": time.time(), "stock": stock, "low_at": low_at, "alert_level": 0}
        con = db.connect(self.path)
        try:
            con.execute("INSERT INTO products (id, name, price, unit, active, created_at, stock, low_at, alert_level) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
                        (product["id"], name, price, unit, 1, product["created_at"], stock, low_at))
            con.commit()
        finally:
            con.close()
        return product

    def update(self, product_id: str, **fields) -> dict | None:
        """Change name / price / unit / active / stock / low_at. Unknown keys are ignored."""
        allowed = {k: v for k, v in fields.items() if k in ("name", "price", "unit", "active", "stock", "low_at")}
        if "active" in allowed:
            allowed["active"] = 1 if allowed["active"] else 0
        if allowed:
            sets = ", ".join(f"{k} = ?" for k in allowed)
            con = db.connect(self.path)
            try:
                con.execute(f"UPDATE products SET {sets} WHERE id = ?", (*allowed.values(), product_id))
                con.commit()
            finally:
                con.close()
        return self.get(product_id)

    def add_stock(self, moves: dict) -> None:
        """{product id: +n or -n} in one transaction; untracked products (stock NULL) stay untracked.
        Atomic in SQL (stock = stock + ?), so two processes never lose an update."""
        moves = {k: int(v) for k, v in moves.items() if v}
        if not moves:
            return
        con = db.connect(self.path)
        try:
            with con:
                con.executemany("UPDATE products SET stock = stock + ? WHERE id = ? AND stock IS NOT NULL",
                                [(n, pid) for pid, n in moves.items()])
        finally:
            con.close()

    def raise_alert(self, product_id: str, level: int) -> bool:
        """Record that alert `level` was sent; True only for the one caller that moved it up."""
        con = db.connect(self.path)
        try:
            n = con.execute("UPDATE products SET alert_level = ? WHERE id = ? AND alert_level < ?",
                            (level, product_id, level)).rowcount
            con.commit()
        finally:
            con.close()
        return n == 1

    def reset_alert(self, product_id: str) -> None:
        """Back above the threshold: the next drop alerts again."""
        con = db.connect(self.path)
        try:
            con.execute("UPDATE products SET alert_level = 0 WHERE id = ? AND alert_level > 0", (product_id,))
            con.commit()
        finally:
            con.close()
