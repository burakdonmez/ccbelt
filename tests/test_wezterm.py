from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from ccbelt.wezterm.bridge import WezTermBridge, find_gui_socket, find_wezterm


@dataclass
class FakeWezTerm:
    """A WezTerm GUI as `wezterm cli` reports it; records every call."""

    running: bool = True
    panes: list[dict[str, Any]] = field(default_factory=list)
    focused_pane: int | None = None
    gui_pid: int = 4242
    calls: list[list[str]] = field(default_factory=list)
    launched: list[list[str]] = field(default_factory=list)
    fail: set[str] = field(default_factory=set)

    def add_pane(self, window: int, title: str = "zsh") -> int:
        pane_id = len(self.panes)
        self.panes.append(
            {
                "window_id": window,
                "tab_id": pane_id,
                "pane_id": pane_id,
                "tty_name": f"/dev/pts/{10 + pane_id}",
                "title": title,
                "window_title": f"{title} (window {window})",
                "tab_title": "",
            }
        )
        return pane_id

    async def run(self, argv: list[str], env: dict[str, str]) -> tuple[int, bytes, bytes]:
        assert argv[1:3] == ["cli", "--no-auto-start"]
        assert env == {"WEZTERM_UNIX_SOCKET": f"/run/wezterm/gui-sock-{self.gui_pid}"}
        args = argv[3:]
        self.calls.append(args)
        command = args[0]
        if not self.running:
            return 1, b"", b"failed to connect to gui"
        if command in self.fail:
            return 1, b"", f"{command} failed".encode()
        if command == "list":
            return 0, json.dumps(self.panes).encode(), b""
        if command == "list-clients":
            client = {"pid": self.gui_pid, "focused_pane_id": self.focused_pane, "idle_time": {"secs": 1, "nanos": 0}}
            return 0, json.dumps([client]).encode(), b""
        if command == "spawn":
            window = int(args[args.index("--window-id") + 1])
            return 0, f"{self.add_pane(window)}\n".encode(), b""
        if command == "activate-pane":
            pane = int(args[args.index("--pane-id") + 1])
            if not any(p["pane_id"] == pane for p in self.panes):
                return 1, b"", b"pane not found"
            self.focused_pane = pane
            return 0, b"", b""
        if command in ("send-text", "set-tab-title"):
            return 0, b"", b""
        raise AssertionError(f"unexpected command {args}")

    def launch(self, argv: list[str]) -> None:
        self.launched.append(argv)
        self.running = True
        self.add_pane(window=0)


def bridge_for(fake: FakeWezTerm) -> WezTermBridge:
    def socket() -> Path | None:
        return Path(f"/run/wezterm/gui-sock-{fake.gui_pid}") if fake.running else None

    return WezTermBridge(
        "/opt/wezterm", runner=fake.run, launcher=fake.launch, start_timeout=1, poll_interval=0, socket_finder=socket
    )


class TestSessions:
    async def test_panes_become_sessions_with_their_tty(self) -> None:
        fake = FakeWezTerm()
        fake.add_pane(window=0)
        fake.add_pane(window=1)
        sessions = await bridge_for(fake).sessions()
        assert [(s.session_id, s.tty) for s in sessions] == [("0", "/dev/pts/10"), ("1", "/dev/pts/11")]

    async def test_no_gui_means_no_sessions_and_no_cli_call(self) -> None:
        fake = FakeWezTerm(running=False)
        assert await bridge_for(fake).sessions() == []
        assert fake.calls == []


