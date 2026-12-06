"""The only module that talks to Terminal.app and iTerm2, through AppleScript (`osascript`).

Tabs of every running terminal are listed, so a session is focused wherever it runs; new tabs
open in the terminal the user chose. Ids carry the terminal: `iterm2:<unique id>`, `terminal:<tty>`
(Terminal.app tabs have no id of their own, and a tab keeps its tty for life).

Values reach the scripts as `on run argv` arguments, never pasted into the script text.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from ccbelt.model import TermSession
from ccbelt.service import OpenError
from ccbelt.userdata import UserData

logger = logging.getLogger(__name__)

ITERM2 = "iterm2"
TERMINAL = "terminal"
SETTING_KEY = "terminal"
OSASCRIPT = "/usr/bin/osascript"
LIST_TIMEOUT_SECONDS = 5.0
# Opening may wait for a terminal to launch and for the user to answer a permission prompt.
OPEN_TIMEOUT_SECONDS = 60.0

# AppleScript errors: the user said no to "ccbelt wants to control …", or hasn't answered yet.
_NOT_AUTHORIZED = ("-1743", "-1744")

# (argv, timeout) -> (exit code, stdout, stderr)
Runner = Callable[[list[str], float], Awaitable[tuple[int, bytes, bytes]]]


@dataclass(frozen=True, slots=True)
class App:
    key: str
    label: str
    bundle_id: str
    bundles: tuple[str, ...]
    process_names: tuple[str, ...]


APPS: dict[str, App] = {
    ITERM2: App(
        ITERM2,
        "iTerm2",
        "com.googlecode.iterm2",
        ("/Applications/iTerm.app", "~/Applications/iTerm.app"),
        ("iTerm2", "iTerm"),
    ),
    TERMINAL: App(
        TERMINAL,
        "Terminal",
        "com.apple.Terminal",
        ("/System/Applications/Utilities/Terminal.app", "/Applications/Utilities/Terminal.app"),
        ("Terminal",),
    ),
}

_SEP = "set sep to character id 9\n"

_ITERM_LIST = (
    _SEP
    + """set out to ""
if application id "com.googlecode.iterm2" is not running then return out
tell application id "com.googlecode.iterm2"
    repeat with w in windows
        repeat with t in tabs of w
            repeat with s in sessions of t
                set out to out & (unique id of s) & sep & (tty of s) & linefeed
            end repeat
        end repeat
    end repeat
end tell
return out"""
)

_ITERM_FOCUS = """on run argv
    set target to item 1 of argv
    if application id "com.googlecode.iterm2" is not running then return "missing"
    tell application id "com.googlecode.iterm2"
        repeat with w in windows
            repeat with t in tabs of w
                repeat with s in sessions of t
                    if (unique id of s) is target then
                        select t
                        select s
                        select w
                        activate
                        return "ok"
                    end if
                end repeat
            end repeat
        end repeat
    end tell
    return "missing"
end run"""

_ITERM_OPEN = (
    """on run argv
    set cmd to item 1 of argv
    set ttl to item 2 of argv
"""
    + _SEP
    + """    set wasRunning to application id "com.googlecode.iterm2" is running
    tell application id "com.googlecode.iterm2"
        activate
        if not wasRunning then
            -- A freshly launched iTerm2 opens its own first window a moment later: use that one.
            repeat 60 times
                if (count of windows) > 0 then exit repeat
                delay 0.05
            end repeat
        end if
        set w to current window
        if w is missing value then
            set w to (create window with default profile)
            set t to current tab of w
        else if wasRunning then
            tell w to set t to (create tab with default profile)
        else
            set t to current tab of w
        end if
        set s to current session of t
        tell s
            set name to ttl
            write text cmd
        end tell
        return (unique id of s) & sep & (tty of s)
    end tell
end run"""
)

_TERMINAL_LIST = (
    _SEP
    + """set out to ""
if application id "com.apple.Terminal" is not running then return out
tell application id "com.apple.Terminal"
    repeat with w in windows
        try
            repeat with t in tabs of w
                set out to out & (tty of t) & linefeed
            end repeat
        end try
    end repeat
