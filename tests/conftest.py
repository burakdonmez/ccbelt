"""Shared fixtures: synthetic Claude Code config roots and transcript records (never real data)."""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from ccbelt.model import LiveProcess, TermSession

TS = "2026-11-20T10:{:02d}:00.000Z"


def ts(minute: int) -> str:
    return TS.format(minute)


def user(text: Any, minute: int = 0, cwd: str = "/work/app", branch: str = "main", **extra: Any) -> dict[str, Any]:
    return {
        "type": "user",
        "message": {"role": "user", "content": text},
        "timestamp": ts(minute),
        "cwd": cwd,
        "gitBranch": branch,
        "version": "2.1.300",
        "isSidechain": False,
        **extra,
    }


def assistant(
    reply_id: str,
    text: str | None = "Done.",
    minute: int = 1,
    model: str = "claude-opus-5-5",
    usage: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    content = (
        [{"type": "text", "text": text}] if text is not None else [{"type": "tool_use", "id": "t", "name": "Bash"}]
    )
    message: dict[str, Any] = {"id": reply_id, "role": "assistant", "model": model, "content": content}
    if usage is not None:
        message["usage"] = usage
    return {
        "type": "assistant",
        "message": message,
        "timestamp": ts(minute),
        "cwd": "/work/app",
        "gitBranch": "main",
        "version": "2.1.300",
        "isSidechain": False,
        **extra,
    }


def usage(fresh: int = 0, written: int = 0, read: int = 0, out: int = 0, **extra: Any) -> dict[str, Any]:
    return {
        "input_tokens": fresh,
        "cache_creation_input_tokens": written,
        "cache_read_input_tokens": read,
        "output_tokens": out,
        **extra,
    }


def jsonl(records: Iterable[dict[str, Any]]) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


@dataclass
class FakeRoot:
    """A Claude config dir on disk with helpers to write transcripts into it."""

    path: Path

    def session(
        self, records: Iterable[dict[str, Any]], session_id: str | None = None, project: str = "-work-app"
    ) -> Path:
        sid = session_id or str(uuid.uuid4())
        file = self.path / "projects" / project / f"{sid}.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(jsonl(records))
        return file

    def subagent(self, session_file: Path, records: Iterable[dict[str, Any]], name: str = "agent-a1") -> Path:
        file = session_file.with_suffix("") / "subagents" / f"{name}.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(jsonl(records))
        return file

    def live(self, pid: int, session_id: str, **extra: Any) -> Path:
        file = self.path / "sessions" / f"{pid}.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"pid": pid, "sessionId": session_id, "kind": "interactive", **extra}))
        return file


@pytest.fixture
def make_root(tmp_path: Path) -> Callable[[str], FakeRoot]:
    def factory(name: str = ".claude") -> FakeRoot:
        root = tmp_path / "home" / name
        (root / "projects").mkdir(parents=True, exist_ok=True)
        return FakeRoot(root.resolve())

    return factory


@dataclass
class FakeLive:
    procs: list[LiveProcess] = field(default_factory=list)
    is_available: bool = True
    fail: bool = False

    def processes(self) -> list[LiveProcess]:
        if self.fail:
            raise RuntimeError("live lookup failed")
        return list(self.procs)

    def available(self) -> bool:
        return self.is_available

    stop_fails: bool = False
    stopped: list[int] = field(default_factory=list)

    def stop(self, procs: list[LiveProcess], timeout: float) -> bool:
        if self.stop_fails:
            return False
        pids = {p.pid for p in procs}
        self.stopped.extend(sorted(pids))
        self.procs = [p for p in self.procs if p.pid not in pids]
        return True


@dataclass
class FakeTerminal:
    """Stands in for the terminal: a list of sessions with ttys; records what it was asked to do."""

    tabs: list[TermSession] = field(default_factory=list)
    opened: list[tuple[str, str]] = field(default_factory=list)
    focused: list[str] = field(default_factory=list)
    next_tty: int = 100

    async def sessions(self) -> list[TermSession]:
        return list(self.tabs)

    async def open_tab(self, command: str, title: str) -> TermSession:
        self.opened.append((command, title))
        session = TermSession(f"iterm-{len(self.opened)}", f"/dev/ttys{self.next_tty}")
        self.next_tty += 1
        self.tabs.append(session)
        return session

    async def focus(self, session_id: str) -> bool:
        if any(t.session_id == session_id for t in self.tabs):
            self.focused.append(session_id)
            return True
        return False

    async def window_hint(self, session_id: str, *, opened: bool = False) -> dict[str, Any] | None:
        return {"tab": session_id}
