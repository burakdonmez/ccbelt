"""Wires the modules together: inside iTerm2's Python API on macOS, next to WezTerm on Linux."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
import tempfile
from pathlib import Path
from typing import Any

from ccbelt.config import Config, ensure_state_dir
from ccbelt.indexer.scanner import Scanner
from ccbelt.indexer.store import Store
from ccbelt.live.registry import ClaudeRegistry
from ccbelt.model import TermSession
from ccbelt.service import Clipboard, OpenError, SessionService
from ccbelt.terminal import Terminal
from ccbelt.userdata import UserData
from ccbelt.watcher import Watcher
from ccbelt.web.server import Broadcaster, PanelServer

logger = logging.getLogger(__name__)


class _Running:
    """The pieces every backend shares, started and ready to serve."""

    def __init__(self, config: Config, terminal: Terminal, clipboard: Clipboard | None) -> None:
        store = Store(config.db_path)
        scanner = Scanner(store, config.roots)
        userdata = UserData(config.userdata_path)
        self.service = SessionService(
            scanner,
            ClaudeRegistry(config.roots),
            terminal,
            userdata,
            config.default_root,
            config.profiles(),
            clipboard=clipboard,
        )
        self.broadcaster = Broadcaster()
        self.watcher = Watcher(self.service, self.broadcaster)
        self.server = PanelServer(self.service, self.broadcaster, on_action=self.watcher.poke)

    async def start(self, config: Config) -> None:
        await self.service.refresh()
        await self.server.start()
        _write_private(config.url_path, self.server.url + "\n")


def serve(config: Config) -> None:
    if sys.platform == "darwin":
        serve_iterm(config)
    else:
        serve_wezterm(config)


def serve_iterm(config: Config) -> None:
    """Block until iTerm2 quits. Auth comes from ITERM2_COOKIE (AutoLaunch) or an AppleScript prompt."""
    import iterm2

    from ccbelt.iterm.bridge import ITermBridge

    ensure_state_dir(config.state_dir)
    logger.info("starting (iTerm2); roots=%s", [str(r) for r in config.roots])

    async def main(connection: Any) -> None:
        bridge = await ITermBridge.connect(connection)
        running = _Running(config, bridge, _pbcopy)
        await running.start(config)
        await bridge.register_tool(running.server.url)
        logger.info("registered Toolbelt tool; open it from View > Toolbelt")

        monitors = bridge.watch_layout(running.watcher.poke)
        try:
            await running.watcher.run()
        finally:
            for task in monitors:
                task.cancel()
            config.url_path.unlink(missing_ok=True)

    iterm2.run_forever(main)


def serve_wezterm(config: Config) -> None:
    """Run until stopped (systemd sends SIGTERM). WezTerm may start and quit any number of times meanwhile."""
    from ccbelt.wezterm.bridge import WezTermBridge, find_wezterm

    ensure_state_dir(config.state_dir)
    wezterm = find_wezterm(config.wezterm_path)
    logger.info("starting (WezTerm at %s); roots=%s", wezterm, [str(r) for r in config.roots])

    async def main() -> None:
        running = _Running(config, WezTermBridge(wezterm), None)
        await running.start(config)
        logger.info("panel server ready at %s", running.server.url.split("?", 1)[0])
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, stop.set)
        watcher = asyncio.create_task(running.watcher.run())
        try:
            await stop.wait()
        finally:
            watcher.cancel()
            await running.server.stop()
            config.url_path.unlink(missing_ok=True)

    asyncio.run(main())


async def _pbcopy(text: str) -> None:
    proc = await asyncio.create_subprocess_exec("/usr/bin/pbcopy", stdin=asyncio.subprocess.PIPE)
    await proc.communicate(text.encode())


def _write_private(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


class PreviewTerminal:
    """Stands in for the terminal in preview mode: no tabs to match, and nothing can be opened."""

    async def sessions(self) -> list[TermSession]:
        return []

    async def open_tab(self, command: str, title: str) -> TermSession:
        raise OpenError("preview", "Preview mode: opening tabs needs the panel running next to your terminal.")

    async def focus(self, session_id: str) -> bool:
        return False

    async def window_hint(self, session_id: str, *, opened: bool = False) -> dict[str, Any] | None:
        return None


def serve_preview(config: Config) -> None:
    """Serve the panel without a terminal, for working on the UI in a browser.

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
