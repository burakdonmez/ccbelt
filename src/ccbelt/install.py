"""macOS `install`, `uninstall` and `doctor`, plus the checks Linux shares.

ccbelt never edits Claude's settings; on macOS it only adds one AutoLaunch file.
"""

from __future__ import annotations

import logging
import os
import plistlib
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import psutil

from ccbelt.config import Config

logger = logging.getLogger(__name__)

SHIM_MARKER = "# Installed by ccbelt."
ITERM_APP = Path("/Applications/iTerm.app")
MIN_ITERM_VERSION = (3, 4)

_SHIM_TEMPLATE = """#!/usr/bin/env python3
{marker} Adds the ccbelt panel to iTerm2's Toolbelt when iTerm2 launches.
# It replaces itself with ccbelt's own Python, keeping the ITERM2_COOKIE that iTerm2 passed in.
# Re-run `ccbelt install` after moving or reinstalling ccbelt; `ccbelt uninstall` removes this file.
import os

PYTHON = {python!r}
os.execv(PYTHON, [PYTHON, "-m", "ccbelt", "toolbelt"])
"""


def iterm_support_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "Application Support" / "iTerm2"


def shim_path(home: Path | None = None) -> Path:
    return iterm_support_dir(home) / "Scripts" / "AutoLaunch" / "ccbelt.py"


def render_shim(python: str) -> str:
    return _SHIM_TEMPLATE.format(marker=SHIM_MARKER, python=python)


def install(home: Path | None = None, python: str | None = None) -> Path:
    path = shim_path(home)
    if path.exists() and SHIM_MARKER not in path.read_text(encoding="utf-8", errors="replace"):
        raise FileExistsError(f"{path} exists and was not created by ccbelt; not overwriting it")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_shim(python or sys.executable), encoding="utf-8")
    path.chmod(0o755)
    return path


def api_enabled() -> bool:
    return _run(["/usr/bin/defaults", "read", "com.googlecode.iterm2", "EnableAPIServer"]).strip() == "1"


def enable_api() -> bool:
    """Turn on iTerm2's Python API (Settings > General > Magic). iTerm2 applies it on its next start."""
    result = subprocess.run(
        ["/usr/bin/defaults", "write", "com.googlecode.iterm2", "EnableAPIServer", "-bool", "true"],
        capture_output=True,
        check=False,
    )
    return result.returncode == 0


def iterm_running() -> bool:
    return any(_name(p) == "iTerm2" for p in psutil.process_iter(["name"]))


def running_servers() -> list[psutil.Process]:
    """`ccbelt serve` processes started by iTerm2 (preview servers are left alone)."""
    found = []
    for proc in psutil.process_iter(["cmdline"]):
        cmdline = proc.info.get("cmdline") or []
        if "ccbelt" in cmdline and "serve" in cmdline and "--preview" not in cmdline and proc.pid != os.getpid():
            found.append(proc)
    return found


def stop_running(timeout: float = 5.0) -> int:
    procs = running_servers()
    for proc in procs:
        try:
            proc.terminate()
        except psutil.Error:
            continue
    psutil.wait_procs(procs, timeout=timeout)
    return len(procs)


