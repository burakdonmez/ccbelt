"""Locating Claude config roots and ccbelt's own state."""

from __future__ import annotations

import logging
import os
import sys
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

APP_NAME = "ccbelt"


def default_root(home: Path | None = None) -> Path:
    return (home or Path.home()) / ".claude"


def default_state_dir(
    home: Path | None = None, env: Mapping[str, str] | None = None, platform: str = sys.platform
) -> Path:
    """Cache, log and panel.url. macOS: Application Support; elsewhere $XDG_STATE_HOME/ccbelt."""
    home = home or Path.home()
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_NAME
    return _xdg(env, "XDG_STATE_HOME", home / ".local" / "state") / APP_NAME


def default_config_file(
    home: Path | None = None, env: Mapping[str, str] | None = None, platform: str = sys.platform
) -> Path:
    """config.toml. macOS keeps it beside the cache; elsewhere $XDG_CONFIG_HOME/ccbelt."""
    home = home or Path.home()
    if platform == "darwin":
        return default_state_dir(home, env, platform) / "config.toml"
    return _xdg(env, "XDG_CONFIG_HOME", home / ".config") / APP_NAME / "config.toml"


def _xdg(env: Mapping[str, str] | None, name: str, fallback: Path) -> Path:
    value = (os.environ if env is None else env).get(name, "")
    # The XDG spec says relative values are invalid and must be ignored.
    return Path(value) if value and os.path.isabs(value) else fallback


@dataclass(frozen=True, slots=True)
class Config:
    roots: tuple[Path, ...]
    state_dir: Path
    default_root: Path
    # Display names for config roots, from `[profile_names]` in config.toml.
    profile_names: Mapping[Path, str] = field(default_factory=dict)
    # Linux: the wezterm executable, when it is not on PATH or in ~/.local/bin.
    wezterm_path: str | None = None

    def profile_label(self, root: Path) -> str:
        return self.profile_names.get(root) or default_profile_label(root)

    def profiles(self) -> dict[Path, str]:
        """Every config root with its display name, default root first."""
        ordered = sorted(self.roots, key=lambda r: (r != self.default_root, str(r)))
        return {root: self.profile_label(root) for root in ordered}

    @property
    def db_path(self) -> Path:
        return self.state_dir / "index.sqlite3"

    @property
    def userdata_path(self) -> Path:
        return self.state_dir / "userdata.sqlite3"

    @property
    def log_path(self) -> Path:
        return self.state_dir / "ccbelt.log"

    @property
    def url_path(self) -> Path:
        """Holds the running panel's URL (with its token) for `doctor` and browser debugging; mode 0600."""
        return self.state_dir / "panel.url"


def discover_roots(
    home: Path,
    env: Mapping[str, str],
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> list[Path]:
    """Claude config roots that hold a `projects/` dir.

    Candidates: ~/.claude, $CLAUDE_CONFIG_DIR, every ~/.claude-* dir, plus `include`.
    """
    candidates: list[Path] = [default_root(home)]
    if env_root := env.get("CLAUDE_CONFIG_DIR"):
        candidates.append(Path(env_root).expanduser())
    candidates.extend(sorted(p for p in home.glob(".claude-*") if p.is_dir()))
    candidates.extend(_expand(p, home) for p in include)

    excluded = {_normalize(_expand(p, home)) for p in exclude}
    roots: list[Path] = []
    seen: set[Path] = set()
    for candidate in candidates:
        norm = _normalize(candidate)
        if norm in seen or norm in excluded:
            continue
        seen.add(norm)
        if (candidate / "projects").is_dir():
            roots.append(norm)
    return roots


def load_config(home: Path | None = None, env: Mapping[str, str] | None = None, platform: str = sys.platform) -> Config:
    home = home or Path.home()
    env = os.environ if env is None else env
    state_dir = default_state_dir(home, env, platform)
    settings = _read_config_file(default_config_file(home, env, platform))
    include = _str_list(settings.get("include_roots"))
    exclude = _str_list(settings.get("exclude_roots"))
    names = settings.get("profile_names")
    profile_names = (
        {_normalize(_expand(k, home)): v.strip() for k, v in names.items() if isinstance(v, str) and v.strip()}
        if isinstance(names, dict)
        else {}
    )
    return Config(
        roots=tuple(discover_roots(home, env, include, exclude)),
        state_dir=state_dir,
        default_root=_normalize(default_root(home)),
        profile_names=profile_names,
        wezterm_path=wezterm if isinstance(wezterm := settings.get("wezterm_path"), str) and wezterm else None,
    )


def default_profile_label(root: Path) -> str:
    """`.claude` -> Default, `.claude-personal` -> Personal (the claude-multiprofile convention)."""
    name = root.name
    if name == ".claude":
        return "Default"
    suffix = name.removeprefix(".claude-") if name.startswith(".claude-") else name.lstrip(".")
    return suffix.replace("-", " ").replace("_", " ").capitalize() or name


def ensure_state_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)


def _expand(raw: str, home: Path) -> Path:
    """Like expanduser, but against `home`, so tests and callers with another home stay consistent."""
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return home / raw[2:]
    return Path(raw).expanduser()


def _normalize(path: Path) -> Path:
    try:
        return path.resolve()
    except OSError:
        return path.absolute()


def _read_config_file(path: Path) -> dict[str, object]:
    try:
        with path.open("rb") as fh:
            return tomllib.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError):
        logger.warning("ignoring unreadable config file %s", path, exc_info=True)
        return {}


def _str_list(value: object) -> list[str]:
    if isinstance(value, list):
        return [v for v in value if isinstance(v, str)]
    return []
