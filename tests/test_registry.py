from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar

import psutil
import pytest
from conftest import FakeRoot

from ccbelt.live import registry
from ccbelt.live.registry import ClaudeRegistry

SID = "bbbbbbbb-0000-0000-0000-000000000001"
STARTED = 1_790_000_000.0


class FakeProcess:
    """What psutil would report for a pid: when it started and its terminal."""

    table: ClassVar[dict[int, tuple[float, str | None]]] = {}

    def __init__(self, pid: int) -> None:
        if pid not in self.table:
            raise psutil.NoSuchProcess(pid)
        self.created, self.tty = self.table[pid]

    @contextmanager
    def oneshot(self) -> Iterator[None]:
        yield

    def create_time(self) -> float:
        return self.created

    def terminal(self) -> str | None:
        return self.tty


@pytest.fixture(autouse=True)
def fake_psutil(monkeypatch: pytest.MonkeyPatch) -> dict[int, tuple[float, str | None]]:
    FakeProcess.table = {}
    monkeypatch.setattr(registry.psutil, "Process", FakeProcess)
    return FakeProcess.table


@pytest.fixture(autouse=True)
def no_real_proc(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Fake pids must never be looked up in the real /proc and /dev/pts."""
    monkeypatch.setattr(registry, "_PROC", tmp_path / "no-proc")
    monkeypatch.setattr(registry, "_DEV_PTS", tmp_path / "no-pts")


def proc_start(epoch: float, utc: bool = True) -> str:
    return time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(epoch) if utc else time.localtime(epoch))


class TestClaudeRegistry:
    def test_live_process_maps_to_its_tty(self, make_root: Callable[..., FakeRoot], fake_psutil: Any) -> None:
        root = make_root()
        root.live(4242, SID, status="busy", procStart=proc_start(STARTED))
        fake_psutil[4242] = (STARTED + 0.4, "/dev/ttys004")
        [proc] = ClaudeRegistry((root.path,)).processes()
        assert (proc.session_id, proc.tty, proc.status) == (SID, "/dev/ttys004", "busy")

    def test_headless_remote_control_children_are_marked(
        self, make_root: Callable[..., FakeRoot], fake_psutil: Any
    ) -> None:
        root = make_root()
        root.live(4242, SID, entrypoint="sdk-cli")
        fake_psutil[4242] = (STARTED, "/dev/pts/4")
        [proc] = ClaudeRegistry((root.path,)).processes()
        assert proc.headless

    def test_stopping_a_process_that_already_exited_succeeds(self) -> None:
        proc = registry.LiveProcess(4242, SID, Path("/x"), "interactive", "idle", None, "sdk-cli")
        assert ClaudeRegistry(()).stop([proc], timeout=0.1)

    def test_proc_start_in_local_time_is_also_accepted(
        self, make_root: Callable[..., FakeRoot], fake_psutil: Any
    ) -> None:
        root = make_root()
        root.live(4242, SID, procStart=proc_start(STARTED, utc=False))
        fake_psutil[4242] = (STARTED, "/dev/ttys004")
        assert len(ClaudeRegistry((root.path,)).processes()) == 1

    def test_dead_process_is_dropped(self, make_root: Callable[..., FakeRoot]) -> None:
        root = make_root()
        root.live(4242, SID)
        assert ClaudeRegistry((root.path,)).processes() == []

    def test_recycled_pid_is_dropped(self, make_root: Callable[..., FakeRoot], fake_psutil: Any) -> None:
        root = make_root()
        root.live(4242, SID, procStart=proc_start(STARTED))
        fake_psutil[4242] = (STARTED + 86400, "/dev/ttys004")
        assert ClaudeRegistry((root.path,)).processes() == []

    def test_record_without_proc_start_is_kept(self, make_root: Callable[..., FakeRoot], fake_psutil: Any) -> None:
        root = make_root()
        root.live(4242, SID)
        fake_psutil[4242] = (STARTED, None)
        [proc] = ClaudeRegistry((root.path,)).processes()
        assert proc.tty is None

    def test_malformed_records_are_skipped(self, make_root: Callable[..., FakeRoot], fake_psutil: Any) -> None:
        root = make_root()
        (root.path / "sessions").mkdir()
        (root.path / "sessions" / "1.json").write_text("{not json")
        (root.path / "sessions" / "2.json").write_text('{"pid": "x", "sessionId": "nope"}')
        root.live(4242, "not-a-uuid")
        fake_psutil[4242] = (STARTED, "/dev/ttys004")
        assert ClaudeRegistry((root.path,)).processes() == []

    def test_availability_follows_the_sessions_dir(self, make_root: Callable[..., FakeRoot]) -> None:
        root = make_root()
        assert not ClaudeRegistry((root.path,)).available()
        (root.path / "sessions").mkdir()
        assert ClaudeRegistry((root.path,)).available()


class TestLinuxProcStart:
    """On Linux Claude writes procStart as the clock-tick start time from /proc/<pid>/stat."""

    @staticmethod
    def write_stat(proc: Path, pid: int, start_ticks: int, comm: str = "claude") -> None:
        fields = ["S", "1", "1", "1", "34816", *["0"] * 14, str(start_ticks), "0"]
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "stat").write_text(f"{pid} ({comm}) {' '.join(fields)}\n")

    def test_matching_ticks_are_the_same_process(self, tmp_path: Path) -> None:
        self.write_stat(tmp_path, 77, 297633, comm="weird ) name")
        assert registry._same_start("297633", 0.0, 77, tmp_path)

    def test_different_ticks_mean_a_reused_pid(self, tmp_path: Path) -> None:
        self.write_stat(tmp_path, 77, 500000)
        assert not registry._same_start("297633", 0.0, 77, tmp_path)

    def test_unreadable_stat_keeps_the_record(self, tmp_path: Path) -> None:
        assert registry._same_start("297633", 0.0, 77, tmp_path)


class TestLinuxTty:
    """The controlling pty comes from /proc/<pid>/stat on every call, not psutil's memoized /dev map."""

    @staticmethod
    def setup(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, pid: int, tty_nr: int) -> Path:
        proc, pts = tmp_path / "proc", tmp_path / "pts"
        fields = ["S", "1", "1", "1", str(tty_nr), *["0"] * 14, "297633", "0"]
        (proc / str(pid)).mkdir(parents=True)
        (proc / str(pid) / "stat").write_text(f"{pid} (claude) {' '.join(fields)}\n")
        pts.mkdir()
        monkeypatch.setattr(registry, "_PROC", proc)
        monkeypatch.setattr(registry, "_DEV_PTS", pts)
        return pts

    def test_pty_opened_after_the_first_lookup_is_found(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        pts = self.setup(monkeypatch, tmp_path, 77, (136 << 8) | 3)
        assert registry._pts_tty(77) is None
        (pts / "3").touch()
        assert registry._pts_tty(77) == str(pts / "3")

    def test_high_pty_numbers_decode(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        pts = self.setup(monkeypatch, tmp_path, 77, (136 << 8) | (300 & 0xFF) | ((300 & ~0xFF) << 12))
        (pts / "300").touch()
        assert registry._pts_tty(77) == str(pts / "300")

    def test_no_terminal_or_not_a_pty(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.setup(monkeypatch, tmp_path, 77, 0)
        assert registry._pts_tty(77) is None
        assert registry._pts_tty(78) is None

    def test_registry_prefers_the_fresh_pty(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_root: Callable[..., FakeRoot], fake_psutil: Any
    ) -> None:
        pts = self.setup(monkeypatch, tmp_path, 4242, (136 << 8) | 5)
        (pts / "5").touch()
        root = make_root()
        root.live(4242, SID)
        fake_psutil[4242] = (STARTED, None)
        [proc] = ClaudeRegistry((root.path,)).processes()
        assert proc.tty == str(pts / "5")
