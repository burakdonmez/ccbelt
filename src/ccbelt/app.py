"""Wires the modules together and runs inside iTerm2's Python API connection."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import iterm2

from ccbelt.config import Config, ensure_state_dir
from ccbelt.indexer.scanner import Scanner
from ccbelt.indexer.store import Store
from ccbelt.iterm.bridge import ITermBridge
from ccbelt.live.registry import ClaudeRegistry
from ccbelt.model import ITermSession
from ccbelt.service import OpenError, SessionService
from ccbelt.userdata import UserData
from ccbelt.watcher import Watcher
from ccbelt.web.server import Broadcaster, PanelServer

logger = logging.getLogger(__name__)


def serve(config: Config) -> None:
    """Block until iTerm2 quits. Auth comes from ITERM2_COOKIE (AutoLaunch) or an AppleScript prompt."""
    ensure_state_dir(config.state_dir)
    logger.info("starting; roots=%s", [str(r) for r in config.roots])

    async def main(connection: Any) -> None:
        bridge = await ITermBridge.connect(connection)
        store = Store(config.db_path)
        scanner = Scanner(store, config.roots)
        userdata = UserData(config.userdata_path)
        service = SessionService(
            scanner, ClaudeRegistry(config.roots), bridge, userdata, config.default_root, config.profiles()
        )
        broadcaster = Broadcaster()
        watcher = Watcher(service, broadcaster)
        server = PanelServer(service, broadcaster, on_action=watcher.poke)

        await service.refresh()
        await server.start()
        await bridge.register_tool(server.url)
        _write_private(config.url_path, server.url + "\n")
        logger.info("registered Toolbelt tool; open it from View > Toolbelt")

        monitors = bridge.watch_layout(watcher.poke)
        try:
            await watcher.run()
        finally:
            for task in monitors:
                task.cancel()
            config.url_path.unlink(missing_ok=True)

    iterm2.run_forever(main)


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


class PreviewTerminal:
    """Stands in for iTerm2 in preview mode: no tabs to match, and nothing can be opened."""

    async def sessions(self) -> list[ITermSession]:
        return []

    async def open_tab(self, command: str, title: str) -> ITermSession:
        raise OpenError("preview", "Preview mode: opening tabs needs the panel running inside iTerm2.")

    async def focus(self, session_id: str) -> bool:
        return False


def serve_preview(config: Config) -> None:
    """Serve the panel without iTerm2, for working on the UI in a browser.

    Uses real session data but a throwaway cache and user-data dir, so it never touches the
    running instance's files.
    """

    async def main() -> None:
        scratch = Path(tempfile.mkdtemp(prefix="ccbelt-preview-"))
        store = Store(scratch / "index.sqlite3")
        userdata = UserData(scratch / "userdata.sqlite3")
        scanner = Scanner(store, config.roots)
        live = ClaudeRegistry(config.roots)
        service = SessionService(scanner, live, PreviewTerminal(), userdata, config.default_root, config.profiles())
        broadcaster = Broadcaster()
        watcher = Watcher(service, broadcaster)
        server = PanelServer(service, broadcaster, on_action=watcher.poke)
        await service.refresh()
        await server.start()
        sys.stdout.write(f"Preview panel: {server.url}\n")
        sys.stdout.flush()
        await watcher.run()

    asyncio.run(main())
