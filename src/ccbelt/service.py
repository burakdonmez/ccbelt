"""Joins the transcript index, live Claude processes, the terminal and user data into what the panel shows."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shlex
import time
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ccbelt.indexer.parser import parse_timestamp
from ccbelt.indexer.scanner import Scanner
from ccbelt.live.registry import LiveSource
from ccbelt.live.tmux import attach_command
from ccbelt.model import LiveProcess, OpenState, SessionInfo, TermSession, TmuxPane, is_valid_session_id
from ccbelt.pricing import (
    CACHE_READ,
    CACHE_WRITE_1H,
    CACHE_WRITE_5M,
    INPUT,
    OUTPUT,
    PRICES_AS_OF,
    bucket_cost,
    merge_usage,
    split_key,
    total_cost,
)
from ccbelt.projects import project_labels
from ccbelt.retention import Retention
from ccbelt.summary import summarize
from ccbelt.terminal import Terminal
from ccbelt.userdata import UserData

logger = logging.getLogger(__name__)

TAB_TITLE_MAX = 40
# How long a tab we opened counts as "open" before Claude's registry has confirmed it.
PENDING_TTL_SECONDS = 60.0
TAKE_OVER_TIMEOUT_SECONDS = 10.0


class OpenError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


Clipboard = Callable[[str], Awaitable[None]]
Notify = Callable[[str, str], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class OpenResult:
    action: str  # "focused" or "opened"
    window: dict[str, Any] | None = None


@dataclass(slots=True)
class _Pending:
    term_session_id: str
    tty: str | None
    created: float


class SessionService:
    def __init__(
        self,
        scanner: Scanner,
        live: LiveSource,
        terminal: Terminal,
        userdata: UserData,
        default_root: Path,
        profiles: dict[Path, str] | None = None,
        retention: Retention | None = None,
        clipboard: Clipboard | None = None,
        notify: Notify | None = None,
    ) -> None:
        self._scanner = scanner
        self._live = live
        self._terminal = terminal
        self._userdata = userdata
        self._default_root = default_root
        self._profiles = profiles or {default_root: "Default"}
        self._retention = retention or Retention()
        self._clipboard = clipboard
        self._notify = notify
        self._unstoppable: set[int] = set()
        self._open_lock = asyncio.Lock()
        self._pending: dict[str, _Pending] = {}
        self._live_by_session: dict[str, list[LiveProcess]] = {}
        self._live_failed = False
        self._term_by_tty: dict[str, str] = {}
        self._term_ids: set[str] = set()
        self._snapshot: dict[str, Any] = {"sessions": [], "projects": [], "warnings": []}
        self._snapshot_json = ""

    @property
    def snapshot(self) -> dict[str, Any]:
        return self._snapshot

    async def refresh(self) -> bool:
        """Re-read everything. Returns True if the panel needs an update."""
        await asyncio.to_thread(self._scanner.scan)
        await self._refresh_live()
        await self._stop_app_duplicates()
        return self._rebuild()

    def _rebuild(self) -> bool:
        snapshot = self._build_snapshot()
        encoded = json.dumps(snapshot, sort_keys=True)
        if encoded == self._snapshot_json:
            return False
        self._snapshot, self._snapshot_json = snapshot, encoded
        return True

    # Actions

    async def open_or_focus(self, session_id: object) -> OpenResult:
        """Focus the tab running the session, or resume it in a new tab."""
        info = self._require(session_id)
        async with self._open_lock:
            await self._refresh_live()
            state, term_id = self._state_for(info.session_id)
            if state is OpenState.OPEN and term_id is not None:
                if await self._terminal.focus(term_id):
                    return OpenResult("focused", await self._terminal.window_hint(term_id))
                self._pending.pop(info.session_id, None)
            if self._live_failed:
                raise OpenError("live_unknown", "Can't tell right now whether this session is already running.")
            pane = self._tmux_pane(info.session_id) if state is OpenState.ELSEWHERE else None
            if pane is not None:
                command = attach_command(pane)
            else:
                if state is OpenState.ELSEWHERE:
                    await self._take_over(info.session_id)
                _require_dir(info.cwd)
                command = build_resume_command(info, self._default_root)
            opened = await self._terminal.open_tab(command, _tab_title(self._display_name(info)))
            self._pending[info.session_id] = _Pending(opened.session_id, opened.tty, time.monotonic())
            self._term_ids.add(opened.session_id)
            return OpenResult("opened", await self._terminal.window_hint(opened.session_id, opened=True))

    async def new_session(self, cwd: object, profile: object) -> tuple[str, dict[str, Any] | None]:
        """Open a tab in `cwd` and start a fresh `claude` under the chosen profile.

        Returns the folder used and the new tab's window hint.
        """
        root = next((r for r in self._profiles if str(r) == profile), None)
        if root is None:
            raise OpenError("bad_profile", "Unknown profile.")
        folder = _resolve_folder(cwd)
        title = _tab_title(Path(folder).name or folder)
        opened = await self._terminal.open_tab(build_new_command(folder, root, self._default_root), title)
        return folder, await self._terminal.window_hint(opened.session_id, opened=True)

    async def copy_resume_command(self, session_id: object) -> tuple[str, bool]:
        """The resume command, and whether it was put on the clipboard here.

        Without a clipboard (Linux) the client copies it: the GNOME extension can, a service can't reliably.
        """
        info = self._require(session_id)
        if not info.cwd:
            raise OpenError("cwd_missing", "This session has no folder to resume in.")
        command = build_resume_command(info, self._default_root)
        if self._clipboard is None:
            return command, False
        await self._clipboard(command)
        return command, True

    def set_favorite(self, session_id: object, value: object) -> None:
        info = self._require(session_id)
        self._userdata.set_favorite(info.session_id, bool(value))
        self._rebuild()

    def rename(self, session_id: object, name: object) -> str | None:
        info = self._require(session_id)
        if name is not None and not isinstance(name, str):
            raise OpenError("bad_name", "Invalid name.")
        stored = self._userdata.set_name(info.session_id, name)
        self._rebuild()
        return stored

    def search(self, query: str) -> list[str]:
        """Ids of visible sessions matching every word, in prompts, replies, names, projects or branches."""
        words = _fold(query).split()
        if not words:
            return []
        fts = self._scanner.search(query) or set()
        labels = self._labels()
        matches: list[str] = []
        for info in self._scanner.sessions():
            if info.hidden:
                continue
            if info.session_id in fts:
                matches.append(info.session_id)
                continue
            haystack = _fold(
                " ".join(
                    filter(
                        None,
                        [
                            self._display_name(info),
                            info.name,
                            labels.get(info.cwd or "", ""),
                            info.cwd,
                            info.git_branch,
                        ],
                    )
                )
            )
            if all(word in haystack for word in words):
                matches.append(info.session_id)
        return matches

    def detail(self, session_id: object) -> dict[str, Any]:
        info = self._require(session_id)
        state, _ = self._state_for(info.session_id)
        summary = summarize(info)
        prompts = [{"at": parse_timestamp(p.timestamp), "text": p.text[:2000]} for p in self._scanner.prompts(info)]
        return {
            **self._row(info, self._labels(), state),
            "summary": summary.text,
            "summarySource": summary.source,
            "prompts": prompts,
            "replies": info.reply_count,
            "startedAt": info.started_at,
            "versions": list(info.versions),
            "usage": usage_breakdown(info),
            "configDir": str(info.root),
            "transcript": str(info.path),
            "resumeCommand": build_resume_command(info, self._default_root) if info.cwd else None,
        }

    # Internals

    def _require(self, session_id: object) -> SessionInfo:
        if not is_valid_session_id(session_id):
            raise OpenError("invalid_id", "Invalid session id.")
        assert isinstance(session_id, str)
        info = self._scanner.get(session_id)
        if info is None:
            raise OpenError("not_found", "Session not found. It may have been deleted.")
        return info

    def _tmux_pane(self, session_id: str) -> TmuxPane | None:
        """The tmux pane a terminal-hosted copy runs in, if that is the only kind of copy running.

        Such a session (e.g. reopened from the phone with `claude-rc open`) is shown in a new tab
        attached to its tmux window: same process, same Remote Control entry in the Claude app.
        """
        procs = self._live_by_session.get(session_id, [])
        panes = [p.tmux for p in procs if not p.headless and p.tmux is not None]
        if len(panes) != 1 or any(not p.headless and p.tmux is None for p in procs):
            return None
        return panes[0]

    async def _take_over(self, session_id: str) -> None:
        """Stop a headless Remote Control copy of the session so it can be resumed in a tab.

        Sessions started from the Claude app run as terminal-less children of `claude remote-control`.
        Resuming one in a tab while that copy runs would put two processes on one conversation, so the
        copy is stopped first, and only while it is idle. Anything else running elsewhere is refused.
        """
        procs = self._live_by_session.get(session_id, [])
        if not procs or not all(p.headless for p in procs):
            raise OpenError(
                "running_elsewhere",
                "This session is running somewhere else (another terminal window or app, or a background job).",
            )
        if any(p.status == "busy" for p in procs):
            raise OpenError(
                "busy_elsewhere",
                "Claude is still working on this session in the Claude app. Try again when it has finished.",
            )
        stopped = await asyncio.to_thread(self._live.stop, procs, TAKE_OVER_TIMEOUT_SECONDS)
        await self._refresh_live()
        if not stopped or self._live_by_session.get(session_id):
            raise OpenError("take_over_failed", "Could not stop the Claude app's copy of this session. Try again.")

    async def _stop_app_duplicates(self) -> None:
        """Stop a Claude app copy of a session that is also running on this computer.

        After a take-over, the tab registers a new Remote Control session, and the app keeps the old
        entry. Opening that old entry makes `claude remote-control` resume the same conversation in a
        second, headless process with the context it had back then: two writers on one transcript.
        An idle copy is stopped; a busy one is left to finish and stopped on a later refresh.
        """
        if self._live_failed:
            return
        async with self._open_lock:
            stale: list[LiveProcess] = []
            for procs in self._live_by_session.values():
                if any(not p.headless for p in procs):
                    stale += [p for p in procs if p.headless and p.status == "idle" and p.pid not in self._unstoppable]
            if not stale:
                return
            stopped = await asyncio.to_thread(self._live.stop, stale, TAKE_OVER_TIMEOUT_SECONDS)
            await self._refresh_live()
        for session_id in dict.fromkeys(p.session_id for p in stale):
            info = self._scanner.get(session_id)
            name = self._display_name(info) if info else session_id[:8]
            if not stopped:
                self._unstoppable.update(p.pid for p in stale)
                logger.warning("could not stop the Claude app copy of %s (%s)", session_id, name)
                continue
            logger.info("stopped the Claude app copy of %s (%s): it also runs on this computer", session_id, name)
            if self._notify is not None:
                try:
                    await self._notify(
                        f"Stopped a duplicate of “{_tab_title(name)}”",
                        "This session is already open on this computer. In the Claude app, "
                        "continue in the entry it opened, not the old one.",
                    )
                except Exception:
                    logger.warning("desktop notification failed", exc_info=True)

    async def _refresh_live(self) -> None:
        term_sessions = await self._terminal.sessions()
        self._term_by_tty = {s.tty: s.session_id for s in term_sessions if s.tty}
        self._term_ids = {s.session_id for s in term_sessions}
        try:
            processes = await asyncio.to_thread(self._live.processes)
        except Exception:
            # Keep the last known state: reporting everything as closed would let a click
            # resume a session that is already running.
            logger.warning("reading live Claude processes failed", exc_info=True)
            self._live_failed = True
        else:
            self._live_by_session = _index_live(processes)
            self._live_failed = False
        self._expire_pending(term_sessions)

    def _expire_pending(self, term_sessions: list[TermSession]) -> None:
        now = time.monotonic()
        live_ids = {s.session_id for s in term_sessions}
        for session_id, pending in list(self._pending.items()):
            procs = self._live_by_session.get(session_id, [])
            confirmed = pending.tty is not None and any(p.tty == pending.tty for p in procs)
            if confirmed or pending.term_session_id not in live_ids or now - pending.created > PENDING_TTL_SECONDS:
                del self._pending[session_id]

    def _state_for(self, session_id: str) -> tuple[OpenState, str | None]:
        procs = self._live_by_session.get(session_id, [])
        for proc in procs:
            for tty in (proc.tty, *proc.viewer_ttys):
                if tty is not None and tty in self._term_by_tty:
                    return OpenState.OPEN, self._term_by_tty[tty]
        pending = self._pending.get(session_id)
        if pending is not None and pending.term_session_id in self._term_ids:
            return OpenState.OPEN, pending.term_session_id
        if procs:
            return OpenState.ELSEWHERE, None
        return OpenState.CLOSED, None

    def _profile_label(self, root: Path) -> str:
        return self._profiles.get(root) or root.name

    def _display_name(self, info: SessionInfo) -> str:
        return self._userdata.name(info.session_id) or info.name

    def _labels(self) -> dict[str, str]:
        return project_labels(s.cwd for s in self._scanner.sessions() if s.cwd and not s.hidden)

    def _row(self, info: SessionInfo, labels: dict[str, str], state: OpenState) -> dict[str, Any]:
        procs = self._live_by_session.get(info.session_id, [])
        custom = self._userdata.name(info.session_id)
        cost = total_cost(info.usage, info.subagent_usage)
        return {
            "id": info.session_id,
            "name": custom or info.name,
            "renamed": custom is not None,
            "claudeName": info.name,
            "favorite": self._userdata.is_favorite(info.session_id),
            "project": labels.get(info.cwd or "", info.project),
            "projectKey": info.cwd,
            "cwd": info.cwd,
            "branch": info.git_branch,
            "lastActive": info.last_active,
            "messages": info.message_count,
            "promptCount": info.prompt_count,
            "cost": round(cost.usd, 4),
            "costPartial": cost.partial,
            "state": state.value,
            "busy": any(p.status == "busy" for p in procs),
            "expiresAt": None if procs else self._retention.expires_at(info.root, info.file_mtime),
            "profile": self._profile_label(info.root),
            "profileKey": str(info.root),
        }

    def _build_snapshot(self) -> dict[str, Any]:
        visible = [s for s in self._scanner.sessions() if not s.hidden]
        labels = project_labels(s.cwd for s in visible if s.cwd)
        rows = [self._row(info, labels, self._state_for(info.session_id)[0]) for info in visible]
        counts: dict[str, int] = {}
        costs: dict[str, float] = {}
        for row in rows:
            cwd = row["projectKey"]
            if cwd:
                counts[cwd] = counts.get(cwd, 0) + 1
                costs[cwd] = costs.get(cwd, 0.0) + row["cost"]
        projects = sorted(
            ({"key": cwd, "label": labels[cwd], "count": n, "cost": round(costs[cwd], 4)} for cwd, n in counts.items()),
            key=lambda p: str(p["label"]).casefold(),
        )
        warnings = []
        if not self._live.available():
            warnings.append("Claude's live session registry was not found, so open tabs cannot be detected.")
        if self._live_failed:
            warnings.append("Couldn't read running Claude processes; showing the last known state.")
        if not self._scanner.fts_available:
            warnings.append("Full-text search is unavailable; search only covers names, projects and branches.")
        profiles = [
            {
                "key": str(root),
                "label": label,
                "default": root == self._default_root,
                "count": sum(1 for r in rows if r["profileKey"] == str(root)),
            }
            for root, label in self._profiles.items()
        ]
        return {
            "sessions": rows,
            "projects": projects,
            "profiles": profiles,
            "warnings": warnings,
            "warningDays": 7,
        }


def usage_breakdown(info: SessionInfo) -> dict[str, Any]:
    """Tokens and estimated cost per model, including the session's subagents."""
    merged = merge_usage(info.usage, info.subagent_usage)
    models: dict[str, dict[str, Any]] = {}
    for key, tokens in merged.items():
        model = split_key(key)[0]
        entry = models.setdefault(
            model,
            {
                "model": model,
                "label": model_label(model),
                "cost": 0.0,
                "priced": True,
                "input": 0,
                "cacheWrite": 0,
                "cacheRead": 0,
                "output": 0,
            },
        )
        cost = bucket_cost(key, tokens)
        if cost is None:
            entry["priced"] = False
        else:
            entry["cost"] += cost
        entry["input"] += tokens[INPUT]
        entry["cacheWrite"] += tokens[CACHE_WRITE_5M] + tokens[CACHE_WRITE_1H]
        entry["cacheRead"] += tokens[CACHE_READ]
        entry["output"] += tokens[OUTPUT]
    total = total_cost(merged)
    return {
        "cost": round(total.usd, 4),
        "partial": total.partial,
        "subagentCost": round(total_cost(info.subagent_usage).usd, 4),
        "models": sorted(models.values(), key=lambda m: -float(m["cost"])),
        "pricesAsOf": PRICES_AS_OF,
    }


