from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import FakeLive, FakeRoot, FakeTerminal, assistant, usage, user

from ccbelt.indexer.scanner import Scanner
from ccbelt.indexer.store import Store
from ccbelt.model import LiveProcess, TermSession, TmuxPane
from ccbelt.service import OpenError, SessionService, build_new_command, build_resume_command
from ccbelt.userdata import UserData

SID = "aaaaaaaa-0000-0000-0000-000000000001"
OTHER = "aaaaaaaa-0000-0000-0000-000000000002"
PANE = TmuxPane("/tmp/tmux-1000/claude-rc", "claude-rc", "@3", "%3")


class Harness:
    def __init__(self, tmp_path: Path, roots: list[FakeRoot]) -> None:
        self.roots = roots
        self.terminal = FakeTerminal()
        self.live = FakeLive()
        self.userdata = UserData(tmp_path / "userdata.sqlite3")
        scanner = Scanner(Store(tmp_path / "index.sqlite3"), tuple(r.path for r in roots))
        profiles = {roots[0].path: "Work", **{r.path: "Personal" for r in roots[1:]}}
        self.service = SessionService(scanner, self.live, self.terminal, self.userdata, roots[0].path, profiles)

    def running(
        self,
        session_id: str,
        tty: str | None,
        root: FakeRoot | None = None,
        status: str = "idle",
        entrypoint: str = "cli",
    ) -> None:
        root = root or self.roots[0]
        self.live.procs.append(
            LiveProcess(1000 + len(self.live.procs), session_id, root.path, "interactive", status, tty, entrypoint)
        )

    def row(self, session_id: str) -> dict[str, object]:
        return next(r for r in self.service.snapshot["sessions"] if r["id"] == session_id)


@pytest.fixture
def harness(make_root: Callable[..., FakeRoot], tmp_path: Path) -> Harness:
    work = make_root(".claude")
    personal = make_root(".claude-personal")
    folder = tmp_path / "proj"
    folder.mkdir()
    work.session([user("work task", cwd=str(folder)), assistant("m1", usage=usage(fresh=1_000_000))], SID)
    personal.session([user("side project", cwd=str(folder))], OTHER)
    return Harness(tmp_path, [work, personal])


