"""Linux `install`, `restart`, `uninstall` and `doctor`: a systemd user service plus a GNOME Shell extension.

Nothing outside ccbelt's own unit file, extension folder and state dir is touched, apart from adding
the extension to GNOME's `enabled-extensions` list.
"""

from __future__ import annotations

import ast
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path

from ccbelt.config import Config
from ccbelt.install import Check, check_claude_on_path, check_server, root_checks
from ccbelt.wezterm.bridge import find_wezterm

logger = logging.getLogger(__name__)

EXTENSION_UUID = "ccbelt@burakdonmez.github.io"
UNIT_NAME = "ccbelt.service"
UNIT_MARKER = "# Installed by ccbelt."

_UNIT_TEMPLATE = """{marker} `ccbelt uninstall` removes it; `ccbelt install` rewrites it.
[Unit]
Description=ccbelt: Claude Code sessions for GNOME and WezTerm
PartOf=graphical-session.target
After=graphical-session.target

[Service]
ExecStart={exec_start}
Restart=on-failure
RestartSec=3

[Install]
WantedBy=graphical-session.target
"""

# argv -> (exit code, stdout)
Runner = Callable[[list[str]], tuple[int, str]]


@dataclass(frozen=True, slots=True)
class Installed:
    unit: Path
    extension: Path
    # Whether GNOME Shell already knows the extension. A newly copied one loads only after the
    # next log-in on Wayland, because the Shell can't be restarted in place.
    extension_loaded: bool
    service_started: bool


