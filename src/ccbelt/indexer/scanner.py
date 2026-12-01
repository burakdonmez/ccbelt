"""Walks every config root and keeps the index current with minimal re-reading."""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import BinaryIO

from ccbelt.indexer import parser
from ccbelt.indexer.store import FileChange, FileRecord, PromptRow, Store
from ccbelt.model import SessionInfo, is_valid_session_id
from ccbelt.pricing import merge_usage

logger = logging.getLogger(__name__)

CUSTOM_TITLE_SIDECAR = "custom-title.json"
ANCHOR_BYTES = 64


class Scanner:
    def __init__(self, store: Store, roots: tuple[Path, ...]) -> None:
        self._store = store
        self._roots = roots
        self._lock = threading.Lock()
        self._records: dict[str, FileRecord] = {r.path: r for r in store.all()}

    def scan(self) -> bool:
        """Bring the index up to date. Returns True if anything changed."""
        with self._lock:
            seen: set[str] = set()
            changes: list[FileChange] = []
            for root in self._roots:
                for path in _transcripts(root):
                    key = str(path)
                    seen.add(key)
                    try:
                        change = self._refresh(root, path, self._records.get(key))
                    except OSError:
                        logger.debug("cannot read %s", path, exc_info=True)
                        continue
                    if change is not None:
                        self._records[key] = change.record
                        changes.append(change)
            removed = [p for p in self._records if p not in seen]
            for key in removed:
                del self._records[key]
            self._store.apply(changes, removed)
            return bool(changes or removed)

    @property
    def fts_available(self) -> bool:
        return self._store.fts_available

    def search(self, query: str) -> set[str] | None:
        """Session ids whose prompts or replies match; None when full-text search is unavailable."""
        paths = self._store.search(query)
        return None if paths is None else {Path(p).stem for p in paths}

    def prompts(self, session: SessionInfo) -> list[PromptRow]:
        return self._store.prompts(str(session.path))

    def sessions(self) -> list[SessionInfo]:
        with self._lock:
            records = list(self._records.values())
        subagents = _subagent_usage(records)
        return [_to_session(r, subagents) for r in records if not _is_subagent(r.path)]

    def get(self, session_id: str) -> SessionInfo | None:
        with self._lock:
            records = list(self._records.values())
        matches = [r for r in records if not _is_subagent(r.path) and Path(r.path).stem == session_id]
        if not matches:
            return None
        subagents = _subagent_usage(records)
        # The same id can exist under two roots only if a transcript was copied; prefer the freshest.
        return max((_to_session(r, subagents) for r in matches), key=lambda s: s.last_active or 0.0)

    def _refresh(self, root: Path, path: Path, cached: FileRecord | None) -> FileChange | None:
        st = path.stat()
        sidecar = path.with_suffix("") / CUSTOM_TITLE_SIDECAR
        sidecar_mtime = _mtime_ns(sidecar)

        unchanged = (
            cached is not None
            and cached.inode == st.st_ino
            and cached.size == st.st_size
            and cached.mtime_ns == st.st_mtime_ns
            and cached.sidecar_mtime_ns == sidecar_mtime
        )
        if unchanged:
            return None

        entries: list[parser.Entry] = []
        with path.open("rb") as fh:
            reset = cached is None or not _is_append_of(fh, st, cached)
            if cached is not None and not reset:
                state = cached.state.copy()
                offset = cached.offset
            else:
                state = parser.ParseState()
                offset = 0
            offset = parser.consume(fh, state, offset, entries)
            anchor = _read_anchor(fh, offset)

        if cached is not None and cached.sidecar_mtime_ns == sidecar_mtime:
            sidecar_title = cached.sidecar_title
        else:
            sidecar_title = _read_sidecar_title(sidecar) if sidecar_mtime is not None else None

        record = FileRecord(
            path=str(path),
            root=str(root),
            inode=st.st_ino,
            size=st.st_size,
            mtime_ns=st.st_mtime_ns,
            offset=offset,
            anchor=anchor,
            sidecar_mtime_ns=sidecar_mtime,
            sidecar_title=sidecar_title,
            state=state,
        )
        return FileChange(record=record, reset=reset, entries=entries)


def _is_append_of(fh: BinaryIO, st: os.stat_result, cached: FileRecord) -> bool:
    """True if the file is the cached one with only bytes added after the parsed offset."""
    if cached.inode != st.st_ino or st.st_size < cached.offset:
        return False
    return _read_anchor(fh, cached.offset) == cached.anchor


def _read_anchor(fh: BinaryIO, offset: int) -> bytes:
    start = max(0, offset - ANCHOR_BYTES)
    fh.seek(start)
    return fh.read(offset - start)


def _transcripts(root: Path) -> list[Path]:
    projects = root / "projects"
    found: list[Path] = []
    try:
        project_dirs = list(os.scandir(projects))
    except OSError:
        return found
    for project in project_dirs:
        if not project.is_dir(follow_symlinks=False):
            continue
        try:
            entries = list(os.scandir(project.path))
        except OSError:
            continue
        for entry in entries:
            if entry.name.endswith(".jsonl") and is_valid_session_id(entry.name[:-6]) and entry.is_file():
                found.append(Path(entry.path))
            elif is_valid_session_id(entry.name) and entry.is_dir(follow_symlinks=False):
                found.extend(_subagent_transcripts(Path(entry.path) / "subagents"))
    return found


def _subagent_transcripts(directory: Path) -> list[Path]:
    try:
        return [Path(e.path) for e in os.scandir(directory) if e.name.endswith(".jsonl") and e.is_file()]
    except OSError:
        return []


def _is_subagent(path: str) -> bool:
    return Path(path).parent.name == "subagents"


def _subagent_usage(records: list[FileRecord]) -> dict[tuple[str, str], dict[str, list[int]]]:
    """Subagent token usage summed per (config root, parent session id)."""
    totals: dict[tuple[str, str], dict[str, list[int]]] = {}
    for record in records:
        if _is_subagent(record.path) and record.state.usage:
            key = (record.root, Path(record.path).parent.parent.name)
            totals[key] = merge_usage(totals.get(key, {}), record.state.usage)
    return totals


def _to_session(record: FileRecord, subagents: dict[tuple[str, str], dict[str, list[int]]]) -> SessionInfo:
    state = record.state
    if record.sidecar_title:
        state = state.copy()
        state.custom_title = record.sidecar_title
    branch = state.git_branch if state.git_branch and state.git_branch != "HEAD" else None
    path = Path(record.path)
    return SessionInfo(
        session_id=path.stem,
        root=Path(record.root),
        path=path,
        cwd=state.first_cwd,
        git_branch=branch,
        name=parser.display_name(state),
        claude_title=state.custom_title or state.ai_title,
        first_prompt=state.first_prompt,
        last_prompt=state.last_prompt,
        recap=state.recap,
        last_reply=state.last_reply,
        last_active=parser.parse_timestamp(state.last_active),
        started_at=parser.parse_timestamp(state.started_at),
        prompt_count=state.prompt_count,
        reply_count=state.reply_count,
        versions=tuple(state.versions),
        file_mtime=record.mtime_ns / 1e9,
        usage=state.usage,
        subagent_usage=subagents.get((record.root, path.stem), {}),
        hidden=parser.is_hidden(state),
    )


def _mtime_ns(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def _read_sidecar_title(path: Path) -> str | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    title = data.get("customTitle") if isinstance(data, dict) else None
    if not isinstance(title, str):
        return None
    return title.strip() or None