class TestOpenOrFocus:
    async def test_a_closed_session_opens_in_a_new_tab_under_its_profile(self, harness: Harness) -> None:
        await harness.service.refresh()
        assert (await harness.service.open_or_focus(OTHER)).action == "opened"
        command, title = harness.terminal.opened[0]
        assert "CLAUDE_CONFIG_DIR=" in command and ".claude-personal" in command
        assert command.endswith(f"claude --resume {OTHER}")
        assert title == "side project"

    async def test_default_profile_resumes_without_config_dir(self, harness: Harness) -> None:
        await harness.service.refresh()
        await harness.service.open_or_focus(SID)
        assert "CLAUDE_CONFIG_DIR" not in harness.terminal.opened[0][0]

    async def test_a_session_open_in_iterm_is_focused_not_reopened(self, harness: Harness) -> None:
        harness.terminal.tabs.append(TermSession("tab-1", "/dev/ttys005"))
        harness.running(SID, "/dev/ttys005")
        await harness.service.refresh()
        assert harness.row(SID)["state"] == "open"
        assert (await harness.service.open_or_focus(SID)).action == "focused"
        assert harness.terminal.focused == ["tab-1"]
        assert harness.terminal.opened == []

    async def test_a_second_click_before_claude_registers_focuses_the_new_tab(self, harness: Harness) -> None:
        await harness.service.refresh()
        assert (await harness.service.open_or_focus(SID)).action == "opened"
        assert (await harness.service.open_or_focus(SID)).action == "focused"
        assert len(harness.terminal.opened) == 1

    async def test_a_session_running_outside_iterm_is_refused(self, harness: Harness) -> None:
        harness.running(SID, "/dev/ttys999")
        await harness.service.refresh()
        assert harness.row(SID)["state"] == "elsewhere"
        with pytest.raises(OpenError) as err:
            await harness.service.open_or_focus(SID)
        assert err.value.code == "running_elsewhere"
        assert harness.terminal.opened == []
        assert harness.live.stopped == []

    async def test_an_idle_session_from_the_claude_app_is_taken_over(self, harness: Harness) -> None:
        harness.running(SID, "/dev/pts/9", entrypoint="sdk-cli")
        await harness.service.refresh()
        assert harness.row(SID)["state"] == "elsewhere"
        assert (await harness.service.open_or_focus(SID)).action == "opened"
        assert harness.live.stopped == [1000]
        assert harness.terminal.opened[0][0].endswith(f"claude --resume {SID}")

    async def test_a_busy_session_from_the_claude_app_is_left_alone(self, harness: Harness) -> None:
        harness.running(SID, "/dev/pts/9", status="busy", entrypoint="sdk-cli")
        await harness.service.refresh()
        with pytest.raises(OpenError) as err:
            await harness.service.open_or_focus(SID)
        assert err.value.code == "busy_elsewhere"
        assert (harness.live.stopped, harness.terminal.opened) == ([], [])

    async def test_no_tab_opens_when_the_app_copy_will_not_stop(self, harness: Harness) -> None:
        harness.running(SID, "/dev/pts/9", entrypoint="sdk-cli")
        harness.live.stop_fails = True
        await harness.service.refresh()
        with pytest.raises(OpenError) as err:
            await harness.service.open_or_focus(SID)
        assert err.value.code == "take_over_failed"
        assert harness.terminal.opened == []

    async def test_an_idle_app_copy_of_a_session_open_here_is_stopped_with_a_notice(self, harness: Harness) -> None:
        notices: list[tuple[str, str]] = []

        async def notify(title: str, body: str) -> None:
            notices.append((title, body))

        harness.service._notify = notify
        harness.terminal.tabs.append(TermSession("tab-1", "/dev/pts/3"))
        harness.running(SID, "/dev/pts/3")
        harness.running(SID, "/dev/pts/9", entrypoint="sdk-cli")
        harness.running(OTHER, "/dev/pts/9", entrypoint="sdk-cli")
        await harness.service.refresh()
        assert harness.live.stopped == [1001]
        assert [p.pid for p in harness.live.procs] == [1000, 1002]
        assert harness.row(SID)["state"] == "open"
        assert len(notices) == 1 and "work task" in notices[0][0]

    async def test_a_busy_app_copy_is_stopped_only_once_it_is_idle(self, harness: Harness) -> None:
        harness.running(SID, "/dev/pts/3")
        harness.running(SID, "/dev/pts/9", status="busy", entrypoint="sdk-cli")
        await harness.service.refresh()
        assert harness.live.stopped == []
        harness.live.procs[1] = LiveProcess(
            1001, SID, harness.roots[0].path, "interactive", "idle", "/dev/pts/9", "sdk-cli"
        )
        await harness.service.refresh()
        assert harness.live.stopped == [1001]

    async def test_an_app_copy_that_will_not_stop_is_tried_once(self, harness: Harness) -> None:
        harness.running(SID, "/dev/pts/3")
        harness.running(SID, "/dev/pts/9", entrypoint="sdk-cli")
        harness.live.stop_fails = True
        calls = 0
        real_stop = harness.live.stop

        def counting_stop(procs: list[LiveProcess], timeout: float) -> bool:
            nonlocal calls
            calls += 1
            return real_stop(procs, timeout)

        harness.live.stop = counting_stop  # type: ignore[method-assign]
        await harness.service.refresh()
        await harness.service.refresh()
        assert calls == 1

    async def test_app_copies_alone_are_never_stopped_by_refresh(self, harness: Harness) -> None:
        harness.running(SID, "/dev/pts/9", entrypoint="sdk-cli")
        harness.running(SID, "/dev/pts/8", entrypoint="sdk-cli")
        await harness.service.refresh()
        assert harness.live.stopped == []

    async def test_a_session_in_tmux_opens_a_tab_attached_to_its_window(self, harness: Harness) -> None:
        harness.live.procs.append(
            LiveProcess(1000, SID, harness.roots[0].path, "interactive", "idle", "/dev/pts/0", "cli", PANE)
        )
        await harness.service.refresh()
        assert harness.row(SID)["state"] == "elsewhere"
        assert (await harness.service.open_or_focus(SID)).action == "opened"
        command, title = harness.terminal.opened[0]
        assert command.startswith(f"tmux -S {PANE.socket} new-session -t claude-rc") and command.endswith("@3")
        assert title == "work task"
        assert harness.live.stopped == []

    async def test_a_tab_attached_to_the_tmux_window_counts_as_open_and_is_focused(self, harness: Harness) -> None:
        harness.terminal.tabs.append(TermSession("tab-7", "/dev/pts/5"))
        harness.live.procs.append(
            LiveProcess(
                1000, SID, harness.roots[0].path, "interactive", "idle", "/dev/pts/0", "cli", PANE, ("/dev/pts/5",)
            )
        )
        await harness.service.refresh()
        assert harness.row(SID)["state"] == "open"
        assert (await harness.service.open_or_focus(SID)).action == "focused"
        assert (harness.terminal.focused, harness.terminal.opened) == (["tab-7"], [])

    async def test_tmux_plus_another_terminal_copy_is_still_refused(self, harness: Harness) -> None:
        harness.live.procs.append(
            LiveProcess(1000, SID, harness.roots[0].path, "interactive", "idle", "/dev/pts/0", "cli", PANE)
        )
        harness.running(SID, "/dev/ttys999")
        await harness.service.refresh()
        with pytest.raises(OpenError) as err:
            await harness.service.open_or_focus(SID)
        assert err.value.code == "running_elsewhere"

    async def test_unknown_live_state_refuses_to_open_and_keeps_last_known_state(self, harness: Harness) -> None:
        harness.terminal.tabs.append(TermSession("tab-1", "/dev/ttys005"))
        harness.running(SID, "/dev/ttys005")
        await harness.service.refresh()
        harness.live.fail = True
        await harness.service.refresh()
        assert harness.row(SID)["state"] == "open"
        assert any("last known state" in w for w in harness.service.snapshot["warnings"])
        with pytest.raises(OpenError) as err:
            await harness.service.open_or_focus(OTHER)
        assert err.value.code == "live_unknown"

    async def test_a_missing_folder_is_reported(self, harness: Harness, make_root: Callable[..., FakeRoot]) -> None:
        harness.roots[0].session([user("gone", cwd="/does/not/exist")], "aaaaaaaa-0000-0000-0000-000000000009")
        await harness.service.refresh()
        with pytest.raises(OpenError) as err:
            await harness.service.open_or_focus("aaaaaaaa-0000-0000-0000-000000000009")
        assert err.value.code == "cwd_missing"

    async def test_ids_are_validated_and_must_exist(self, harness: Harness) -> None:
        await harness.service.refresh()
        for bad, code in [("../../etc/passwd", "invalid_id"), (42, "invalid_id"), (SID.replace("1", "7"), "not_found")]:
            with pytest.raises(OpenError) as err:
                await harness.service.open_or_focus(bad)
            assert err.value.code == code