def unit_path(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    config_home = env.get("XDG_CONFIG_HOME", "")
    base = Path(config_home) if os.path.isabs(config_home) else (home or Path.home()) / ".config"
    return base / "systemd" / "user" / UNIT_NAME


def extension_dir(home: Path | None = None, env: Mapping[str, str] | None = None) -> Path:
    env = os.environ if env is None else env
    data_home = env.get("XDG_DATA_HOME", "")
    base = Path(data_home) if os.path.isabs(data_home) else (home or Path.home()) / ".local" / "share"
    return base / "gnome-shell" / "extensions" / EXTENSION_UUID


def render_unit(python: str) -> str:
    quoted = f'"{python}"' if any(c.isspace() for c in python) else python
    return _UNIT_TEMPLATE.format(marker=UNIT_MARKER, exec_start=f"{quoted} -m ccbelt serve")


def install(
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    python: str | None = None,
    run: Runner | None = None,
) -> Installed:
    run = run or _run
    unit = unit_path(home, env)
    if unit.exists() and UNIT_MARKER not in unit.read_text(encoding="utf-8", errors="replace"):
        raise FileExistsError(f"{unit} exists and was not created by ccbelt; not overwriting it")

    extension = extension_dir(home, env)
    _copy_extension(extension)
    _enable_extension(run)

    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(render_unit(python or sys.executable), encoding="utf-8")
    run(["systemctl", "--user", "daemon-reload"])
    run(["systemctl", "--user", "enable", UNIT_NAME])
    # restart rather than start, so a reinstall after an upgrade runs the new code.
    started = run(["systemctl", "--user", "restart", UNIT_NAME])[0] == 0
    return Installed(unit, extension, extension_state(run) is not None, started)


def restart(run: Runner | None = None) -> bool:
    return (run or _run)(["systemctl", "--user", "restart", UNIT_NAME])[0] == 0


def stop(run: Runner | None = None) -> bool:
    return (run or _run)(["systemctl", "--user", "stop", UNIT_NAME])[0] == 0


def uninstall(
    config: Config,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    purge: bool = False,
    run: Runner | None = None,
) -> list[str]:
    run = run or _run
    removed: list[str] = []
    unit = unit_path(home, env)
    if unit.exists():
        if UNIT_MARKER in unit.read_text(encoding="utf-8", errors="replace"):
            run(["systemctl", "--user", "disable", "--now", UNIT_NAME])
            unit.unlink()
            run(["systemctl", "--user", "daemon-reload"])
            removed.append(str(unit))
        else:
            logger.warning("%s was not created by ccbelt; leaving it alone", unit)
    _disable_extension(run)
    extension = extension_dir(home, env)
    if extension.is_dir():
        shutil.rmtree(extension)
        removed.append(str(extension))
    if purge and config.state_dir.exists():
        shutil.rmtree(config.state_dir)
        removed.append(str(config.state_dir))
    return removed


def extension_state(run: Runner | None = None) -> str | None:
    """GNOME Shell's state for the extension (ACTIVE, INACTIVE, ERROR, ...), or None if it doesn't know it."""
    code, out = (run or _run)(["gnome-extensions", "info", EXTENSION_UUID])
    if code != 0:
        return None
    for line in out.splitlines():
        key, _, value = line.strip().partition(":")
        if key == "State":
            return value.strip()
    return "UNKNOWN"


def doctor(config: Config, home: Path | None = None, run: Runner | None = None) -> list[Check]:
    run = run or _run
    checks = [_check_wezterm(config, run), _check_service(run), *_extension_checks(home, run)]
    checks += root_checks(config)
    checks.append(check_claude_on_path())
    checks.append(check_server(config, "Start it with `systemctl --user start ccbelt` or run `ccbelt install`."))
    return checks


# Internals


def _copy_extension(target: Path) -> None:
    source = resources.files("ccbelt.gnome").joinpath("extension")
    if target.is_dir():
        # The folder is named by our extension's uuid, so it only ever holds our own files.
        shutil.rmtree(target)
    _copy_tree(source, target)


def _copy_tree(source: Traversable, target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.name == "__pycache__":
            continue
        if item.is_dir():
            _copy_tree(item, target / item.name)
        else:
            (target / item.name).write_bytes(item.read_bytes())


def _enable_extension(run: Runner) -> None:
    """Add the extension to GNOME's enabled list. `gnome-extensions enable` only works once the Shell
    has seen the extension (after a log-in), so the setting is edited directly when it fails."""
    if run(["gnome-extensions", "enable", EXTENSION_UUID])[0] == 0:
        return
    enabled = _enabled_extensions(run)
    if enabled is not None and EXTENSION_UUID not in enabled:
        _set_enabled_extensions(run, [*enabled, EXTENSION_UUID])


def _disable_extension(run: Runner) -> None:
    run(["gnome-extensions", "disable", EXTENSION_UUID])
    enabled = _enabled_extensions(run)
    if enabled is not None and EXTENSION_UUID in enabled:
        _set_enabled_extensions(run, [e for e in enabled if e != EXTENSION_UUID])


def _enabled_extensions(run: Runner) -> list[str] | None:
    code, out = run(["gsettings", "get", "org.gnome.shell", "enabled-extensions"])
    if code != 0:
        return None
    text = out.strip().removeprefix("@as").strip()
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        logger.warning("could not parse enabled-extensions: %r", out[:200])
        return None
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else None


def _set_enabled_extensions(run: Runner, values: list[str]) -> None:
    literal = "[" + ", ".join(repr(v) for v in values) + "]"
    run(["gsettings", "set", "org.gnome.shell", "enabled-extensions", literal])


def _check_wezterm(config: Config, run: Runner) -> Check:
    path = find_wezterm(config.wezterm_path)
    code, out = run([path, "--version"])
    if code != 0:
        return Check(
            False,
            "WezTerm installed",
            "not found",
            "Install WezTerm (see the README), or set wezterm_path in ~/.config/ccbelt/config.toml.",
        )
    return Check(True, "WezTerm installed", f"{out.strip()} at {path}")


def _check_service(run: Runner) -> Check:
    code, out = run(["systemctl", "--user", "is-active", UNIT_NAME])
    state = out.strip() or "unknown"
    ok = code == 0
    hint = "" if ok else "Run `ccbelt install`, or see `journalctl --user -u ccbelt`."
    return Check(ok, "ccbelt service", state, hint)


def _extension_checks(home: Path | None, run: Runner) -> list[Check]:
    installed = (extension_dir(home) / "metadata.json").is_file()
    checks = [
        Check(installed, "GNOME Shell extension installed", "" if installed else "missing", "Run `ccbelt install`.")
    ]
    if installed:
        state = extension_state(run)
        ok = state == "ACTIVE"
        hint = (
            "Log out and back in once so GNOME loads it."
            if state is None
            else "Enable it in the Extensions app, or see `journalctl --user -b /usr/bin/gnome-shell`."
        )
        checks.append(Check(ok, "GNOME Shell extension active", state or "not loaded yet", "" if ok else hint))
    return checks


def _run(cmd: list[str]) -> tuple[int, str]:
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=15, check=False)  # noqa: S603
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("%s failed: %s", cmd[0], exc)
        return 127, ""
    return done.returncode, done.stdout
