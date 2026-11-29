"""ADD COLUMN migrations are safe when two processes start together (Render can run more than one)."""
import sqlite3

import db
from audit import AuditLog  # noqa: F401  (conftest imports it too)
from gps_agent.core import EventStore
from store import OrderStore
from users import UserStore

OLD_ORDERS = """CREATE TABLE orders (id TEXT PRIMARY KEY, customer_name TEXT NOT NULL, lat REAL NOT NULL,
    lng REAL NOT NULL, phone TEXT DEFAULT '', note TEXT DEFAULT '', service_minutes REAL DEFAULT 5,
    promised_by REAL, status TEXT NOT NULL DEFAULT 'pending', created_at REAL, delivered_at REAL)"""
OLD_USERS = """CREATE TABLE users (id TEXT PRIMARY KEY, phone TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'driver', status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL, approved_at REAL)"""
OLD_EVENTS = """CREATE TABLE gps_events (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL,
    driver_id TEXT NOT NULL, kind TEXT NOT NULL, severity TEXT NOT NULL, message_en TEXT NOT NULL,
    message_zh TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}')"""


def old_db(path):
    con = sqlite3.connect(path)
    for sql in (OLD_ORDERS, OLD_USERS, OLD_EVENTS):
        con.execute(sql)
    con.commit()
    con.close()


def open_all(path):
    OrderStore(path), UserStore(path), EventStore(path)


def columns(path, table):
    con = sqlite3.connect(path)
    try:
        return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    finally:
        con.close()


def test_migrations_run_twice_on_the_same_database(tmp_path):
    path = str(tmp_path / "old.db")
    old_db(path)
    open_all(path)
    open_all(path)                                      # second start: nothing to do, no error
    assert {"driver_id", "price", "pay_method", "items", "trail", "route_rank"} <= columns(path, "orders")
    assert {"pw_version", "must_change", "lat", "seen_at"} <= columns(path, "users")
    assert "dkey" in columns(path, "gps_events")


class StaleCheck:
    """A connection whose PRAGMA table_info answers as before the migration: the other process
    added the columns between our check and our ALTER."""

    def __init__(self, con, stale):
        self.con, self.stale = con, stale

    def execute(self, sql, *args):
        if sql.lstrip().upper().startswith("PRAGMA TABLE_INFO"):
            table = sql[sql.index("(") + 1:sql.index(")")]
            return iter(self.stale[table])
        return self.con.execute(sql, *args)

    def __getattr__(self, name):
        return getattr(self.con, name)

    def __enter__(self):
        return self.con.__enter__()

    def __exit__(self, *exc):
        return self.con.__exit__(*exc)


def test_column_added_between_check_and_alter(tmp_path, monkeypatch):
    path = str(tmp_path / "race.db")
    old_db(path)
    con = sqlite3.connect(path)
    stale = {t: con.execute(f"PRAGMA table_info({t})").fetchall() for t in ("orders", "users", "gps_events")}
    con.close()
    open_all(path)                                      # the other process migrates first
    real = db.connect
    monkeypatch.setattr(db, "connect", lambda p, dict_rows=False: StaleCheck(real(p, dict_rows), stale))
    open_all(path)                                      # our check still says "missing": ALTER must not fail
    assert "route_rank" in columns(path, "orders")


def test_other_sqlite_errors_still_raise(tmp_path):
    con = sqlite3.connect(str(tmp_path / "x.db"))
    try:
        db.add_column(con, "no_such_table", "c", "TEXT")
    except sqlite3.OperationalError as e:
        assert "no such table" in str(e)
    else:
        raise AssertionError("expected an error")


def test_postgres_uses_add_column_if_not_exists():
    ran = []

    class Raw:
        def execute(self, sql, params=None):
            ran.append(sql)
    db.add_column(db.PgConnection(Raw()), "orders", "route_rank", "INTEGER")
    assert ran == ["ALTER TABLE orders ADD COLUMN IF NOT EXISTS route_rank INTEGER"]
