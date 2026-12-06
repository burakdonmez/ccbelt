from __future__ import annotations

import asyncio
import os
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from ccbelt.app import _previous_address, _wait_for_eof
from ccbelt.macos import bridge
from ccbelt.macos.bridge import ITERM2, TERMINAL, App, MacTerminals
from ccbelt.model import TermSession
from ccbelt.service import OpenError
from ccbelt.userdata import UserData


@dataclass
class FakeOsascript:
    """Both terminals as their AppleScript dictionaries report them; records every call."""

    iterm: list[tuple[str, str]] = field(default_factory=list)  # (unique id, tty)
    terminal: list[str] = field(default_factory=list)  # ttys
    terminal_open: str = "tab"  # what Terminal's open script reports: tab, window or fresh
    fail: str = ""  # stderr of a failing call; empty = success
    timeout: bool = False
    calls: list[tuple[str, list[str]]] = field(default_factory=list)

    async def run(self, argv: list[str], timeout: float) -> tuple[int, bytes, bytes]:
        assert argv[:2] == [bridge.OSASCRIPT, "-e"]
        script, args = argv[2], argv[3:]
        name = next(n for n in dir(bridge) if n.startswith("_") and getattr(bridge, n) is script)
        self.calls.append((name, args))
        if self.timeout:
            raise TimeoutError
        if self.fail:
            return 1, b"", self.fail.encode()
        if name == "_ITERM_LIST":
            return 0, "".join(f"{u}\t{t}\n" for u, t in self.iterm).encode(), b""
        if name == "_TERMINAL_LIST":
            return 0, "".join(f"{t}\n" for t in self.terminal).encode(), b""
        if name == "_ITERM_FOCUS":
            return 0, b"ok\n" if any(u == args[0] for u, _ in self.iterm) else b"missing\n", b""
        if name == "_TERMINAL_FOCUS":
            return 0, b"ok\n" if args[0] in self.terminal else b"missing\n", b""
        if name == "_ITERM_OPEN":
            self.iterm.append((f"NEW-{len(self.iterm)}", f"/dev/ttys10{len(self.iterm)}"))
            return 0, "\t".join(self.iterm[-1]).encode() + b"\n", b""
        if name == "_TERMINAL_OPEN":
            self.terminal.append(f"/dev/ttys20{len(self.terminal)}")
            return 0, f"{self.terminal[-1]}\t{self.terminal_open}\n".encode(), b""
        raise AssertionError(name)


@pytest.fixture
def osa() -> FakeOsascript:
    return FakeOsascript()


def make(
    osa: FakeOsascript,
    tmp_path: Path,
    installed: tuple[str, ...] = (ITERM2, TERMINAL),
    running: tuple[str, ...] = (ITERM2, TERMINAL),
) -> MacTerminals:
    def is_installed(app: App) -> bool:
        return app.key in installed

    return MacTerminals(UserData(tmp_path / "u.sqlite3"), osa.run, is_installed, lambda: set(running))


class TestListing:
    async def test_tabs_of_both_terminals_are_listed_with_prefixed_ids(
        self, osa: FakeOsascript, tmp_path: Path
    ) -> None:
        osa.iterm = [("A1B2", "/dev/ttys001"), ("C3D4", "")]
        osa.terminal = ["/dev/ttys002"]
        sessions = await make(osa, tmp_path).sessions()
        assert sessions == [
            TermSession("iterm2:A1B2", "/dev/ttys001"),
            TermSession("iterm2:C3D4", None),
            TermSession("terminal:/dev/ttys002", "/dev/ttys002"),
        ]

    async def test_a_terminal_that_is_not_running_is_never_asked(self, osa: FakeOsascript, tmp_path: Path) -> None:
        # `tell application` would launch it.
        osa.terminal = ["/dev/ttys002"]
        sessions = await make(osa, tmp_path, running=(TERMINAL,)).sessions()
        assert [name for name, _ in osa.calls] == ["_TERMINAL_LIST"]
        assert sessions == [TermSession("terminal:/dev/ttys002", "/dev/ttys002")]

    async def test_a_terminal_that_is_not_installed_is_skipped(self, osa: FakeOsascript, tmp_path: Path) -> None:
        await make(osa, tmp_path, installed=(TERMINAL,)).sessions()
        assert [name for name, _ in osa.calls] == ["_TERMINAL_LIST"]

    async def test_a_failing_terminal_lists_nothing_instead_of_raising(
        self, osa: FakeOsascript, tmp_path: Path
    ) -> None:
        osa.fail = "execution error: Not authorized to send Apple events to iTerm2. (-1743)"
        assert await make(osa, tmp_path).sessions() == []
        osa.fail, osa.timeout = "", True
        assert await make(osa, tmp_path).sessions() == []


