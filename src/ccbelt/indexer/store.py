"""SQLite cache: per-transcript parse state (so only new bytes are re-read) and a full-text index.

Everything here is derivable from the transcripts, so a schema change simply rebuilds it.
User data that cannot be re-derived (favorites, names) lives in `userdata.py`, in its own file.
"""

from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ccbelt.indexer.parser import Entry, ParseState

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 6

_FILES_SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    root TEXT NOT NULL,
    inode INTEGER NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    offset INTEGER NOT NULL,
    anchor BLOB NOT NULL,
    sidecar_mtime_ns INTEGER,
    sidecar_title TEXT,
    state TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL,
    kind TEXT NOT NULL,
    ts TEXT,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS entries_path ON entries(path, kind);
"""

_FTS_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
    text, content='entries', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
    INSERT INTO entries_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
    INSERT INTO entries_fts(entries_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
"""

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
SEARCH_LIMIT = 5000


@dataclass(slots=True)
class FileRecord:
    path: str
    root: str
    inode: int
    size: int
    mtime_ns: int
    offset: int
    anchor: bytes
    sidecar_mtime_ns: int | None
    sidecar_title: str | None
    state: ParseState


@dataclass(slots=True)
class FileChange:
    record: FileRecord
    reset: bool
    entries: list[Entry] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class PromptRow:
    timestamp: str | None
    text: str


class Store:
    def __init__(self, db_path: Path | str) -> None:
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        if str(db_path) != ":memory:":
            os.chmod(db_path, 0o600)
        version = self._conn.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA_VERSION:
            for table in ("entries_fts", "entries", "files"):
                self._conn.execute(f"DROP TABLE IF EXISTS {table}")
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        self._conn.executescript(_FILES_SCHEMA)
        try:
            self._conn.executescript(_FTS_SCHEMA)
            self.fts_available = True
        except sqlite3.OperationalError:
            logger.warning("SQLite FTS5 is unavailable; search falls back to titles and projects", exc_info=True)
            self.fts_available = False
        self._conn.commit()

    def all(self) -> Iterator[FileRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT path, root, inode, size, mtime_ns, offset, anchor, sidecar_mtime_ns, sidecar_title, state "
                "FROM files"
            ).fetchall()
        for path, root, inode, size, mtime_ns, offset, anchor, sidecar_mtime_ns, sidecar_title, state in rows:
            yield FileRecord(
                path=path,
                root=root,
                inode=inode,
                size=size,
                mtime_ns=mtime_ns,
                offset=offset,
                anchor=anchor,
                sidecar_mtime_ns=sidecar_mtime_ns,
                sidecar_title=sidecar_title,
                state=ParseState.from_json(state),
            )

    def apply(self, changes: list[FileChange], removed: list[str]) -> None:
        if not changes and not removed:
            return
        with self._lock, self._conn:
            for path in removed:
                self._conn.execute("DELETE FROM entries WHERE path = ?", (path,))
                self._conn.execute("DELETE FROM files WHERE path = ?", (path,))
            for change in changes:
                r = change.record
                if change.reset:
                    self._conn.execute("DELETE FROM entries WHERE path = ?", (r.path,))
                self._conn.executemany(
                    "INSERT INTO entries(path, kind, ts, text) VALUES (?, ?, ?, ?)",
                    [(r.path, e.kind, e.timestamp, e.text) for e in change.entries],
                )
                self._conn.execute(
                    "INSERT OR REPLACE INTO files VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        r.path,
                        r.root,
                        r.inode,
                        r.size,
                        r.mtime_ns,
                        r.offset,
                        r.anchor,
                        r.sidecar_mtime_ns,
                        r.sidecar_title,
                        r.state.to_json(),
                    ),
                )

    def search(self, query: str) -> set[str] | None:
        """Paths whose prompts and replies, taken together, contain every word of `query` (as prefixes).

        Words are matched per session, not per message: "payment retry" finds a session where one
        prompt says "payment" and a reply says "retry". None if FTS is unavailable.
        """
        if not self.fts_available:
            return None
        tokens = search_tokens(query)
        if not tokens:
            return set()
        matched: set[str] | None = None
        with self._lock:
            for token in tokens:
                rows = self._conn.execute(
                    "SELECT DISTINCT e.path FROM entries_fts f JOIN entries e ON e.id = f.rowid "
                    "WHERE entries_fts MATCH ? LIMIT ?",
                    (f'"{token}"*', SEARCH_LIMIT),
                ).fetchall()
                paths = {row[0] for row in rows}
                matched = paths if matched is None else matched & paths
                if not matched:
                    return set()
        return matched or set()

    def prompts(self, path: str) -> list[PromptRow]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, text FROM entries WHERE path = ? AND kind = 'prompt' ORDER BY id", (path,)
            ).fetchall()
        return [PromptRow(ts, text) for ts, text in rows]

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def search_tokens(query: str) -> list[str]:
    """Words of a user query. Only `\\w` runs survive, so FTS5 syntax (quotes, NEAR, *) can't get through."""
    return _TOKEN_RE.findall(query)[:16]