end tell
return out"""
)

_TERMINAL_FOCUS = """on run argv
    set target to item 1 of argv
    if application id "com.apple.Terminal" is not running then return "missing"
    tell application id "com.apple.Terminal"
        repeat with w in windows
            try
                repeat with t in tabs of w
                    if (tty of t) is target then
                        set selected tab of w to t
                        if miniaturized of w then set miniaturized of w to false
                        set index of w to 1
                        activate
                        return "ok"
                    end if
                end repeat
            end try
        end repeat
    end tell
    return "missing"
end run"""

# A new tab needs Cmd-T through System Events (Terminal has no "new tab" command), which needs the
# Accessibility permission and control of System Events. Without them, or when Terminal has no
# window, the command gets a window of its own.
_TERMINAL_OPEN = (
    """on run argv
    set cmd to item 1 of argv
    set ttl to item 2 of argv
"""
    + _SEP
    + """    set how to "tab"
    set t to missing value
    set wasRunning to application id "com.apple.Terminal" is running
    tell application id "com.apple.Terminal"
        activate
        if not wasRunning then
            repeat 60 times
                if (count of windows) > 0 then exit repeat
                delay 0.05
            end repeat
            if (count of windows) > 0 then set t to selected tab of front window
            set how to "fresh"
        end if
    end tell
    if t is missing value then
        tell application id "com.apple.Terminal" to set hasWindow to (count of windows) > 0
        if hasWindow then
            try
                tell application id "com.apple.Terminal" to set tabsBefore to count of tabs of front window
                tell application "System Events"
                    repeat 40 times
                        if frontmost of (first process whose bundle identifier is "com.apple.Terminal") then exit repeat
                        delay 0.05
                    end repeat
                    keystroke "t" using command down
                end tell
                tell application id "com.apple.Terminal"
                    repeat 40 times
                        if (count of tabs of front window) > tabsBefore then exit repeat
                        delay 0.05
                    end repeat
                    if (count of tabs of front window) > tabsBefore then set t to selected tab of front window
                end tell
            on error
                set how to "window"
            end try
        else
            set how to "fresh"
        end if
    end if
    tell application id "com.apple.Terminal"
        if t is missing value then
            set t to do script cmd
            if how is "tab" then set how to "window"
        else
            do script cmd in t
        end if
        set custom title of t to ttl
        return (tty of t) & sep & how
    end tell
