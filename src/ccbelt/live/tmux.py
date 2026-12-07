"""Claude sessions that run inside tmux: where their pane lives and which clients are looking at it.

Claude's registry records `tmux: "<session>:<window_id>.<pane_id>"` but not the server, so the
socket comes from the process's own `TMUX` variable (`<socket>,<server pid>,<session index>`).
"""

from __future__ import annotations

import logging
import re
import shlex
import shutil
import subprocess

import psutil

from ccbelt.model import TmuxPane

logger = logging.getLogger(__name__)

_LOCATION_RE = re.compile(r"^(?P<session>.+):(?P<window>@\d+)\.(?P<pane>%\d+)$")
_TIMEOUT_SECONDS = 2.0


def locate(pid: int, location: object) -> TmuxPane | None:
    if not isinstance(location, str) or (match := _LOCATION_RE.match(location)) is None:
        return None
    try:
        tmux_env = psutil.Process(pid).environ().get("TMUX", "")
    except psutil.Error:
        return None
    socket = tmux_env.split(",", 1)[0]
    if not socket.startswith("/"):
        return None
    return TmuxPane(socket, match["session"], match["window"], match["pane"])


def viewers(socket: str) -> dict[str, list[str]]:
    """Window id -> ttys of the clients attached to this server that currently show that window."""
    tmux = shutil.which("tmux")
    if tmux is None:
        return {}
    try:
        out = subprocess.run(  # noqa: S603 - argv list, socket path from our own process table
            [tmux, "-S", socket, "list-clients", "-F", "#{window_id} #{client_tty}"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_SECONDS,
            check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        logger.debug("tmux list-clients failed for %s", socket, exc_info=True)
        return {}
    found: dict[str, list[str]] = {}
    for line in out.splitlines():
        window, _, tty = line.partition(" ")
        if window and tty:
            found.setdefault(window, []).append(tty)
    return found


def attach_command(pane: TmuxPane) -> str:
    """Show the pane's window in a new client without changing what other clients see.

    A grouped session shares the windows but has its own current window, and goes away when its
    tab closes. The Claude process itself is untouched.
    """
    return " ".join(
        [
            "tmux",
            "-S",
            shlex.quote(pane.socket),
            "new-session",
            "-t",
            shlex.quote(pane.session),
            "';'",
            "set-option",
            "destroy-unattached",
            "on",
            "';'",
            "select-window",
            "-t",
            shlex.quote(pane.window),
        ]
    )
