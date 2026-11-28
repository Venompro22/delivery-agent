"""
Driver GPS points, kept in the database so live trails survive a restart or deploy.

The app still draws trails from an in-memory cache; this table is what rebuilds it on
start (last 24 h). A background job deletes points older than 7 days.
"""
from __future__ import annotations

import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS driver_points (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_id TEXT NOT NULL,
    lat       REAL NOT NULL,
    lng       REAL NOT NULL,
    accuracy  REAL,
    ts        REAL NOT NULL
)
"""
# Both queries (rebuild "since", cleanup "before") are ranges on ts.
INDEX = "CREATE INDEX IF NOT EXISTS driver_points_ts ON driver_points (ts)"


class DriverPointStore:
    def __init__(self, path: str):
        self.path = path
        con = db.connect(self.path)
        try:
            con.execute(SCHEMA)
            con.execute(INDEX)
            con.commit()
        finally:
            con.close()

    def add_many(self, rows: list) -> None:
        """rows: [(driver_id, lat, lng, accuracy or None, ts)]"""
        if not rows:
            return
        con = db.connect(self.path)
        try:
            con.executemany("INSERT INTO driver_points (driver_id, lat, lng, accuracy, ts) "
                            "VALUES (?, ?, ?, ?, ?)", rows)
            con.commit()
        finally:
            con.close()

    def since(self, ts: float) -> list:
        """[(driver_id, ts, lat, lng, accuracy)] newer than ts, in time order."""
        con = db.connect(self.path)
        try:
            rows = con.execute("SELECT driver_id, ts, lat, lng, accuracy FROM driver_points WHERE ts >= ? "
                               "ORDER BY ts, id", (ts,)).fetchall()
        finally:
            con.close()
        return [tuple(r) for r in rows]

    def delete_before(self, ts: float) -> int:
        """Remove points older than ts; returns how many were deleted."""
        con = db.connect(self.path)
        try:
            n = con.execute("DELETE FROM driver_points WHERE ts < ?", (ts,)).rowcount
            con.commit()
        finally:
            con.close()
        return n
