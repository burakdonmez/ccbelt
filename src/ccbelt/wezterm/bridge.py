"""The only module that talks to WezTerm, through its `wezterm cli` command.

Pane ids are WezTerm's own and play the role of iTerm2 session ids. `wezterm cli list` reports
each pane's tty, so open tabs are matched to Claude processes exactly as on macOS.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from ccbelt.model import TermSession

logger = logging.getLogger(__name__)

WM_CLASS = "org.wezfurlong.wezterm"
CLI_TIMEOUT_SECONDS = 5.0
START_TIMEOUT_SECONDS = 10.0

# (argv, extra environment) -> (exit code, stdout, stderr)
Runner = Callable[[list[str], dict[str, str]], Awaitable[tuple[int, bytes, bytes]]]
Launcher = Callable[[list[str]], None]
SocketFinder = Callable[[], Path | None]

_PROC = Path("/proc")


class WezTermError(RuntimeError):
    pass


def find_wezterm(configured: str | None = None, home: Path | None = None) -> str:
    """The wezterm executable: config.toml's `wezterm_path`, then PATH, then ~/.local/bin."""
    if configured:
        return os.path.expanduser(configured)
    found = shutil.which("wezterm")
    if found:
        return found
    local = (home or Path.home()) / ".local" / "bin" / "wezterm"
    return str(local) if local.exists() else "wezterm"


def find_gui_socket(runtime_dir: Path | None = None, proc_root: Path = _PROC) -> Path | None:
    """The socket of the newest running WezTerm GUI, or None.

    Left to itself, `wezterm cli` follows a symlink named after the display, such as
    `wayland-wayland-0-org.wezfurlong.wezterm`. A service has both WAYLAND_DISPLAY and DISPLAY,
    so it picks the Wayland link even when the GUI runs under XWayland, and that link can point at
    a GUI that has quit. The `gui-sock-<pid>` files carry the pid, which can be checked.
    """
    runtime = runtime_dir or Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
    candidates: list[tuple[float, Path]] = []
    for sock in (runtime / "wezterm").glob("gui-sock-*"):
        pid = sock.name.removeprefix("gui-sock-")
        if not pid.isdigit():
            continue
        try:
            alive = (proc_root / pid / "comm").read_text().strip().startswith("wezterm-gui")
            mtime = sock.stat().st_mtime
        except OSError:
            continue
        if alive:
            candidates.append((mtime, sock))
    return max(candidates)[1] if candidates else None


