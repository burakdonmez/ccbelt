"""Running Claude Code processes, from Claude's own `<root>/sessions/<pid>.json` registry.

Undocumented format (observed in 2.1.327+): {pid, sessionId, cwd, kind, status, procStart, ...}.
Each process is resolved to its controlling TTY so it can be matched to an iTerm2 session.
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import time
from pathlib import Path
from typing import Protocol

import psutil

from ccbelt.model import LiveProcess, is_valid_session_id

logger = logging.getLogger(__name__)

# procStart has one-second resolution; psutil's create_time is exact.
_START_TOLERANCE_SECONDS = 2.0
_PROC_START_FORMAT = "%a %b %d %H:%M:%S %Y"


class LiveSource(Protocol):
    """Anything that can tell which Claude sessions are running right now."""

    def processes(self) -> list[LiveProcess]: ...

    def available(self) -> bool: ...


class ClaudeRegistry:
    def __init__(self, roots: tuple[Path, ...]) -> None:
        self._roots = roots

    def available(self) -> bool:
        return any((root / "sessions").is_dir() for root in self._roots)

    def processes(self) -> list[LiveProcess]:
        result: list[LiveProcess] = []
        for root in self._roots:
            for data in _read_entries(root / "sessions"):
                proc = _resolve(root, data)
                if proc is not None:
                    result.append(proc)
        return result


def _resolve(root: Path, data: dict[str, object]) -> LiveProcess | None:
    pid = _int(data.get("pid"))
    session_id = data.get("sessionId")
    if pid is None or not isinstance(session_id, str) or not is_valid_session_id(session_id):
        return None
    try:
        process = psutil.Process(pid)
        with process.oneshot():
            created = process.create_time()
            tty = process.terminal()
    except psutil.NoSuchProcess:
        return None
    except psutil.Error:
        logger.debug("cannot inspect pid %d", pid, exc_info=True)
        created, tty = None, None
    if created is not None and not _same_start(data.get("procStart"), created):
        # The pid was reused by an unrelated process after Claude exited without cleanup.
        return None
    return LiveProcess(
        pid=pid,
        session_id=session_id,
        root=root,
        kind=str(data.get("kind") or "interactive"),
        status=str(data.get("status") or ""),
        tty=tty or None,
    )


def _same_start(proc_start: object, created: float) -> bool:
    """Whether Claude's recorded start time matches the process now holding the pid.

    Observed in UTC on this machine; ChatBrain also accepts local time, so both readings are tried.
    A record that cannot be verified (field missing or unparseable) is kept rather than dropped.
    """
    if not isinstance(proc_start, str):
        return True
    try:
        parsed = time.strptime(" ".join(proc_start.split()), _PROC_START_FORMAT)
    except ValueError:
        return True
    candidates = (calendar.timegm(parsed), time.mktime(parsed))
    return any(abs(candidate - created) <= _START_TOLERANCE_SECONDS for candidate in candidates)


def _read_entries(directory: Path) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    try:
        names = os.listdir(directory)
    except OSError:
        return entries
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            data = json.loads((directory / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            entries.append(data)
    return entries


def _int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None
