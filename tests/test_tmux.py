from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable
from typing import Any, ClassVar

import psutil
import pytest
from conftest import FakeRoot

from ccbelt.live import registry, tmux
from ccbelt.live.registry import ClaudeRegistry
from ccbelt.model import TmuxPane

SID = "cccccccc-0000-0000-0000-000000000001"
PANE = TmuxPane("/tmp/tmux-1000/claude-rc", "claude-rc", "@3", "%3")


class EnvProcess:
    envs: ClassVar[dict[int, dict[str, str]]] = {}

    def __init__(self, pid: int) -> None:
        if pid not in self.envs:
            raise psutil.NoSuchProcess(pid)
        self.pid = pid

    def environ(self) -> dict[str, str]:
        return self.envs[self.pid]


class TestLocate:
    @pytest.fixture(autouse=True)
    def fake_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        EnvProcess.envs = {
            1: {"TMUX": "/tmp/tmux-1000/claude-rc,156015,0"},
            2: {},
        }
        monkeypatch.setattr(tmux.psutil, "Process", EnvProcess)

    def test_socket_from_the_environment_and_ids_from_the_registry(self) -> None:
        assert tmux.locate(1, "claude-rc:@3.%3") == PANE

    def test_session_names_with_colons_keep_the_last_window(self) -> None:
        pane = tmux.locate(1, "work:main:@12.%40")
        assert pane is not None and (pane.session, pane.window, pane.pane) == ("work:main", "@12", "%40")

    @pytest.mark.parametrize(("pid", "location"), [(1, "garbage"), (1, None), (2, "s:@1.%1"), (99, "s:@1.%1")])
    def test_unknown_or_unreadable_is_none(self, pid: int, location: object) -> None:
        assert tmux.locate(pid, location) is None


class TestViewers:
    def test_clients_grouped_by_window(self, monkeypatch: pytest.MonkeyPatch) -> None:
        seen: list[list[str]] = []

        def run(argv: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
            seen.append(argv)
            return subprocess.CompletedProcess(argv, 0, "@3 /dev/pts/5\n@0 /dev/pts/6\n@3 /dev/pts/7\n", "")

        monkeypatch.setattr(tmux.shutil, "which", lambda _: "/usr/bin/tmux")
        monkeypatch.setattr(tmux.subprocess, "run", run)
        assert tmux.viewers(PANE.socket) == {"@3": ["/dev/pts/5", "/dev/pts/7"], "@0": ["/dev/pts/6"]}
        assert seen[0][:3] == ["/usr/bin/tmux", "-S", PANE.socket]

    def test_no_tmux_or_a_dead_server_means_no_viewers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(tmux.shutil, "which", lambda _: None)
        assert tmux.viewers(PANE.socket) == {}

        def fail(*_: Any, **__: Any) -> None:
            raise subprocess.TimeoutExpired("tmux", 2)

        monkeypatch.setattr(tmux.shutil, "which", lambda _: "/usr/bin/tmux")
        monkeypatch.setattr(tmux.subprocess, "run", fail)
        assert tmux.viewers(PANE.socket) == {}


class TestAttachCommand:
    def test_opens_a_grouped_session_on_the_window(self) -> None:
        argv = shlex.split(tmux.attach_command(PANE))
        assert argv == [
            "tmux",
            "-S",
            PANE.socket,
            "new-session",
            "-t",
            "claude-rc",
            ";",
            "set-option",
            "destroy-unattached",
            "on",
            ";",
            "select-window",
            "-t",
            "@3",
        ]

    def test_values_are_quoted(self) -> None:
        pane = TmuxPane("/tmp/my sock;rm -rf ~", "a b", "@1", "%1")
        argv = shlex.split(tmux.attach_command(pane))
        assert argv[2] == "/tmp/my sock;rm -rf ~" and argv[5] == "a b"


class TestRegistryIntegration:
    @pytest.fixture(autouse=True)
    def fakes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        class Proc:
            def __init__(self, pid: int) -> None:
                self.pid = pid

            def oneshot(self) -> Any:
                import contextlib

                return contextlib.nullcontext()

            def create_time(self) -> float:
                return 0.0

            def terminal(self) -> str:
                return f"/dev/pts/{self.pid}"

        monkeypatch.setattr(registry.psutil, "Process", Proc)
        monkeypatch.setattr(registry, "_pts_tty", lambda _: None)
        monkeypatch.setattr(tmux, "locate", lambda pid, loc: PANE if loc == "claude-rc:@3.%3" else None)
        monkeypatch.setattr(tmux, "viewers", lambda socket: {"@3": ["/dev/pts/5"]})

    def test_a_tmux_hosted_process_carries_its_pane_and_viewers(self, make_root: Callable[..., FakeRoot]) -> None:
        root = make_root()
        root.live(3, SID, entrypoint="cli", tmux="claude-rc:@3.%3")
        [proc] = ClaudeRegistry((root.path,)).processes()
        assert proc.tmux == PANE and proc.viewer_ttys == ("/dev/pts/5",)

    def test_headless_copies_ignore_the_launchers_tmux(self, make_root: Callable[..., FakeRoot]) -> None:
        root = make_root()
        root.live(4, SID, entrypoint="sdk-cli", tmux="claude-rc:@3.%3")
        [proc] = ClaudeRegistry((root.path,)).processes()
        assert proc.tmux is None and proc.viewer_ttys == ()
