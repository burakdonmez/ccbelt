"""Wires the modules together: driving Terminal.app / iTerm2 on macOS, next to WezTerm on Linux."""

from __future__ import annotations

import asyncio
import logging
import os
import select
import shutil
import signal
import sys
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from ccbelt.config import Config, ensure_state_dir
from ccbelt.indexer.scanner import Scanner
from ccbelt.indexer.store import Store
from ccbelt.live.registry import ClaudeRegistry
from ccbelt.model import TermSession
from ccbelt.service import Clipboard, Notify, OpenError, SessionService
from ccbelt.terminal import Terminal, TerminalChoice
from ccbelt.userdata import UserData
from ccbelt.watcher import Watcher
from ccbelt.web.server import Broadcaster, PanelServer

logger = logging.getLogger(__name__)


class _Running:
    """The pieces every backend shares, started and ready to serve."""

    def __init__(
        self,
        config: Config,
        make_terminal: Callable[[UserData], Terminal],
        clipboard: Clipboard | None,
        choice: Callable[[Terminal], TerminalChoice | None] = lambda _: None,
        notify: Notify | None = None,
    ) -> None:
        store = Store(config.db_path)
        scanner = Scanner(store, config.roots)
        userdata = UserData(config.userdata_path)
        terminal = make_terminal(userdata)
        self.service = SessionService(
            scanner,
            ClaudeRegistry(config.roots),
            terminal,
            userdata,
            config.default_root,
            config.profiles(),
            clipboard=clipboard,
            notify=notify,
        )
        self.broadcaster = Broadcaster()
        self.watcher = Watcher(self.service, self.broadcaster)
        port, token = _previous_address(config.url_path)
        self.server = PanelServer(
            self.service, self.broadcaster, on_action=self.watcher.poke, terminal_choice=choice(terminal), token=token
        )
        self._port = port

    async def start(self, config: Config) -> None:
        await self.service.refresh()
        await self.server.start(self._port)
        _write_private(config.url_path, self.server.url + "\n")

    async def run_until(self, stop: asyncio.Event) -> None:
        watcher = asyncio.create_task(self.watcher.run())
        try:
            await stop.wait()
        finally:
            watcher.cancel()
            await self.server.stop()


def serve(config: Config, *, menubar: bool = False) -> None:
    if sys.platform == "darwin":
        serve_mac(config, menubar=menubar)
    else:
        serve_wezterm(config)


def serve_mac(config: Config, *, menubar: bool = False) -> None:
    """Run until stopped. Terminal.app and iTerm2 are driven with AppleScript, from outside.

    With `menubar`, the ccbelt app started us: the URL goes to stdout for it, and we exit when it
    closes our stdin (it quit or crashed).
    """
    from ccbelt.macos.bridge import MacTerminals

    ensure_state_dir(config.state_dir)
    logger.info("starting (macOS); roots=%s", [str(r) for r in config.roots])

    async def main() -> None:
        running = _Running(config, MacTerminals, _pbcopy, choice=lambda t: t if isinstance(t, MacTerminals) else None)
        await running.start(config)
        logger.info("panel server ready at %s", running.server.url.split("?", 1)[0])
        stop = _stop_on_signals()
        if menubar:
            sys.stdout.write(f"CCBELT_URL {running.server.url}\n")
            sys.stdout.flush()
            # A daemon thread: an executor thread blocked on stdin would hold up shutdown.
            loop = asyncio.get_running_loop()
            threading.Thread(target=_wait_for_eof, args=(stop, loop), daemon=True).start()
        # panel.url is kept on exit: the Toolbelt registered this address, and the next start reuses it.
        await running.run_until(stop)

    asyncio.run(main())


def serve_wezterm(config: Config) -> None:
    """Run until stopped (systemd sends SIGTERM). WezTerm may start and quit any number of times meanwhile."""
    from ccbelt.wezterm.bridge import WezTermBridge, find_wezterm

    ensure_state_dir(config.state_dir)
    wezterm = find_wezterm(config.wezterm_path)
    logger.info("starting (WezTerm at %s); roots=%s", wezterm, [str(r) for r in config.roots])

    async def main() -> None:
        running = _Running(config, lambda _: WezTermBridge(wezterm), None, notify=_notify_send)
        await running.start(config)
        logger.info("panel server ready at %s", running.server.url.split("?", 1)[0])
        try:
            await running.run_until(_stop_on_signals())
        finally:
            config.url_path.unlink(missing_ok=True)

    asyncio.run(main())


def _stop_on_signals() -> asyncio.Event:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    return stop


def _wait_for_eof(stop: asyncio.Event, loop: asyncio.AbstractEventLoop) -> None:
    """Block until stdin reaches end of file (the app quit or crashed), then stop the server.

    select + os.read rather than sys.stdin: a non-blocking pipe makes a buffered read return None
    at once, which would look like end of file.
    """
    fd = sys.stdin.fileno()
    reason = "the ccbelt app closed our stdin"
    while True:
        try:
            select.select([fd], [], [])
            if not os.read(fd, 4096):
                break
        except (BlockingIOError, InterruptedError):
            continue
        except OSError as exc:
            reason = f"reading stdin failed ({exc})"
            break
    logger.info("%s; stopping", reason)
    loop.call_soon_threadsafe(stop.set)


def _previous_address(url_path: Path) -> tuple[int, str | None]:
    """The port and token of the last run, so the address the Toolbelt registered stays valid."""
    try:
        parsed = urlsplit(url_path.read_text(encoding="utf-8").strip())
        token = parse_qs(parsed.query).get("t", [""])[0]
        port = parsed.port or 0
    except (OSError, ValueError):
        return 0, None
    if parsed.hostname != "127.0.0.1" or len(token) < 32:
        return 0, None
    return port, token


async def _pbcopy(text: str) -> None:
    proc = await asyncio.create_subprocess_exec("/usr/bin/pbcopy", stdin=asyncio.subprocess.PIPE)
    await proc.communicate(text.encode())


async def _notify_send(title: str, body: str) -> None:
    """A GNOME desktop notification; silently skipped where notify-send is missing."""
    if not shutil.which("notify-send"):
        return
    proc = await asyncio.create_subprocess_exec(
        "notify-send", "--app-name=ccbelt", "--icon=dialog-information", "--", title, body
    )
    await asyncio.wait_for(proc.wait(), timeout=5)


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