def model_label(model: str) -> str:
    """claude-opus-5-5 -> Opus 5.5"""
    parts = model.removeprefix("claude-").split("-")
    if not parts or not parts[0].isalpha():
        return model
    return " ".join([parts[0].capitalize(), ".".join(p for p in parts[1:] if p.isdigit())]).strip()


def build_resume_command(info: SessionInfo, default_root: Path) -> str:
    if not info.cwd:
        raise ValueError("session has no cwd")
    parts = ["cd", shlex.quote(info.cwd), "&&", *_config_env(info.root, default_root)]
    parts += ["claude", "--resume", shlex.quote(info.session_id)]
    return " ".join(parts)


def build_new_command(cwd: str, root: Path, default_root: Path) -> str:
    return " ".join(["cd", shlex.quote(cwd), "&&", *_config_env(root, default_root), "claude"])


def _config_env(root: Path, default_root: Path) -> list[str]:
    return [] if root == default_root else [f"CLAUDE_CONFIG_DIR={shlex.quote(str(root))}"]


def _resolve_folder(cwd: object) -> str:
    """A folder typed or picked in the panel: absolute (or ~), existing, and a directory."""
    if not isinstance(cwd, str) or not cwd.strip() or len(cwd) > 1024 or "\0" in cwd:
        raise OpenError("bad_folder", "Choose a folder.")
    path = Path(os.path.expanduser(cwd.strip()))
    if not path.is_absolute():
        raise OpenError("bad_folder", "Use a full path, like ~/projects/app.")
    if not path.is_dir():
        raise OpenError("bad_folder", f"No such folder: {cwd.strip()}")
    return os.path.normpath(path)


def _require_dir(cwd: str | None) -> None:
    if not cwd or not os.path.isdir(cwd):
        raise OpenError("cwd_missing", f"The session's folder no longer exists: {cwd or 'unknown'}")


def _index_live(processes: list[LiveProcess]) -> dict[str, list[LiveProcess]]:
    by_session: dict[str, list[LiveProcess]] = {}
    for proc in processes:
        by_session.setdefault(proc.session_id, []).append(proc)
    return by_session


def _tab_title(name: str) -> str:
    return name if len(name) <= TAB_TITLE_MAX else name[: TAB_TITLE_MAX - 1] + "…"


def _fold(text: str) -> str:
    """Case- and accent-insensitive form for in-memory matching (é -> e)."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))
