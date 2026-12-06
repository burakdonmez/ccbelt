from __future__ import annotations

from pathlib import Path

import pytest

from ccbelt import install
from ccbelt.config import load_config


class TestInstall:
    def test_writes_an_executable_shim_that_execs_our_python(self, tmp_path: Path) -> None:
        path = install.install(home=tmp_path, python="/opt/venv/bin/python")
        assert path == tmp_path / "Library/Application Support/iTerm2/Scripts/AutoLaunch/ccbelt.py"
        assert path.stat().st_mode & 0o111
        text = path.read_text()
        assert install.SHIM_MARKER in text
        assert "PYTHON = '/opt/venv/bin/python'" in text
        assert '"-m", "ccbelt", "toolbelt"' in text
        compile(text, str(path), "exec")

    def test_reinstall_is_idempotent(self, tmp_path: Path) -> None:
        install.install(home=tmp_path, python="/a")
        path = install.install(home=tmp_path, python="/b")
        assert "PYTHON = '/b'" in path.read_text()

    def test_never_overwrites_a_script_it_did_not_create(self, tmp_path: Path) -> None:
        path = install.shim_path(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text("print('mine')\n")
        with pytest.raises(FileExistsError):
            install.install(home=tmp_path)
        config = load_config(home=tmp_path, env={})
        assert install.uninstall(config, home=tmp_path) == []
        assert path.read_text() == "print('mine')\n"

    def test_uninstall_removes_only_ccbelt_files(self, tmp_path: Path) -> None:
        install.install(home=tmp_path, python="/a")
        config = load_config(home=tmp_path, env={})
        config.state_dir.mkdir(parents=True)
        assert install.uninstall(config, home=tmp_path) == [str(install.shim_path(tmp_path))]
        assert config.state_dir.exists()
        assert install.uninstall(config, home=tmp_path, purge=True) == [str(config.state_dir)]
        assert not config.state_dir.exists()
