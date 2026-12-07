"""Running Claude Code processes, from Claude's own `<root>/sessions/<pid>.json` registry.

Undocumented format (observed in 2.1.327+): {pid, sessionId, cwd, kind, status, procStart, ...}.
Each process is resolved to its controlling TTY so it can be matched to an iTerm2 session.
"""

from __future__ import annotations

import calendar
import dataclasses
import json
import logging
import os
import time
from pathlib import Path
from typing import Protocol

import psutil

from ccbelt.live import tmux
from ccbelt.model import LiveProcess, is_valid_session_id

logger = logging.getLogger(__name__)

# procStart has one-second resolution; psutil's create_time is exact.
_START_TOLERANCE_SECONDS = 2.0
_PROC_START_FORMAT = "%a %b %d %H:%M:%S %Y"
_PROC = Path("/proc")
_DEV_PTS = Path("/dev/pts")


class LiveSource(Protocol):
    """Anything that can tell which Claude sessions are running right now."""

    def processes(self) -> list[LiveProcess]: ...

    def available(self) -> bool: ...

    def stop(self, procs: list[LiveProcess], timeout: float) -> bool:
        """Ask these processes to exit (SIGTERM); True once all of them are gone."""
        ...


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
        return _with_viewers(result)

    def stop(self, procs: list[LiveProcess], timeout: float) -> bool:
        running: list[psutil.Process] = []
        for proc in procs:
            try:
                process = psutil.Process(proc.pid)
                process.terminate()
            except psutil.NoSuchProcess:
                continue
            except psutil.Error:
                logger.warning("cannot stop pid %d", proc.pid, exc_info=True)
                return False
            running.append(process)
        _, alive = psutil.wait_procs(running, timeout=timeout)
        return not alive


def _resolve(root: Path, data: dict[str, object]) -> LiveProcess | None:
    pid = _int(data.get("pid"))
    session_id = data.get("sessionId")
    if pid is None or not isinstance(session_id, str) or not is_valid_session_id(session_id):
        return None
    try:
        process = psutil.Process(pid)
        with process.oneshot():
            created = process.create_time()
            tty = _pts_tty(pid) or process.terminal()
    except psutil.NoSuchProcess:
        return None
    except psutil.Error:
        logger.debug("cannot inspect pid %d", pid, exc_info=True)
        created, tty = None, None
    if created is not None and not _same_start(data.get("procStart"), created, pid):
        # The pid was reused by an unrelated process after Claude exited without cleanup.
        return None
    entrypoint = str(data.get("entrypoint") or "")
    # Headless app copies inherit the launcher's TMUX variables but have no pane of their own.
    location = data.get("tmux") if entrypoint != "sdk-cli" else None
    return LiveProcess(
        pid=pid,
        session_id=session_id,
        root=root,
        kind=str(data.get("kind") or "interactive"),
        status=str(data.get("status") or ""),
        tty=tty or None,
        entrypoint=entrypoint,
        tmux=tmux.locate(pid, location) if location else None,
    )


def _with_viewers(procs: list[LiveProcess]) -> list[LiveProcess]:
    """Fill in which tmux clients show each tmux-hosted process's window (one call per server)."""
    by_socket: dict[str, dict[str, list[str]]] = {}
    result: list[LiveProcess] = []
    for proc in procs:
        if proc.tmux is None:
            result.append(proc)
            continue
        if proc.tmux.socket not in by_socket:
            by_socket[proc.tmux.socket] = tmux.viewers(proc.tmux.socket)
        ttys = tuple(by_socket[proc.tmux.socket].get(proc.tmux.window, ()))
        result.append(dataclasses.replace(proc, viewer_ttys=ttys))
    return result


def _same_start(proc_start: object, created: float, pid: int | None = None, proc_root: Path = _PROC) -> bool:
    """Whether Claude's recorded start time matches the process now holding the pid.

    macOS: a date, observed in UTC; ChatBrain also accepts local time, so both readings are tried.
    Linux: a bare number, the start time in clock ticks from /proc/<pid>/stat, compared exactly.
    A record that cannot be verified (field missing or unparseable) is kept rather than dropped.
    """
    if isinstance(proc_start, str) and proc_start.isdigit():
        ticks = _proc_start_ticks(pid, proc_root) if pid is not None else None
        return ticks is None or ticks == int(proc_start)
    if not isinstance(proc_start, str):
        return True
    try:
        parsed = time.strptime(" ".join(proc_start.split()), _PROC_START_FORMAT)
    except ValueError:
        return True
    candidates = (calendar.timegm(parsed), time.mktime(parsed))
    return any(abs(candidate - created) <= _START_TOLERANCE_SECONDS for candidate in candidates)


def _pts_tty(pid: int) -> str | None:
    """The /dev/pts path of the process's controlling terminal, read fresh from /proc (Linux).

    psutil's terminal() maps device numbers with a /dev scan it memoizes on first use, so in a
    long-running panel every pty opened afterwards (each new WezTerm tab) read as no terminal and its
    session showed as running elsewhere. Returns None off Linux or for non-pty terminals.
    """
    try:
        stat = (_PROC / str(pid) / "stat").read_text()
    except OSError:
        return None
    fields = stat.rpartition(")")[2].split()
    # fields[0] is field 3 (state), so field 7 (tty_nr) is fields[4].
    if len(fields) < 5 or not fields[4].isdigit():
        return None
    tty_nr = int(fields[4])
    major = (tty_nr >> 8) & 0xFFF
    minor = (tty_nr & 0xFF) | ((tty_nr >> 12) & 0xFFF00)
    if not 136 <= major <= 143:  # Unix98 pty slaves
        return None
    path = _DEV_PTS / str((major - 136) * 256 + minor)
    return str(path) if path.exists() else None


def _proc_start_ticks(pid: int, proc_root: Path) -> int | None:
    """Field 22 of /proc/<pid>/stat. The command name (field 2) may contain spaces and parens."""
    try:
        stat = (proc_root / str(pid) / "stat").read_text()
    except OSError:
        return None
    fields = stat.rpartition(")")[2].split()
    # fields[0] is field 3 (state), so field 22 is fields[19].
    return int(fields[19]) if len(fields) > 19 and fields[19].isdigit() else None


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