class WezTermBridge:
    def __init__(
        self,
        wezterm: str,
        runner: Runner | None = None,
        launcher: Launcher | None = None,
        start_timeout: float = START_TIMEOUT_SECONDS,
        poll_interval: float = 0.2,
        socket_finder: SocketFinder | None = None,
    ) -> None:
        self._wezterm = wezterm
        self._run = runner or _run
        self._launch = launcher or _launch_detached
        self._start_timeout = start_timeout
        self._poll_interval = poll_interval
        self._find_socket = socket_finder or find_gui_socket

    async def sessions(self) -> list[TermSession]:
        return [TermSession(str(p["pane_id"]), _tty(p)) for p in await self._panes() or []]

    async def open_tab(self, command: str, title: str) -> TermSession:
        panes = await self._panes()
        if panes:
            window = await self._target_window(panes)
            out = await self._cli("spawn", "--window-id", str(window), "--cwd", str(Path.home()))
            pane_id = out.decode().strip()
            if not pane_id.isdigit():
                raise WezTermError(f"unexpected output from wezterm cli spawn: {pane_id[:80]!r}")
        else:
            pane_id = await self._start_gui()
        # Typed into the user's shell rather than run as the tab's program, so their PATH and
        # aliases load and the tab stays open after `claude` exits. --no-paste: a bracketed paste
        # would sit in the prompt instead of running.
        await self._cli("send-text", "--no-paste", "--pane-id", pane_id, command + "\n")
        try:
            await self._cli("set-tab-title", "--pane-id", pane_id, title)
        except WezTermError:
            logger.debug("could not set the tab title", exc_info=True)
        tty = next((_tty(p) for p in await self._panes() or [] if str(p.get("pane_id")) == pane_id), None)
        return TermSession(pane_id, tty)

    async def focus(self, session_id: str) -> bool:
        if not session_id.isdigit():
            return False
        try:
            await self._cli("activate-pane", "--pane-id", session_id)
        except WezTermError:
            return False
        return True

    async def window_hint(self, session_id: str, *, opened: bool = False) -> dict[str, Any] | None:
        """WezTerm can switch tabs but GNOME won't let it raise its window; the extension does that."""
        panes = await self._panes() or []
        pane = next((p for p in panes if str(p.get("pane_id")) == session_id), None)
        clients = await self._clients()
        pids = sorted({c["pid"] for c in clients if isinstance(c.get("pid"), int)})
        if pane is None and not pids:
            return None
        return {
            "wmClass": WM_CLASS,
            "pids": pids,
            # A new tab's window title updates a moment later; the most recent window is right anyway.
            "title": pane.get("window_title") if pane and not opened else None,
        }

    # Internals

    async def _panes(self) -> list[dict[str, Any]] | None:
        """Every pane, or None when no WezTerm GUI is running."""
        try:
            out = await self._cli("list", "--format", "json")
        except WezTermError:
            return None
        return _json_list(out)

    async def _clients(self) -> list[dict[str, Any]]:
        try:
            out = await self._cli("list-clients", "--format", "json")
        except WezTermError:
            return []
        return _json_list(out)

    async def _target_window(self, panes: list[dict[str, Any]]) -> int:
        """The window of the pane the user focused last, like iTerm2's current window."""
        windows = {p.get("pane_id"): p.get("window_id") for p in panes}
        clients = sorted(await self._clients(), key=_idle_seconds)
        for client in clients:
            window = windows.get(client.get("focused_pane_id"))
            if isinstance(window, int):
                return window
        first = panes[0].get("window_id")
        if not isinstance(first, int):
            raise WezTermError("wezterm cli list returned panes without a window id")
        return first

    async def _start_gui(self) -> str:
        self._launch([self._wezterm, "start", "--cwd", str(Path.home())])
        deadline = time.monotonic() + self._start_timeout
        while time.monotonic() < deadline:
            panes = await self._panes()
            if panes:
                return str(panes[0]["pane_id"])
            await asyncio.sleep(self._poll_interval)
        raise WezTermError("WezTerm did not start in time")

    async def _cli(self, *args: str) -> bytes:
        socket = self._find_socket()
        if socket is None:
            raise WezTermError("WezTerm is not running")
        argv = [self._wezterm, "cli", "--no-auto-start", *args]
        try:
            code, out, err = await self._run(argv, {"WEZTERM_UNIX_SOCKET": str(socket)})
        except (OSError, TimeoutError) as exc:
            raise WezTermError(f"could not run wezterm: {exc}") from exc
        if code != 0:
            raise WezTermError(err.decode(errors="replace").strip() or f"wezterm cli {args[0]} failed")
        return out


async def _run(argv: list[str], env: dict[str, str]) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, **env},
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), CLI_TIMEOUT_SECONDS)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out, err


def _launch_detached(argv: list[str]) -> None:
    """Start WezTerm outside ccbelt's own systemd unit, so restarting ccbelt never closes it."""
    systemd_run = shutil.which("systemd-run")
    if systemd_run:
        # A scope of its own: it outlives our unit, however WezTerm forks.
        argv = [systemd_run, "--user", "--scope", "--collect", "--quiet", "--", *argv]
    subprocess.Popen(  # noqa: S603 - fixed argv, no shell
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True
    )


def _json_list(raw: bytes) -> list[dict[str, Any]]:
    try:
        data = json.loads(raw or b"[]")
    except ValueError:
        logger.warning("wezterm cli returned invalid JSON")
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _tty(pane: dict[str, Any]) -> str | None:
    tty = pane.get("tty_name")
    return tty if isinstance(tty, str) and tty else None


def _idle_seconds(client: dict[str, Any]) -> float:
    idle = client.get("idle_time")
    if isinstance(idle, dict):
        return float(idle.get("secs", 0)) + float(idle.get("nanos", 0)) / 1e9
    return float("inf")
