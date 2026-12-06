"""What the user decides inside ccbelt: favorites, custom names and settings made in the app.

Kept in its own database, separate from the index cache: the cache is rebuilt freely,
but this cannot be re-derived. Nothing here is ever written under a Claude config dir.
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from pathlib import Path

NAME_MAX = 200

_SCHEMA = """
CREATE TABLE IF NOT EXISTS favorites (session_id TEXT PRIMARY KEY, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS names (session_id TEXT PRIMARY KEY, name TEXT NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class UserData:
    def __init__(self, db_path: Path | str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        if str(db_path) != ":memory:":
            os.chmod(db_path, 0o600)
        self._conn.executescript(_SCHEMA)
        self._conn.commit()
        self._favorites: set[str] = {r[0] for r in self._conn.execute("SELECT session_id FROM favorites")}
        self._names: dict[str, str] = dict(self._conn.execute("SELECT session_id, name FROM names").fetchall())
        self._settings: dict[str, str] = dict(self._conn.execute("SELECT key, value FROM settings").fetchall())

    def is_favorite(self, session_id: str) -> bool:
        return session_id in self._favorites

    def name(self, session_id: str) -> str | None:
        return self._names.get(session_id)

    def set_favorite(self, session_id: str, value: bool) -> None:
        with self._lock, self._conn:
            if value:
                self._conn.execute("INSERT OR IGNORE INTO favorites VALUES (?, ?)", (session_id, time.time()))
                self._favorites.add(session_id)
            else:
                self._conn.execute("DELETE FROM favorites WHERE session_id = ?", (session_id,))
                self._favorites.discard(session_id)

    def set_name(self, session_id: str, name: str | None) -> str | None:
        """Store a name; an empty or missing one removes it. Returns the stored name."""
        cleaned = " ".join((name or "").split())[:NAME_MAX]
        with self._lock, self._conn:
            if cleaned:
                self._conn.execute("INSERT OR REPLACE INTO names VALUES (?, ?, ?)", (session_id, cleaned, time.time()))
                self._names[session_id] = cleaned
                return cleaned
            self._conn.execute("DELETE FROM names WHERE session_id = ?", (session_id,))
            self._names.pop(session_id, None)
            return None

    def setting(self, key: str) -> str | None:
        return self._settings.get(key)

    def set_setting(self, key: str, value: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))
            self._settings[key] = value

    def close(self) -> None:
        with self._lock:
            self._conn.close()
