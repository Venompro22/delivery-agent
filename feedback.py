"""
AI feedback: every confirmed or corrected owner message becomes a training example.

Stored in the database (not a file), so it survives deploys on Render. The old
feedback.jsonl is imported once on start; the unique index skips rows already imported.
"""
from __future__ import annotations

import json
import os
import re
import time

import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    text       TEXT NOT NULL,
    intent     TEXT NOT NULL,
    created_at REAL NOT NULL
)
"""
# The same example at the same moment is one row: makes the jsonl import safe to repeat.
INDEX = "CREATE UNIQUE INDEX IF NOT EXISTS feedback_unique ON feedback (text, intent, created_at)"

PHONE_RE = re.compile(r"1[3-9]\d{9}")


def strip_phones(text: str) -> str:
    """🔒 Never store phone numbers."""
    return PHONE_RE.sub("", text).strip()


class FeedbackStore:
    def __init__(self, path: str):
        self.path = path
        con = db.connect(self.path)
        try:
            con.execute(SCHEMA)
            con.execute(INDEX)
            con.commit()
        finally:
            con.close()

    def add(self, text: str, intent: str, at: float | None = None) -> int:
        """Save one example; returns how many examples are stored now."""
        con = db.connect(self.path)
        try:
            con.execute("INSERT OR IGNORE INTO feedback (text, intent, created_at) VALUES (?, ?, ?)",
                        (strip_phones(text), intent, time.time() if at is None else at))
            count = con.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
            con.commit()
        finally:
            con.close()
        return count

    def all(self) -> list[dict]:
        """Every example, oldest first: [{"text", "intent"}]."""
        con = db.connect(self.path)
        try:
            rows = con.execute("SELECT text, intent FROM feedback ORDER BY created_at, id").fetchall()
        finally:
            con.close()
        return [{"text": r[0], "intent": r[1]} for r in rows]

    def import_jsonl(self, path: str) -> int:
        """Copy an old feedback.jsonl into the table; returns how many new rows were added."""
        if not os.path.exists(path):
            return 0
        rows = []
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    row = json.loads(line)
                    text, intent = str(row.get("text", "")), str(row.get("intent", ""))
                    at = float(row.get("time") or 0)
                except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
                    continue
                text = strip_phones(text)
                if text and intent:
                    rows.append((text, intent, at))
        if not rows:
            return 0
        con = db.connect(self.path)
        try:
            before = con.execute("SELECT COUNT(*) FROM feedback").fetchone()[0]
            con.executemany("INSERT OR IGNORE INTO feedback (text, intent, created_at) VALUES (?, ?, ?)", rows)
            added = con.execute("SELECT COUNT(*) FROM feedback").fetchone()[0] - before
            con.commit()
        finally:
            con.close()
        return added
