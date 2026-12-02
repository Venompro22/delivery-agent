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
    alert_level INTEGER NOT NULL DEFAULT 0,
    returnable INTEGER NOT NULL DEFAULT 0,
    deposit    REAL,
    cost       REAL
)
"""
# Added after the first release (databases made before stock tracking)
MIGRATIONS = (("stock", "INTEGER"),                                   # None = not tracked
              ("low_at", "INTEGER NOT NULL DEFAULT 5"),               # low-stock alert threshold
              ("alert_level", "INTEGER NOT NULL DEFAULT 0"),          # 0 none, 1 low sent, 2 sold-out sent
              ("returnable", "INTEGER NOT NULL DEFAULT 0"),           # an empty bucket comes back (押桶)
              ("deposit", "REAL"),                                    # its deposit (押金), yuan; None = none
              ("cost", "REAL"))                                       # what the shop pays per unit; None = unknown

# Every stock change, written in the same transaction as the change itself.
LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS stock_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id  TEXT NOT NULL,
    delta       INTEGER NOT NULL,
    stock_after INTEGER,
    reason      TEXT NOT NULL,
    ref         TEXT,
    who         TEXT NOT NULL,
    created_at  REAL NOT NULL
)
"""
LOG_INDEX = "CREATE INDEX IF NOT EXISTS stock_log_product ON stock_log (product_id, id)"
# delivered / undelivered (ref = order id, by the system), restock (products page), adjust (+ / -),
# set (edit dialog: delta = new - old), created (a new product with a stock), ai_restock (owner AI)
REASONS = ("delivered", "undelivered", "restock", "adjust", "set", "created", "ai_restock")

COLUMNS = ("id", "name", "price", "unit", "active", "created_at", "stock", "low_at", "alert_level", "returnable",
           "deposit", "cost")
MAX_NAME, MAX_UNIT, MAX_PRICE, MAX_STOCK = 60, 20, 100000, 1000000
LOW_AT = 5