class TestOpenTab:
    async def test_opens_in_the_window_the_user_focused_and_types_the_command(self) -> None:
        fake = FakeWezTerm()
        fake.add_pane(window=0)
        fake.focused_pane = fake.add_pane(window=3)
        opened = await bridge_for(fake).open_tab("cd /p && claude --resume x", "My session")

        assert opened.session_id == "2"
        assert opened.tty == "/dev/pts/12"
        spawn = next(c for c in fake.calls if c[0] == "spawn")
        assert spawn[spawn.index("--window-id") + 1] == "3"
        assert ["send-text", "--no-paste", "--pane-id", "2", "cd /p && claude --resume x\n"] in fake.calls
        assert ["set-tab-title", "--pane-id", "2", "My session"] in fake.calls

    async def test_starts_wezterm_when_it_is_not_running(self) -> None:
        fake = FakeWezTerm(running=False)
        opened = await bridge_for(fake).open_tab("claude", "New")
        assert fake.launched and fake.launched[0][:2] == ["/opt/wezterm", "start"]
        assert opened.session_id == "0"
        assert not any(c[0] == "spawn" for c in fake.calls)
        assert ["send-text", "--no-paste", "--pane-id", "0", "claude\n"] in fake.calls

    async def test_a_failed_title_does_not_fail_the_open(self) -> None:
        fake = FakeWezTerm(fail={"set-tab-title"})
        fake.add_pane(window=0)
        opened = await bridge_for(fake).open_tab("claude", "x")
        assert opened.session_id == "1"

    async def test_a_failed_spawn_raises(self) -> None:
        fake = FakeWezTerm(fail={"spawn"})
        fake.add_pane(window=0)
        with pytest.raises(RuntimeError, match="spawn failed"):
            await bridge_for(fake).open_tab("claude", "x")


class TestFocus:
    async def test_focus_activates_the_pane(self) -> None:
        fake = FakeWezTerm()
        fake.add_pane(window=0)
        pane = fake.add_pane(window=0)
        assert await bridge_for(fake).focus(str(pane))
        assert fake.focused_pane == pane

    async def test_focus_on_a_closed_pane_or_bad_id_is_false(self) -> None:
        fake = FakeWezTerm()
        fake.add_pane(window=0)
        assert not await bridge_for(fake).focus("7")
        assert not await bridge_for(fake).focus("--help")

    async def test_window_hint_names_the_gui_and_window_title(self) -> None:
        fake = FakeWezTerm()
        pane = fake.add_pane(window=2, title="claude")
        hint = await bridge_for(fake).window_hint(str(pane))
        assert hint == {"wmClass": "org.wezfurlong.wezterm", "pids": [4242], "title": "claude (window 2)"}

    async def test_a_just_opened_tab_gets_no_title(self) -> None:
        fake = FakeWezTerm()
        pane = fake.add_pane(window=2)
        hint = await bridge_for(fake).window_hint(str(pane), opened=True)
        assert hint is not None and hint["title"] is None

    async def test_window_hint_without_wezterm_is_none(self) -> None:
        assert await bridge_for(FakeWezTerm(running=False)).window_hint("0") is None


class TestFindWezterm:
    def test_configured_path_wins(self, tmp_path: Path) -> None:
        assert find_wezterm("/custom/wezterm", home=tmp_path) == "/custom/wezterm"

    def test_falls_back_to_local_bin(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PATH", "")
        local = tmp_path / ".local" / "bin"
        local.mkdir(parents=True)
        (local / "wezterm").write_text("")
        assert find_wezterm(None, home=tmp_path) == str(local / "wezterm")


class TestFindGuiSocket:
    def _gui(self, tmp_path: Path, pid: int, comm: str | None, mtime: float) -> Path:
        sock = tmp_path / "run" / "wezterm" / f"gui-sock-{pid}"
        sock.parent.mkdir(parents=True, exist_ok=True)
        sock.touch()
        os.utime(sock, (mtime, mtime))
        if comm is not None:
            (tmp_path / "proc" / str(pid)).mkdir(parents=True)
            (tmp_path / "proc" / str(pid) / "comm").write_text(comm + "\n")
        return sock

    def test_newest_live_gui_wins_over_stale_sockets(self, tmp_path: Path) -> None:
        self._gui(tmp_path, 100, None, 300)  # quit; its socket file stays behind
        self._gui(tmp_path, 200, "bash", 400)  # pid reused by something else
        live = self._gui(tmp_path, 300, "wezterm-gui", 200)
        assert find_gui_socket(tmp_path / "run", tmp_path / "proc") == live

    def test_none_when_no_gui_runs(self, tmp_path: Path) -> None:
        self._gui(tmp_path, 100, None, 300)
        assert find_gui_socket(tmp_path / "run", tmp_path / "proc") is None
        assert find_gui_socket(tmp_path / "missing", tmp_path / "proc") is None