def start_now(timeout: float = 8.0) -> bool:
    """Ask the running iTerm2 to launch the AutoLaunch script, then wait for the panel server to appear."""
    result = subprocess.run(
        ["/usr/bin/osascript", "-e", 'tell application "iTerm2" to launch API script named "ccbelt.py"'],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if result.returncode != 0:
        logger.debug("osascript failed: %s", result.stderr.decode(errors="replace"))
        return False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if running_servers():
            return True
        time.sleep(0.3)
    return False


def _name(proc: psutil.Process) -> str:
    name = proc.info.get("name")
    return name if isinstance(name, str) else ""


def uninstall(config: Config, home: Path | None = None, purge: bool = False) -> list[str]:
    removed: list[str] = []
    path = shim_path(home)
    if path.exists():
        if SHIM_MARKER in path.read_text(encoding="utf-8", errors="replace"):
            path.unlink()
            removed.append(str(path))
        else:
            logger.warning("%s was not created by ccbelt; leaving it alone", path)
    if purge and config.state_dir.exists():
        shutil.rmtree(config.state_dir)
        removed.append(str(config.state_dir))
    return removed


@dataclass(frozen=True, slots=True)
class Check:
    ok: bool
    label: str
    detail: str = ""
    hint: str = ""


def doctor(config: Config, home: Path | None = None) -> list[Check]:
    checks = [_check_iterm_version(), _check_api_enabled(), _check_shim(home)]
    checks += root_checks(config)
    checks.append(check_claude_on_path())
    checks.append(check_server(config, "Restart iTerm2 (or run `ccbelt serve`)."))
    return checks


def root_checks(config: Config) -> list[Check]:
    checks: list[Check] = []
    if not config.roots:
        checks.append(Check(False, "Claude config roots", "none found", "Run Claude Code at least once."))
    for root in config.roots:
        readable = os.access(root / "projects", os.R_OK | os.X_OK)
        checks.append(Check(readable, f"Sessions readable in {root}", "" if readable else "permission denied"))
        registry = (root / "sessions").is_dir()
        checks.append(
            Check(
                registry,
                f"Live session registry in {root}",
                "" if registry else "missing",
                "" if registry else "Open-tab detection needs a recent Claude Code version.",
            )
        )
    return checks


def _check_iterm_version() -> Check:
    try:
        with (ITERM_APP / "Contents" / "Info.plist").open("rb") as fh:
            version = str(plistlib.load(fh).get("CFBundleShortVersionString", ""))
    except OSError:
        return Check(False, "iTerm2 installed", "not found in /Applications", "Install iTerm2 from iterm2.com.")
    parsed = tuple(int(p) for p in version.split(".")[:2] if p.isdigit())
    ok = parsed >= MIN_ITERM_VERSION
    return Check(ok, "iTerm2 version", version, "" if ok else "Update iTerm2 (3.4 or newer).")


def _check_api_enabled() -> Check:
    out = _run(["/usr/bin/defaults", "read", "com.googlecode.iterm2", "EnableAPIServer"])
    ok = out.strip() == "1"
    hint = "" if ok else "iTerm2 > Settings > General > Magic > Enable Python API."
    return Check(ok, "iTerm2 Python API enabled", "" if ok else "disabled", hint)


def _check_shim(home: Path | None) -> Check:
    path = shim_path(home)
    if not path.exists():
        return Check(False, "AutoLaunch script", "missing", "Run `ccbelt install`, then restart iTerm2.")
    text = path.read_text(encoding="utf-8", errors="replace")
    assignments = [line.split("=", 1)[1] for line in text.splitlines() if line.startswith("PYTHON =")]
    python = assignments[0].strip().strip("'\"") if assignments else ""
    if not python or not os.access(python, os.X_OK):
        return Check(False, "AutoLaunch script", f"points at a missing Python: {python}", "Run `ccbelt install` again.")
    return Check(True, "AutoLaunch script", str(path))


def check_claude_on_path() -> Check:
    shell = os.environ.get("SHELL", "/bin/zsh")
    found = _run([shell, "-l", "-i", "-c", "command -v claude"], timeout=15).strip().splitlines()
    path = found[-1] if found else ""
    ok = path.startswith("/") or path == "claude"
    hint = "" if ok else "Tabs run `claude --resume`; make sure `claude` is on your login shell's PATH."
    return Check(ok, "`claude` on login-shell PATH", path or "not found", hint)


def check_server(config: Config, hint: str) -> Check:
    try:
        url = config.url_path.read_text(encoding="utf-8").strip()
    except OSError:
        return Check(False, "Panel server running", "not running", hint)
    base, _, token = url.partition("/?t=")
    request = urllib.request.Request(f"{base}/api/sessions", headers={"X-Ccbelt-Token": token})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=3) as response:  # noqa: S310
            ok = response.status == 200
    except OSError:
        ok = False
    return Check(
        ok, "Panel server running", base if ok else "stale URL file; server not responding", "" if ok else hint
    )


def _run(cmd: list[str], timeout: float = 5) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False).stdout  # noqa: S603
    except (OSError, subprocess.SubprocessError):
        return ""