def clean(name=None, price=None, unit=None, stock=None, low_at=None, returnable=None,
          deposit=None, cost=None) -> tuple[dict, str | None, str | None]:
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
    if returnable is not None:
        if not isinstance(returnable, bool):
            return {}, "returnable must be true or false", "returnable"
        out["returnable"] = returnable
    for key, raw in (("deposit", deposit), ("cost", cost)):   # optional money: "" = none / unknown
        if raw is None:
            continue
        raw = str(raw).strip()
        if raw == "":
            out[key] = None
            continue
        try:
            value = round(float(raw), 2)
        except ValueError:
            return {}, f"{key} must be a number", key
        if not (0 <= value <= MAX_PRICE):            # also rejects nan and inf
            return {}, f"{key} is out of range", key
        out[key] = value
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
        db.ensure_tables(self.path, LOG_SCHEMA, LOG_INDEX)

    def _rows(self, sql: str, params=()) -> list[dict]:
        con = db.connect(self.path)
        try:
            rows = con.execute(sql, params).fetchall()
        finally:
            con.close()
        return [dict(zip(COLUMNS, r, strict=False), active=bool(r[4]), returnable=bool(r[9])) for r in rows]

    def all(self, include_hidden: bool = False) -> list[dict]:
        """Products sorted by name; hidden ones only when asked."""
        where = "" if include_hidden else "WHERE active = 1"
        return self._rows(f"SELECT {', '.join(COLUMNS)} FROM products {where} ORDER BY name")

    def get(self, product_id: str) -> dict | None:
        rows = self._rows(f"SELECT {', '.join(COLUMNS)} FROM products WHERE id = ?", (product_id,))
        return rows[0] if rows else None

    def create(self, name: str, price: float, unit: str = "", stock: int | None = None, low_at: int = LOW_AT,
               who: str = "owner", returnable: bool = False, deposit: float | None = None,
               cost: float | None = None) -> dict:
        product = {"id": uuid.uuid4().hex[:8], "name": name, "price": price, "unit": unit,
                   "active": True, "created_at": time.time(), "stock": stock, "low_at": low_at, "alert_level": 0,
                   "returnable": returnable, "deposit": deposit, "cost": cost}
        con = db.connect(self.path)
        try:
            with con:
                con.execute("INSERT INTO products (id, name, price, unit, active, created_at, stock, low_at, "
                            "alert_level, returnable, deposit, cost) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)",
                            (product["id"], name, price, unit, 1, product["created_at"], stock, low_at,
                             1 if returnable else 0, deposit, cost))
                if stock is not None:
                    _log(con, product["id"], stock, stock, "created", None, who)
        finally:
            con.close()
        return product

    def update(self, product_id: str, **fields) -> dict | None:
        """Change name / price / unit / active / low_at. Unknown keys are ignored.
        Stock never goes through here: move_stock / set_stock log every change."""
        allowed = {k: v for k, v in fields.items()
                   if k in ("name", "price", "unit", "active", "low_at", "returnable", "deposit", "cost")}
        for flag in ("active", "returnable"):
            if flag in allowed:
                allowed[flag] = 1 if allowed[flag] else 0
        if allowed:
            sets = ", ".join(f"{k} = ?" for k in allowed)
            con = db.connect(self.path)
            try:
                con.execute(f"UPDATE products SET {sets} WHERE id = ?", (*allowed.values(), product_id))
                con.commit()
            finally:
                con.close()
        return self.get(product_id)

    def move_stock(self, moves: dict, reason: str, who: str, ref: str | None = None, con=None,
                   start_tracking: bool = False) -> None:
        """{product id: +n or -n}, each with its stock_log row, in one transaction (the caller's `con`
        when given, so a delivery's ledger row, stock and log commit together). Relative and atomic in
        SQL (stock = stock + ?), so concurrent changes never overwrite each other. Untracked products
        stay untracked unless start_tracking (a restock then starts from 0)."""
        moves = {k: int(v) for k, v in moves.items() if int(v)}
        if not moves:
            return
        if con is None:
            own = db.connect(self.path)
            try:
                with own:
                    self.move_stock(moves, reason, who, ref, own, start_tracking)
            finally:
                own.close()
            return
        new = "COALESCE(stock, 0) + ?" if start_tracking else "stock + ?"
        only = "" if start_tracking else " AND stock IS NOT NULL"
        for pid, n in moves.items():
            if con.execute(f"UPDATE products SET stock = {new} WHERE id = ?{only}", (n, pid)).rowcount == 1:
                after = con.execute("SELECT stock FROM products WHERE id = ?", (pid,)).fetchone()[0]
                _log(con, pid, n, after, reason, ref, who)

    def set_stock(self, product_id: str, new: int | None, expect: int | None, who: str) -> tuple[bool, int | None]:
        """Absolute stock from the edit dialog, only if it is still `expect` (what the owner saw).
        (True, new) when written, (False, current) when it changed meanwhile: never a stale overwrite."""
        if new == expect:
            return True, new
        con = db.connect(self.path)
        try:
            with con:
                n = con.execute("UPDATE products SET stock = ? WHERE id = ? AND stock IS NOT DISTINCT FROM ?",
                                (new, product_id, expect)).rowcount
                if n == 1:
                    _log(con, product_id, (new or 0) - (expect or 0), new, "set", None, who)
                    return True, new
                row = con.execute("SELECT stock FROM products WHERE id = ?", (product_id,)).fetchone()
        finally:
            con.close()
        return False, row[0] if row else None

    def history(self, product_id: str, limit: int = 30) -> list[dict]:
        """The newest stock_log rows of one product."""
        con = db.connect(self.path)
        try:
            rows = con.execute("SELECT delta, stock_after, reason, ref, who, created_at FROM stock_log "
                               "WHERE product_id = ? ORDER BY id DESC LIMIT ?", (product_id, limit)).fetchall()
        finally:
            con.close()
        keys = ("delta", "stock_after", "reason", "ref", "who", "created_at")
        return [dict(zip(keys, r, strict=False)) for r in rows]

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


def _log(con, product_id: str, delta: int, after, reason: str, ref, who: str) -> None:
    """One stock_log row, inside the caller's transaction."""
    assert reason in REASONS, reason
    con.execute("INSERT INTO stock_log (product_id, delta, stock_after, reason, ref, who, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)", (product_id, delta, after, reason, ref, who, time.time()))
