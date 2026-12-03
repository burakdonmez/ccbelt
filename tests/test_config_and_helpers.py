from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from ccbelt.config import default_config_file, default_profile_label, default_state_dir, discover_roots, load_config
from ccbelt.model import SessionInfo
from ccbelt.projects import project_labels
from ccbelt.retention import DAY_SECONDS, Retention
from ccbelt.summary import leading_sentences, summarize
from ccbelt.userdata import UserData


def make_home(tmp_path: Path, *names: str) -> Path:
    home = tmp_path / "home"
    for name in names:
        (home / name / "projects").mkdir(parents=True)
    return home


class TestConfig:
    def test_discovers_default_env_and_dash_roots(self, tmp_path: Path) -> None:
        home = make_home(tmp_path, ".claude", ".claude-personal", "elsewhere")
        roots = discover_roots(home, {"CLAUDE_CONFIG_DIR": str(home / "elsewhere")})
        assert [r.name for r in roots] == [".claude", "elsewhere", ".claude-personal"]

    def test_dirs_without_projects_and_excluded_roots_are_skipped(self, tmp_path: Path) -> None:
        home = make_home(tmp_path, ".claude", ".claude-work")
        (home / ".claude-empty").mkdir()
        roots = discover_roots(home, {}, exclude=[str(home / ".claude-work")])
        assert [r.name for r in roots] == [".claude"]

    def test_profile_labels_default_to_the_folder_convention(self) -> None:
        assert default_profile_label(Path("/u/.claude")) == "Default"
        assert default_profile_label(Path("/u/.claude-personal")) == "Personal"
        assert default_profile_label(Path("/u/.claude-client-a")) == "Client a"

    def test_profile_names_come_from_config_toml(self, tmp_path: Path) -> None:
        home = make_home(tmp_path, ".claude", ".claude-personal")
        state = home / "Library" / "Application Support" / "ccbelt"
        state.mkdir(parents=True)
        (state / "config.toml").write_text('[profile_names]\n"~/.claude" = "Work"\n')
        old_home = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            config = load_config(home=home, env={}, platform="darwin")
        finally:
            if old_home is not None:
                os.environ["HOME"] = old_home
        assert list(config.profiles().values()) == ["Work", "Personal"]

    def test_linux_uses_xdg_dirs(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        assert default_state_dir(home, {}, "linux") == home / ".local" / "state" / "ccbelt"
        assert default_config_file(home, {}, "linux") == home / ".config" / "ccbelt" / "config.toml"
        env = {"XDG_STATE_HOME": "/x/state", "XDG_CONFIG_HOME": "relative/is/ignored"}
        assert default_state_dir(home, env, "linux") == Path("/x/state/ccbelt")
        assert default_config_file(home, env, "linux") == home / ".config" / "ccbelt" / "config.toml"

    def test_linux_reads_config_toml_from_xdg_config(self, tmp_path: Path) -> None:
        home = make_home(tmp_path, ".claude", ".claude-personal")
        conf = home / ".config" / "ccbelt"
        conf.mkdir(parents=True)
        (conf / "config.toml").write_text(
            'wezterm_path = "~/apps/wezterm"\n[profile_names]\n"~/.claude-personal" = "Mine"\n'
        )
        config = load_config(home=home, env={}, platform="linux")
        assert config.state_dir == home / ".local" / "state" / "ccbelt"
        assert list(config.profiles().values()) == ["Default", "Mine"]
        assert config.wezterm_path == "~/apps/wezterm"

    def test_a_broken_config_file_is_ignored(self, tmp_path: Path) -> None:
        home = make_home(tmp_path, ".claude")
        state = home / "Library" / "Application Support" / "ccbelt"
        state.mkdir(parents=True)
        (state / "config.toml").write_text("this is [not toml")
        assert len(load_config(home=home, env={}, platform="darwin").roots) == 1


class TestProjectLabels:
    def test_unique_names_stay_short_and_clashes_get_a_parent(self) -> None:
        labels = project_labels(["/a/Core", "/b/Core", "/x/web"])
        assert labels == {"/a/Core": "a/Core", "/b/Core": "b/Core", "/x/web": "web"}

    def test_deeper_clashes_grow_until_unique(self) -> None:
        labels = project_labels(["/m/a/Core", "/n/a/Core"])
        assert labels == {"/m/a/Core": "m/a/Core", "/n/a/Core": "n/a/Core"}


class TestRetention:
    def write_settings(self, root: Path, data: object) -> None:
        root.mkdir(parents=True, exist_ok=True)
        (root / "settings.json").write_text(json.dumps(data))

    def test_default_is_thirty_days_from_last_modification(self, tmp_path: Path) -> None:
        assert Retention().expires_at(tmp_path, 1000.0) == pytest.approx(1000.0 + 30 * DAY_SECONDS)

    @pytest.mark.parametrize(("value", "days"), [(90, 90), (0, None), (-5, 30), ("ten", 30), (2.5, 30)])
    def test_cleanup_period_setting(self, tmp_path: Path, value: object, days: int | None) -> None:
        self.write_settings(tmp_path, {"cleanupPeriodDays": value})
        assert Retention().period_days(tmp_path) == days

    def test_setting_changes_are_picked_up(self, tmp_path: Path) -> None:
        retention = Retention()
        self.write_settings(tmp_path, {"cleanupPeriodDays": 10})
        assert retention.period_days(tmp_path) == 10
        time.sleep(0.01)
        self.write_settings(tmp_path, {"cleanupPeriodDays": 0})
        os.utime(tmp_path / "settings.json", (time.time() + 5, time.time() + 5))
        assert retention.period_days(tmp_path) is None


def session(**overrides: object) -> SessionInfo:
    fields: dict[str, object] = {
        "session_id": "x",
        "root": Path("/r"),
        "path": Path("/r/x.jsonl"),
        "cwd": "/w",
        "git_branch": None,
        "name": "n",
        "claude_title": None,
        "first_prompt": None,
        "last_prompt": None,
        "recap": None,
        "last_reply": None,
        "last_active": None,
        "started_at": None,
        "prompt_count": 0,
        "reply_count": 0,
        "versions": (),
        "file_mtime": 0.0,
        "usage": {},
        "subagent_usage": {},
        "hidden": False,
    }
    fields.update(overrides)
    return SessionInfo(**fields)  # type: ignore[arg-type]


class TestSummary:
    def test_claudes_recap_wins(self) -> None:
        result = summarize(session(recap="Built the API.", last_reply="## Done", first_prompt="build"))
        assert (result.text, result.source) == ("Built the API.", "recap")

    def test_last_reply_skips_code_and_markdown(self) -> None:
        reply = "## Milestone done\n```py\nprint(1)\n```\n- **All** tests `pass`"
        assert leading_sentences(reply) == "Milestone done All tests pass"

    def test_prompts_are_the_last_resort(self) -> None:
        result = summarize(session(first_prompt="start", last_prompt="finish"))
        assert (result.text, result.source) == ("start  →  finish", "prompts")
        assert summarize(session()).source == "none"


class TestUserData:
    def test_names_and_favorites_persist(self, tmp_path: Path) -> None:
        data = UserData(tmp_path / "u.sqlite3")
        data.set_favorite("s1", True)
        assert data.set_name("s1", "  a   b ") == "a b"
        again = UserData(tmp_path / "u.sqlite3")
        assert again.is_favorite("s1")
        assert again.name("s1") == "a b"
        assert again.set_name("s1", "") is None
        assert again.name("s1") is None

    def test_files_are_owner_only(self, tmp_path: Path) -> None:
        UserData(tmp_path / "u.sqlite3")
        assert (tmp_path / "u.sqlite3").stat().st_mode & 0o777 == 0o600
