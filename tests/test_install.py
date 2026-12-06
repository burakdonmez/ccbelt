from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from ccbelt import install
from ccbelt.config import load_config


@pytest.fixture(autouse=True)
def no_processes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never touch the real app or servers from tests."""
    monkeypatch.setattr(install, "quit_app", lambda timeout=5.0: 0)
    monkeypatch.setattr(install, "unregister_login_item", lambda home=None: None)


def fake_app(path: Path, bundle_id: str = install.BUNDLE_ID) -> Path:
    (path / "Contents" / "Resources").mkdir(parents=True)
    with (path / "Contents" / "Info.plist").open("wb") as fh:
        plistlib.dump({"CFBundleIdentifier": bundle_id}, fh)
    return path


class TestToolbeltShim:
    def test_writes_an_executable_shim_that_runs_the_toolbelt_view(self, tmp_path: Path) -> None:
        path = install.install_shim(home=tmp_path, python="/opt/venv/bin/python")
        assert path == tmp_path / "Library/Application Support/iTerm2/Scripts/AutoLaunch/ccbelt.py"
        assert path.stat().st_mode & 0o111
        text = path.read_text()
        assert install.SHIM_MARKER in text
        assert "PYTHON = '/opt/venv/bin/python'" in text
        assert '"-m", "ccbelt", "toolbelt"' in text
        compile(text, str(path), "exec")
        assert install.shim_installed(tmp_path)

    def test_reinstall_is_idempotent(self, tmp_path: Path) -> None:
        install.install_shim(home=tmp_path, python="/a")
        path = install.install_shim(home=tmp_path, python="/b")
        assert "PYTHON = '/b'" in path.read_text()

    def test_never_overwrites_a_script_it_did_not_create(self, tmp_path: Path) -> None:
        path = install.shim_path(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text("print('mine')\n")
        with pytest.raises(FileExistsError):
            install.install_shim(home=tmp_path)
        assert not install.shim_installed(tmp_path)
        config = load_config(home=tmp_path, env={})
        assert install.uninstall(config, home=tmp_path) == []
        assert path.read_text() == "print('mine')\n"


class TestApp:
    def test_the_bundle_version_comes_from_the_package(self) -> None:
        template = (install.APP_SOURCES / "Info.plist").read_text()
        rendered = plistlib.loads(install.render_info_plist(template, "1.2.3").encode())
        assert rendered["CFBundleShortVersionString"] == "1.2.3"
        assert rendered["CFBundleIdentifier"] == install.BUNDLE_ID
        assert rendered["CFBundleExecutable"] == install.APP_EXECUTABLE
        assert rendered["LSUIElement"] is True
        assert rendered["NSAppleEventsUsageDescription"]

    def test_the_swift_sources_ship_with_the_package(self) -> None:
        assert (install.APP_SOURCES / "Package.swift").is_file()
        assert list((install.APP_SOURCES / "Sources" / "CCBelt").glob("*.swift"))

    def test_install_replaces_our_app(self, tmp_path: Path) -> None:
        old = fake_app(install.app_path(tmp_path))
        (old / "old-file").write_text("x")
        staged = fake_app(tmp_path / "staged" / install.APP_BUNDLE)
        (staged / "Contents" / "Resources" / install.PYTHON_RESOURCE).write_text("/venv/bin/python\n")
        dest = install.install_app(staged, home=tmp_path)
        assert dest == old and not (dest / "old-file").exists()
        assert install.app_python(tmp_path) == "/venv/bin/python"
        assert not staged.exists()

    def test_install_never_replaces_someone_elses_app(self, tmp_path: Path) -> None:
        fake_app(install.app_path(tmp_path), bundle_id="com.example.other")
        staged = fake_app(tmp_path / "staged" / install.APP_BUNDLE)
        with pytest.raises(FileExistsError):
            install.install_app(staged, home=tmp_path)


class TestUninstall:
    def test_removes_only_ccbelt_files(self, tmp_path: Path) -> None:
        app = fake_app(install.app_path(tmp_path))
        install.install_shim(home=tmp_path, python="/a")
        config = load_config(home=tmp_path, env={})
        config.state_dir.mkdir(parents=True)
        assert install.uninstall(config, home=tmp_path) == [str(app), str(install.shim_path(tmp_path))]
        assert config.state_dir.exists()
        assert install.uninstall(config, home=tmp_path, purge=True) == [str(config.state_dir)]
        assert not config.state_dir.exists()

    def test_leaves_a_foreign_app_alone(self, tmp_path: Path) -> None:
        app = fake_app(install.app_path(tmp_path), bundle_id="com.example.other")
        config = load_config(home=tmp_path, env={})
        assert install.uninstall(config, home=tmp_path) == []
        assert app.exists()