class TestFocus:
    async def test_focus_goes_to_the_terminal_named_in_the_id(self, osa: FakeOsascript, tmp_path: Path) -> None:
        osa.iterm = [("A1B2", "/dev/ttys001")]
        osa.terminal = ["/dev/ttys002"]
        terminals = make(osa, tmp_path)
        assert await terminals.focus("iterm2:A1B2")
        assert await terminals.focus("terminal:/dev/ttys002")
        assert osa.calls == [("_ITERM_FOCUS", ["A1B2"]), ("_TERMINAL_FOCUS", ["/dev/ttys002"])]

    async def test_unknown_or_closed_tabs_are_not_focused(self, osa: FakeOsascript, tmp_path: Path) -> None:
        terminals = make(osa, tmp_path)
        assert not await terminals.focus("iterm2:gone")
        assert not await terminals.focus("wezterm:1")
        assert not await terminals.focus("terminal:")
        osa.fail = "boom"
        osa.terminal = ["/dev/ttys002"]
        assert not await terminals.focus("terminal:/dev/ttys002")


class TestOpen:
    async def test_opens_in_iterm2_by_default_when_installed(self, osa: FakeOsascript, tmp_path: Path) -> None:
        opened = await make(osa, tmp_path).open_tab("cd /x && claude", "Fix bug")
        assert opened == TermSession("iterm2:NEW-0", "/dev/ttys100")
        assert osa.calls == [("_ITERM_OPEN", ["cd /x && claude", "Fix bug"])]

    async def test_opens_in_terminal_when_chosen(self, osa: FakeOsascript, tmp_path: Path) -> None:
        terminals = make(osa, tmp_path)
        terminals.choose(TERMINAL)
        opened = await terminals.open_tab("claude", "t")
        assert opened == TermSession("terminal:/dev/ttys200", "/dev/ttys200")
        assert osa.calls == [("_TERMINAL_OPEN", ["claude", "t"])]

    async def test_a_window_instead_of_a_tab_asks_for_accessibility(self, osa: FakeOsascript, tmp_path: Path) -> None:
        terminals = make(osa, tmp_path, installed=(TERMINAL,))
        osa.terminal_open = "window"
        await terminals.open_tab("claude", "t")
        assert terminals.settings()["needsAccessibility"]
        osa.terminal_open = "fresh"  # Terminal had no window: no tab was possible, nothing learned
        await terminals.open_tab("claude", "t")
        assert terminals.settings()["needsAccessibility"]
        osa.terminal_open = "tab"
        await terminals.open_tab("claude", "t")
        assert not terminals.settings()["needsAccessibility"]

    async def test_a_refused_permission_explains_where_to_allow_it(self, osa: FakeOsascript, tmp_path: Path) -> None:
        osa.fail = "execution error: Not authorized to send Apple events to Terminal. (-1743)"
        with pytest.raises(OpenError) as caught:
            await make(osa, tmp_path).open_tab("claude", "t")
        assert caught.value.code == "not_authorized"
        assert "Automation" in caught.value.message

    async def test_other_failures_and_timeouts_raise_open_errors(self, osa: FakeOsascript, tmp_path: Path) -> None:
        osa.fail = "syntax error"
        with pytest.raises(OpenError, match="refused"):
            await make(osa, tmp_path).open_tab("claude", "t")
        osa.fail, osa.timeout = "", True
        with pytest.raises(OpenError, match="in time"):
            await make(osa, tmp_path).open_tab("claude", "t")


