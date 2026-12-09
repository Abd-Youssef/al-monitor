from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Set

from .models import Offer

SCHEMA = """
CREATE TABLE IF NOT EXISTS offers (
    id          TEXT PRIMARY KEY,
    title       TEXT,
    city        TEXT,
    housing_type TEXT,
    surface     REAL,
    rent        REAL,
    url         TEXT,
    raw         TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    notified_at TEXT
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class OfferStore:
    """Persistent store of seen offers, used for de-duplication of notifications."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def is_initialized(self) -> bool:
        row = self.conn.execute("SELECT value FROM meta WHERE key='initialized'").fetchone()
        return bool(row)

    def mark_initialized(self) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('initialized', ?)", (_now(),))
        self.conn.commit()

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, value))
        self.conn.commit()

    def known_ids(self) -> Set[str]:
        return {r[0] for r in self.conn.execute("SELECT id FROM offers")}

    def upsert(self, offers: Iterable[Offer]) -> List[Offer]:
        """Store offers; return the ones never seen before."""
        now = _now()
        new: List[Offer] = []
        known = self.known_ids()
        for o in offers:
            if o.id in known:
                self.conn.execute("UPDATE offers SET last_seen=? WHERE id=?", (now, o.id))
                continue
            self.conn.execute(
                "INSERT INTO offers(id, title, city, housing_type, surface, rent, url, raw, first_seen, last_seen)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (o.id, o.title, o.city, o.housing_type, o.surface, o.rent, o.url,
                 json.dumps(o.raw, ensure_ascii=False, default=str), now, now),
            )
            known.add(o.id)
            new.append(o)
        self.conn.commit()
        return new

    def pending_notifications(self) -> List[Offer]:
        rows = self.conn.execute(
            "SELECT id, title, city, housing_type, surface, rent, url FROM offers"
            " WHERE notified_at IS NULL ORDER BY first_seen"
        ).fetchall()
        return [Offer(id=r[0], title=r[1], city=r[2], housing_type=r[3], surface=r[4], rent=r[5], url=r[6])
                for r in rows]

    def mark_notified(self, offer_id: str) -> None:
        self.conn.execute("UPDATE offers SET notified_at=? WHERE id=?", (_now(), offer_id))
        self.conn.commit()

    def mark_all_notified(self) -> None:
        self.conn.execute("UPDATE offers SET notified_at=? WHERE notified_at IS NULL", (_now(),))
        self.conn.commit()
