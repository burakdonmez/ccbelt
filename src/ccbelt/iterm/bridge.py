"""The only module that talks to iTerm2. Everything else depends on the `Terminal` protocol."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Protocol

import iterm2

from ccbelt.model import ITermSession

logger = logging.getLogger(__name__)

TOOL_IDENTIFIER = "ccbelt.sessions"
TOOL_DISPLAY_NAME = "Claude Sessions"


class Terminal(Protocol):
    async def sessions(self) -> list[ITermSession]: ...

    async def open_tab(self, command: str, title: str) -> ITermSession: ...

    async def focus(self, session_id: str) -> bool: ...


class ITermBridge:
    def __init__(self, connection: Any, app: Any) -> None:
        self._connection = connection
        self._app = app
        self._tty_cache: dict[str, str | None] = {}

    @classmethod
    async def connect(cls, connection: Any) -> ITermBridge:
        app = await iterm2.async_get_app(connection)
        return cls(connection, app)

    async def register_tool(self, url: str) -> None:
        await iterm2.tool.async_register_web_view_tool(self._connection, TOOL_DISPLAY_NAME, TOOL_IDENTIFIER, False, url)

    async def sessions(self) -> list[ITermSession]:
        found: list[ITermSession] = []
        for window in self._app.windows:
            for tab in window.tabs:
                for session in tab.all_sessions:
                    found.append(ITermSession(session.session_id, await self._tty(session)))
        live_ids = {s.session_id for s in found}
        for stale in [sid for sid in self._tty_cache if sid not in live_ids]:
            del self._tty_cache[stale]
        return found

    async def open_tab(self, command: str, title: str) -> ITermSession:
        window = self._app.current_window
        if window is None:
            window = await iterm2.Window.async_create(self._connection)
            if window is None:
                raise RuntimeError("iTerm2 could not create a window")
            tab = window.current_tab
        else:
            tab = await window.async_create_tab()
        if tab is None:
            raise RuntimeError("iTerm2 could not create a tab")
        session = tab.current_session
        if session is None:
            raise RuntimeError("iTerm2 created a tab without a session")
        await tab.async_set_title(_escape_interpolation(title))
        # Typed into the user's login shell (not passed as the tab's command) so their PATH, nvm, etc.
        # load and the tab survives after `claude` exits.
        await session.async_send_text(command + "\n")
        return ITermSession(session.session_id, await self._tty(session))

    async def focus(self, session_id: str) -> bool:
        session = self._app.get_session_by_id(session_id)
        if session is None:
            return False
        await self._app.async_activate()
        await session.async_activate(select_tab=True, order_window_front=True)
        return True

    def watch_layout(self, on_change: Callable[[], None]) -> list[asyncio.Task[None]]:
        """Call `on_change` whenever sessions are created, closed or moved."""
        return [
            asyncio.create_task(self._monitor(iterm2.LayoutChangeMonitor, on_change)),
            asyncio.create_task(self._monitor(iterm2.SessionTerminationMonitor, on_change)),
            asyncio.create_task(self._monitor(iterm2.NewSessionMonitor, on_change)),
        ]

    async def _monitor(self, monitor_cls: Any, on_change: Callable[[], None]) -> None:
        async with monitor_cls(self._connection) as monitor:
            while True:
                await monitor.async_get()
                on_change()

    async def _tty(self, session: Any) -> str | None:
        sid: str = session.session_id
        if sid not in self._tty_cache:
            tty = await session.async_get_variable("tty")
            self._tty_cache[sid] = tty if isinstance(tty, str) and tty else None
        return self._tty_cache[sid]


def _escape_interpolation(title: str) -> str:
    # Tab titles are iTerm2 interpolated strings, where `\(` starts an expression.
    return title.replace("\\", "\\\\")