class TestNewSession:
    async def test_starts_in_a_folder_under_the_chosen_profile(self, harness: Harness, tmp_path: Path) -> None:
        folder, _ = await harness.service.new_session(str(tmp_path / "proj"), str(harness.roots[1].path))
        command, title = harness.terminal.opened[0]
        assert folder == str(tmp_path / "proj")
        assert command.endswith(" claude") and ".claude-personal" in command
        assert title == "proj"

    @pytest.mark.parametrize(
        ("cwd", "code"),
        [("relative/path", "bad_folder"), ("/does/not/exist", "bad_folder"), ("", "bad_folder"), (None, "bad_folder")],
    )
    async def test_rejects_bad_folders(self, harness: Harness, cwd: object, code: str) -> None:
        with pytest.raises(OpenError) as err:
            await harness.service.new_session(cwd, str(harness.roots[0].path))
        assert err.value.code == code

    async def test_rejects_a_file_and_an_unknown_profile(self, harness: Harness, tmp_path: Path) -> None:
        file = tmp_path / "file.txt"
        file.write_text("x")
        with pytest.raises(OpenError):
            await harness.service.new_session(str(file), str(harness.roots[0].path))
        with pytest.raises(OpenError) as err:
            await harness.service.new_session(str(tmp_path), "/etc")
        assert err.value.code == "bad_profile"


