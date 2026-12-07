"""Data shared between the indexer, live detection, the iTerm2 bridge and the web layer."""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

SESSION_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def is_valid_session_id(value: object) -> bool:
    return isinstance(value, str) and SESSION_ID_RE.fullmatch(value) is not None


@dataclass(frozen=True, slots=True)
class SessionInfo:
    """One Claude Code session as derived from its transcript."""

    session_id: str
    root: Path
    path: Path
    cwd: str | None
    git_branch: str | None
    name: str
    claude_title: str | None
    first_prompt: str | None
    last_prompt: str | None
    recap: str | None
    last_reply: str | None
    last_active: float | None
    started_at: float | None
    prompt_count: int
    reply_count: int
    versions: tuple[str, ...]
    file_mtime: float
    # Token buckets keyed by pricing.bucket_key, for this session and for the subagents it spawned.
    usage: dict[str, list[int]]
    subagent_usage: dict[str, list[int]]
    hidden: bool

    @property
    def project(self) -> str:
        return Path(self.cwd).name if self.cwd else ""

    @property
    def message_count(self) -> int:
        return self.prompt_count + self.reply_count


@dataclass(frozen=True, slots=True)
class TmuxPane:
    """Where a Claude process runs inside tmux: server socket, session name, window and pane ids."""

    socket: str
    session: str
    window: str
    pane: str


@dataclass(frozen=True, slots=True)
class LiveProcess:
    """A running `claude` process from `<root>/sessions/<pid>.json`."""

    pid: int
    session_id: str
    root: Path
    kind: str
    status: str
    tty: str | None
    # "sdk-cli" = headless child of `claude remote-control` (a session started from the phone or web).
    entrypoint: str = ""
    tmux: TmuxPane | None = None
    # ttys of tmux clients currently showing this process's window (a tab attached to it).
    viewer_ttys: tuple[str, ...] = ()

    @property
    def headless(self) -> bool:
        return self.entrypoint == "sdk-cli"


@dataclass(frozen=True, slots=True)
class TermSession:
    """A tab or pane in the terminal app, identified by the terminal's own id."""

    session_id: str
    tty: str | None


class OpenState(StrEnum):
    OPEN = "open"
    ELSEWHERE = "elsewhere"
    CLOSED = "closed"
