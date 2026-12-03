from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from ccbelt import install_linux
from ccbelt.config import load_config
from ccbelt.install_linux import EXTENSION_UUID, UNIT_NAME


@dataclass
class FakeSystem:
    """systemctl, gnome-extensions and gsettings as seen through install_linux's runner."""

    enabled: list[str] = field(default_factory=lambda: ["other@example.com"])
    shell_knows_extension: bool = False
    service_starts: bool = True
    calls: list[list[str]] = field(default_factory=list)

    def run(self, argv: list[str]) -> tuple[int, str]:
        self.calls.append(argv)
        tool = argv[0]
        if tool == "systemctl":
            if argv[2] == "restart":
                return (0 if self.service_starts else 1), ""
            if argv[2] == "is-active":
                return (0, "active\n") if self.service_starts else (3, "failed\n")
            return 0, ""
        if tool == "gnome-extensions":
            if not self.shell_knows_extension:
                return 2, ""
            if argv[1] == "info":
                return 0, f"{EXTENSION_UUID}\n  Name: ccbelt\n  State: ACTIVE\n"
            return 0, ""
        if tool == "gsettings":
            if argv[1] == "get":
                return 0, "@as []\n" if not self.enabled else repr(self.enabled) + "\n"
            literal = argv[4]
            self.enabled = json.loads(literal.replace("'", '"'))
            return 0, ""
        return 127, ""


def env_for(home: Path) -> dict[str, str]:
    return {"XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share")}


class TestInstall:
    def test_installs_unit_and_extension_and_starts_the_service(self, tmp_path: Path) -> None:
        fake = FakeSystem()
        done = install_linux.install(home=tmp_path, env=env_for(tmp_path), python="/opt/venv/bin/python", run=fake.run)

        assert done.unit == tmp_path / ".config/systemd/user" / UNIT_NAME
        text = done.unit.read_text()
        assert install_linux.UNIT_MARKER in text
        assert "ExecStart=/opt/venv/bin/python -m ccbelt serve" in text
        assert "WantedBy=graphical-session.target" in text

        assert done.extension == tmp_path / ".local/share/gnome-shell/extensions" / EXTENSION_UUID
        metadata = json.loads((done.extension / "metadata.json").read_text())
        assert metadata["uuid"] == EXTENSION_UUID
        for name in ("extension.js", "api.js", "lib.js", "stylesheet.css", "icons/ccbelt-symbolic.svg"):
            assert (done.extension / name).is_file(), name

        assert ["systemctl", "--user", "enable", UNIT_NAME] in fake.calls
        assert ["systemctl", "--user", "restart", UNIT_NAME] in fake.calls
        assert done.service_started

    def test_a_new_extension_is_added_to_gnome_settings_until_the_next_login(self, tmp_path: Path) -> None:
        fake = FakeSystem(shell_knows_extension=False)
        done = install_linux.install(home=tmp_path, env=env_for(tmp_path), python="/p", run=fake.run)
        assert fake.enabled == ["other@example.com", EXTENSION_UUID]
        assert not done.extension_loaded

    def test_empty_enabled_list_is_handled(self, tmp_path: Path) -> None:
        fake = FakeSystem(enabled=[])
        install_linux.install(home=tmp_path, env=env_for(tmp_path), python="/p", run=fake.run)
        assert fake.enabled == [EXTENSION_UUID]

    def test_a_loaded_extension_is_enabled_through_gnome_extensions(self, tmp_path: Path) -> None:
        fake = FakeSystem(shell_knows_extension=True)
        done = install_linux.install(home=tmp_path, env=env_for(tmp_path), python="/p", run=fake.run)
        assert ["gnome-extensions", "enable", EXTENSION_UUID] in fake.calls
        assert not any(c[:2] == ["gsettings", "set"] for c in fake.calls)
        assert done.extension_loaded

    def test_reinstall_replaces_old_extension_files(self, tmp_path: Path) -> None:
        fake = FakeSystem()
        done = install_linux.install(home=tmp_path, env=env_for(tmp_path), python="/a", run=fake.run)
        (done.extension / "stale.js").write_text("old")
        install_linux.install(home=tmp_path, env=env_for(tmp_path), python="/b", run=fake.run)
        assert not (done.extension / "stale.js").exists()
        assert "ExecStart=/b -m ccbelt serve" in done.unit.read_text()

    def test_never_overwrites_a_unit_it_did_not_create(self, tmp_path: Path) -> None:
        unit = install_linux.unit_path(tmp_path, env_for(tmp_path))
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\nExecStart=/bin/mine\n")
        with pytest.raises(FileExistsError):
            install_linux.install(home=tmp_path, env=env_for(tmp_path), python="/p", run=FakeSystem().run)

    def test_paths_with_spaces_are_quoted_in_exec_start(self) -> None:
        assert 'ExecStart="/My Apps/python" -m ccbelt serve' in install_linux.render_unit("/My Apps/python")


class TestUninstall:
    def test_removes_unit_extension_and_settings_entry(self, tmp_path: Path) -> None:
        fake = FakeSystem()
        env = env_for(tmp_path)
        done = install_linux.install(home=tmp_path, env=env, python="/p", run=fake.run)
        config = load_config(home=tmp_path, env={}, platform="linux")
        config.state_dir.mkdir(parents=True)

        removed = install_linux.uninstall(config, home=tmp_path, env=env, run=fake.run)

        assert str(done.unit) in removed and str(done.extension) in removed
        assert not done.unit.exists() and not done.extension.exists()
        assert ["systemctl", "--user", "disable", "--now", UNIT_NAME] in fake.calls
        assert fake.enabled == ["other@example.com"]
        assert config.state_dir.exists()

    def test_purge_also_removes_the_state_dir(self, tmp_path: Path) -> None:
        config = load_config(home=tmp_path, env={}, platform="linux")
        config.state_dir.mkdir(parents=True)
        removed = install_linux.uninstall(
            config, home=tmp_path, env=env_for(tmp_path), purge=True, run=FakeSystem().run
        )
        assert removed == [str(config.state_dir)]
        assert not config.state_dir.exists()

    def test_leaves_a_foreign_unit_alone(self, tmp_path: Path) -> None:
        unit = install_linux.unit_path(tmp_path, env_for(tmp_path))
        unit.parent.mkdir(parents=True)
        unit.write_text("[Service]\n")
        config = load_config(home=tmp_path, env={}, platform="linux")
        install_linux.uninstall(config, home=tmp_path, env=env_for(tmp_path), run=FakeSystem().run)
        assert unit.exists()


class TestDoctor:
    def test_reports_service_and_extension_state(self, tmp_path: Path) -> None:
        fake = FakeSystem(shell_knows_extension=True)
        install_linux.install(home=tmp_path, env=env_for(tmp_path), python="/p", run=fake.run)
        config = load_config(home=tmp_path, env={}, platform="linux")
        checks = {c.label: c for c in install_linux.doctor(config, home=tmp_path, run=fake.run)}
        assert checks["ccbelt service"].ok
        assert checks["GNOME Shell extension active"].ok
        assert not checks["WezTerm installed"].ok  # the fake runner has no wezterm