class TestChoice:
    def test_nothing_chosen_yet_defaults_to_iterm2_and_asks(self, osa: FakeOsascript, tmp_path: Path) -> None:
        settings = make(osa, tmp_path).settings()
        assert settings == {
            "terminal": ITERM2,
            "chosen": False,
            "available": [{"key": ITERM2, "label": "iTerm2"}, {"key": TERMINAL, "label": "Terminal"}],
            "needsAccessibility": False,
        }

    def test_with_only_terminal_there_is_nothing_to_ask(self, osa: FakeOsascript, tmp_path: Path) -> None:
        settings = make(osa, tmp_path, installed=(TERMINAL,)).settings()
        assert settings["terminal"] == TERMINAL
        assert settings["chosen"]

    def test_the_choice_is_stored_and_survives_a_restart(self, osa: FakeOsascript, tmp_path: Path) -> None:
        assert make(osa, tmp_path).choose(TERMINAL)["terminal"] == TERMINAL
        settings = make(osa, tmp_path).settings()
        assert (settings["terminal"], settings["chosen"]) == (TERMINAL, True)

    def test_a_stored_choice_that_was_uninstalled_falls_back(self, osa: FakeOsascript, tmp_path: Path) -> None:
        make(osa, tmp_path).choose(ITERM2)
        assert make(osa, tmp_path, installed=(TERMINAL,)).current() == TERMINAL

    def test_only_installed_terminals_can_be_chosen(self, osa: FakeOsascript, tmp_path: Path) -> None:
        terminals = make(osa, tmp_path, installed=(TERMINAL,))
        for bad in (ITERM2, "wezterm", None, 3):
            with pytest.raises(OpenError):
                terminals.choose(bad)


class TestPreviousAddress:
    def test_reuses_the_last_port_and_token(self, tmp_path: Path) -> None:
        path = tmp_path / "panel.url"
        token = "x" * 43
        path.write_text(f"http://127.0.0.1:51234/?t={token}\n")
        assert _previous_address(path) == (51234, token)

    @pytest.mark.parametrize(
        "text",
        ["", "garbage", "http://evil.example:5000/?t=" + "x" * 43, "http://127.0.0.1:5000/?t=short"],
    )
    def test_anything_unexpected_starts_fresh(self, tmp_path: Path, text: str) -> None:
        path = tmp_path / "panel.url"
        path.write_text(text)
        assert _previous_address(path) == (0, None)

    def test_no_file_starts_fresh(self, tmp_path: Path) -> None:
        assert _previous_address(tmp_path / "missing") == (0, None)


SCRIPTS = ["_ITERM_LIST", "_ITERM_FOCUS", "_ITERM_OPEN", "_TERMINAL_LIST", "_TERMINAL_FOCUS", "_TERMINAL_OPEN"]


@pytest.mark.skipif(not Path("/usr/bin/osacompile").exists(), reason="macOS only")
@pytest.mark.parametrize("name", SCRIPTS)
def test_every_script_compiles(name: str, tmp_path: Path) -> None:
    """Compiling resolves each app's terminology, so the app must be installed (CI installs iTerm2)."""
    app = bridge.APPS[ITERM2 if name.startswith("_ITERM") else TERMINAL]
    if not bridge._bundle_exists(app):
        pytest.skip(f"{app.label} is not installed")
    result = subprocess.run(  # noqa: S603
        ["/usr/bin/osacompile", "-o", str(tmp_path / "s.scpt"), "-e", getattr(bridge, name)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


class TestStdinWatch:
    async def test_a_non_blocking_stdin_is_not_mistaken_for_end_of_file(self, monkeypatch: pytest.MonkeyPatch) -> None:
        read_end, write_end = os.pipe()
        os.set_blocking(read_end, False)
        monkeypatch.setattr("sys.stdin", os.fdopen(read_end, "r"))
        stop = asyncio.Event()
        watcher = threading.Thread(target=_wait_for_eof, args=(stop, asyncio.get_running_loop()), daemon=True)
        watcher.start()
        await asyncio.sleep(0.3)
        assert not stop.is_set()
        os.write(write_end, b"ignored\n")
        await asyncio.sleep(0.1)
        assert not stop.is_set()
        os.close(write_end)
        await asyncio.wait_for(stop.wait(), 2)