class TestSnapshotAndUserData:
    async def test_rows_carry_profile_cost_and_projects_have_totals(self, harness: Harness) -> None:
        await harness.service.refresh()
        snap = harness.service.snapshot
        assert harness.row(SID)["profile"] == "Work"
        assert harness.row(OTHER)["profile"] == "Personal"
        assert harness.row(SID)["cost"] == pytest.approx(4.0)  # 1M fresh Opus 5.5 input tokens at $4/M
        assert [p["label"] for p in snap["profiles"]] == ["Work", "Personal"]
        [project] = snap["projects"]
        assert project["count"] == 2

    async def test_busy_status_comes_from_claudes_registry(self, harness: Harness) -> None:
        harness.running(SID, None, status="busy")
        await harness.service.refresh()
        assert harness.row(SID)["busy"] is True

    async def test_rename_shows_both_names_and_survives_a_rescan(self, harness: Harness) -> None:
        await harness.service.refresh()
        assert harness.service.rename(SID, "  My   name ") == "My name"
        row = harness.row(SID)
        assert (row["name"], row["claudeName"], row["renamed"]) == ("My name", "work task", True)
        await harness.service.refresh()
        assert harness.row(SID)["name"] == "My name"
        harness.service.rename(SID, "")
        assert harness.row(SID)["renamed"] is False

    async def test_favorites_toggle(self, harness: Harness) -> None:
        await harness.service.refresh()
        harness.service.set_favorite(SID, True)
        assert harness.row(SID)["favorite"] is True
        harness.service.set_favorite(SID, False)
        assert harness.row(SID)["favorite"] is False

    async def test_search_matches_content_names_and_projects(self, harness: Harness) -> None:
        await harness.service.refresh()
        assert harness.service.search("side") == [OTHER]
        harness.service.rename(SID, "billing cleanup")
        assert harness.service.search("billing") == [SID]
        assert set(harness.service.search("proj")) == {SID, OTHER}

    async def test_detail_includes_summary_prompts_and_usage(self, harness: Harness) -> None:
        await harness.service.refresh()
        detail = harness.service.detail(SID)
        assert [p["text"] for p in detail["prompts"]] == ["work task"]
        assert detail["summarySource"] == "reply"
        assert detail["usage"]["models"][0]["label"] == "Opus 5.5"


class TestCommands:
    def test_paths_are_shell_quoted(self, harness: Harness) -> None:
        command = build_new_command("/tmp/My Projects/$(whoami)", harness.roots[1].path, harness.roots[0].path)
        assert command.startswith("cd '/tmp/My Projects/$(whoami)' && CLAUDE_CONFIG_DIR=")

    async def test_resume_command_quotes_the_folder(self, harness: Harness) -> None:
        await harness.service.refresh()
        info = harness.service._scanner.get(SID)
        assert info is not None
        assert build_resume_command(info, harness.roots[0].path).startswith("cd ")