end run"""
)


class MacTerminals:
    """iTerm2 and Terminal.app behind one `Terminal`, plus the user's choice of which one opens tabs."""

    def __init__(
        self,
        userdata: UserData,
        runner: Runner | None = None,
        installed: Callable[[App], bool] | None = None,
        running: Callable[[], set[str]] | None = None,
    ) -> None:
        self._userdata = userdata
        self._run = runner or _run
        self._installed = installed or _bundle_exists
        self._running = running or _running_apps
        # Set when a Terminal.app tab had to become a window for lack of the Accessibility permission.
        self._needs_accessibility = False

    # Terminal protocol

    async def sessions(self) -> list[TermSession]:
        found: list[TermSession] = []
        running = self._running()
        for app in self.available():
            if app.key not in running:
                continue
            script = _ITERM_LIST if app.key == ITERM2 else _TERMINAL_LIST
            try:
                out = await self._osascript(script, [], LIST_TIMEOUT_SECONDS)
            except OpenError as exc:
                # Sessions in this terminal then read as "running elsewhere", which is never resumed.
                logger.warning("listing %s tabs failed: %s", app.label, exc.message)
                continue
            found.extend(_parse_list(app.key, out))
        return found

    async def open_tab(self, command: str, title: str) -> TermSession:
        app = APPS[self.current()]
        if app.key == ITERM2:
            out = await self._osascript(_ITERM_OPEN, [command, title], OPEN_TIMEOUT_SECONDS)
            unique_id, _, tty = out.strip().partition("\t")
            if not unique_id:
                raise OpenError("terminal_failed", "iTerm2 did not report the new tab.")
            return TermSession(f"{ITERM2}:{unique_id}", tty or None)
        out = await self._osascript(_TERMINAL_OPEN, [command, title], OPEN_TIMEOUT_SECONDS)
        tty, _, how = out.strip().partition("\t")
        if not tty:
            raise OpenError("terminal_failed", "Terminal did not report the new tab.")
        if how == "window":
            self._needs_accessibility = True
        elif how == "tab":
            self._needs_accessibility = False
        return TermSession(f"{TERMINAL}:{tty}", tty)

    async def focus(self, session_id: str) -> bool:
        key, _, ident = session_id.partition(":")
        if key not in APPS or not ident:
            return False
        script = _ITERM_FOCUS if key == ITERM2 else _TERMINAL_FOCUS
        try:
            out = await self._osascript(script, [ident], LIST_TIMEOUT_SECONDS)
        except OpenError:
            logger.warning("focusing %s failed", session_id, exc_info=True)
            return False
        return out.strip() == "ok"

    async def window_hint(self, session_id: str, *, opened: bool = False) -> dict[str, Any] | None:
        return None  # macOS lets the terminal raise its own window.

    # The terminal choice

    def available(self) -> list[App]:
        return [app for app in APPS.values() if self._installed(app)]

    def current(self) -> str:
        """The terminal new tabs open in: the user's choice, else iTerm2 if installed, else Terminal."""
        keys = [app.key for app in self.available()]
        stored = self._userdata.setting(SETTING_KEY)
        if stored in keys:
            return stored
        return ITERM2 if ITERM2 in keys else TERMINAL

    def settings(self) -> dict[str, Any]:
        available = self.available()
        stored = self._userdata.setting(SETTING_KEY)
        return {
            "terminal": self.current(),
            # Nothing to ask when Terminal is the only choice.
            "chosen": stored in {a.key for a in available} or len(available) < 2,
            "available": [{"key": a.key, "label": a.label} for a in available],
            "needsAccessibility": self._needs_accessibility and self.current() == TERMINAL,
        }

    def choose(self, terminal: object) -> dict[str, Any]:
        if not isinstance(terminal, str) or terminal not in {a.key for a in self.available()}:
            raise OpenError("bad_terminal", "That terminal isn't installed.")
        self._userdata.set_setting(SETTING_KEY, terminal)
        return self.settings()

    # Internals

    async def _osascript(self, script: str, args: list[str], timeout: float) -> str:
        try:
            code, out, err = await self._run([OSASCRIPT, "-e", script, *args], timeout)
        except TimeoutError:
            raise OpenError("terminal_timeout", "The terminal didn't answer in time.") from None
        except OSError as exc:
            raise OpenError("terminal_failed", f"Could not run osascript: {exc}") from exc
        if code != 0:
            message = err.decode(errors="replace").strip()
            if any(f"({n})" in message for n in _NOT_AUTHORIZED):
                raise OpenError(
                    "not_authorized",
                    "ccbelt isn't allowed to control the terminal. Allow it in System Settings > "
                    "Privacy & Security > Automation, then try again.",
                )
            logger.warning("osascript failed: %s", message)
            raise OpenError("terminal_failed", "The terminal refused the request; see the log.")
        return out.decode(errors="replace")


def _parse_list(key: str, out: str) -> Iterable[TermSession]:
    for line in out.splitlines():
        if key == ITERM2:
            unique_id, _, tty = line.partition("\t")
            if unique_id:
                yield TermSession(f"{ITERM2}:{unique_id}", tty or None)
        elif tty := line.strip():
            yield TermSession(f"{TERMINAL}:{tty}", tty)


def _bundle_exists(app: App) -> bool:
    return any(Path(bundle).expanduser().is_dir() for bundle in app.bundles)


def _running_apps() -> set[str]:
    names = {name for app in APPS.values() for name in app.process_names}
    seen: set[str] = set()
    for proc in psutil.process_iter(["name"]):
        name = proc.info.get("name")
        if isinstance(name, str) and name in names:
            seen.add(name)
    return {app.key for app in APPS.values() if seen & set(app.process_names)}


async def _run(argv: list[str], timeout: float) -> tuple[int, bytes, bytes]:
    proc = await asyncio.create_subprocess_exec(
        *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out, err
