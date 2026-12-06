"""What the service needs from a terminal app. The macOS and WezTerm bridges implement it."""

from __future__ import annotations

from typing import Any, Protocol

from ccbelt.model import TermSession


class Terminal(Protocol):
    async def sessions(self) -> list[TermSession]: ...

    async def open_tab(self, command: str, title: str) -> TermSession: ...

    async def focus(self, session_id: str) -> bool: ...

    async def window_hint(self, session_id: str, *, opened: bool = False) -> dict[str, Any] | None:
        """What a client needs to bring the tab's window to the front itself, if the terminal can't.

        `opened` is true right after `open_tab`, when window titles may not have caught up yet.
        """
        ...


class TerminalChoice(Protocol):
    """Which terminal opens new tabs, where there is more than one (macOS: Terminal.app or iTerm2)."""

    def settings(self) -> dict[str, Any]: ...

    def choose(self, terminal: object) -> dict[str, Any]:
        """Store the choice and return the new settings. Raises OpenError for an unknown terminal."""
        ...
