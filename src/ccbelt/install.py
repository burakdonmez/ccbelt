"""macOS `install`, `restart`, `uninstall` and `doctor`, plus the checks Linux shares.

`install` builds the menu bar app from its Swift sources (shipped in this package) with Apple's
Command Line Tools, puts it in ~/Applications and starts it. Optionally it adds an iTerm2
AutoLaunch script that shows the same panel in iTerm2's Toolbelt. ccbelt never edits Claude's
settings.
"""

from __future__ import annotations

import contextlib
import logging
import os
import plistlib
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path

import psutil

from ccbelt.config import Config, ensure_state_dir

logger = logging.getLogger(__name__)

BUNDLE_ID = "io.github.burakdonmez.ccbelt"
APP_BUNDLE = "ccbelt.app"
APP_EXECUTABLE = "CCBelt"
# Read by the app (Backend.swift): the Python that runs `ccbelt serve --menubar`.
PYTHON_RESOURCE = "backend-python"
APP_SOURCES = Path(__file__).parent / "macos" / "app"
BUILD_TIMEOUT_SECONDS = 900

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

Log = Callable[[str], None]


class BuildError(RuntimeError):
    pass


# The menu bar app


def app_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Applications" / APP_BUNDLE


def have_build_tools() -> bool:
    """Apple's Command Line Tools (or Xcode), which bring `swift`."""
    try:
        selected = subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, check=False, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return False
    # Without them, /usr/bin/swift would open an install dialog instead of failing.
    return selected.returncode == 0 and bool(_run(["/usr/bin/xcrun", "--find", "swift"], timeout=30).strip())


def build_app(config: Config, python: str | None = None, log: Log = logger.info) -> Path:
    """Compile the Swift sources and assemble a signed ccbelt.app in the state dir. Returns its path."""
    ensure_state_dir(config.state_dir)
    work = config.state_dir / "app-build"
    source = work / "src"
    shutil.rmtree(source, ignore_errors=True)
    shutil.copytree(APP_SOURCES, source, ignore=shutil.ignore_patterns(".build"))
    command = ["/usr/bin/xcrun", "swift", "build", "-c", "release"]
    command += ["--package-path", str(source), "--scratch-path", str(work / ".build")]
    log("Compiling…")
    result = subprocess.run(command, capture_output=True, text=True, check=False, timeout=BUILD_TIMEOUT_SECONDS)  # noqa: S603
    if result.returncode != 0:
        (work / "build.log").write_text(result.stdout + result.stderr, encoding="utf-8")
        raise BuildError(f"swift build failed; see {work / 'build.log'}")
    binary = work / ".build" / "release" / APP_EXECUTABLE

    staged = work / APP_BUNDLE
    shutil.rmtree(staged, ignore_errors=True)
    (staged / "Contents" / "MacOS").mkdir(parents=True)
    (staged / "Contents" / "Resources").mkdir()
    shutil.copy2(binary, staged / "Contents" / "MacOS" / APP_EXECUTABLE)
    template = (APP_SOURCES / "Info.plist").read_text(encoding="utf-8")
    (staged / "Contents" / "Info.plist").write_text(render_info_plist(template, _version()), encoding="utf-8")
    (staged / "Contents" / "Resources" / PYTHON_RESOURCE).write_text(
        (python or sys.executable) + "\n", encoding="utf-8"
    )
    # Ad hoc: no Apple account needed. macOS asks for permissions again after each rebuild.
    sign = subprocess.run(  # noqa: S603
        ["/usr/bin/codesign", "--force", "--sign", "-", str(staged)], capture_output=True, text=True, check=False
    )
    if sign.returncode != 0:
        raise BuildError(f"codesign failed: {sign.stderr.strip()}")
    return staged


def render_info_plist(template: str, version: str) -> str:
    return template.replace("__VERSION__", version)


def install_app(staged: Path, home: Path | None = None) -> Path:
    """Replace ~/Applications/ccbelt.app with the freshly built one (quitting the old one first)."""
    dest = app_path(home)
    if dest.exists() and not is_our_app(dest):
        raise FileExistsError(f"{dest} exists and was not created by ccbelt; not replacing it")
    quit_app()
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(dest, ignore_errors=True)
    shutil.move(str(staged), dest)
    return dest


def is_our_app(path: Path) -> bool:
    try:
        with (path / "Contents" / "Info.plist").open("rb") as fh:
            return bool(plistlib.load(fh).get("CFBundleIdentifier") == BUNDLE_ID)
    except (OSError, plistlib.InvalidFileException):
        return False


def app_python(home: Path | None = None) -> str:
    try:
        return (app_path(home) / "Contents" / "Resources" / PYTHON_RESOURCE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def launch_app(home: Path | None = None) -> bool:
    result = subprocess.run(["/usr/bin/open", str(app_path(home))], capture_output=True, check=False, timeout=30)  # noqa: S603
    return result.returncode == 0


def app_processes() -> list[psutil.Process]:
    suffix = f"/{APP_BUNDLE}/Contents/MacOS/{APP_EXECUTABLE}"
    found = []
    for proc in psutil.process_iter(["exe"]):
        exe = proc.info.get("exe")
        if isinstance(exe, str) and exe.endswith(suffix):
            found.append(proc)
    return found


def quit_app(timeout: float = 5.0) -> int:
    """Stop the app; its backend exits with it (its stdin closes)."""
    procs = app_processes()
    _terminate(procs, timeout)
    _terminate(running_servers(), timeout)
    return len(procs)


def unregister_login_item(home: Path | None = None) -> None:
    """Only the app itself can remove its login item."""
    binary = app_path(home) / "Contents" / "MacOS" / APP_EXECUTABLE
    if binary.exists():
        subprocess.run([str(binary), "--unregister-login"], capture_output=True, check=False, timeout=15)  # noqa: S603


def running_servers() -> list[psutil.Process]:
    """`ccbelt serve` processes (preview servers are left alone)."""
    found = []
    for proc in psutil.process_iter(["cmdline"]):
        cmdline = proc.info.get("cmdline") or []
        if "ccbelt" in cmdline and "serve" in cmdline and "--preview" not in cmdline and proc.pid != os.getpid():
            found.append(proc)
    return found


def restart(home: Path | None = None) -> str:
    """Restart the backend (the app starts a new one at once), or start the app if it isn't running."""
    if app_processes():
        _terminate(running_servers(), 5.0)
        return "restarted"
    return "started" if launch_app(home) else "failed"


def _terminate(procs: list[psutil.Process], timeout: float) -> None:
    for proc in procs:
        try:
            proc.terminate()
        except psutil.Error:
            continue
    psutil.wait_procs(procs, timeout=timeout)


def _version() -> str:
    try:
        return metadata.version("ccbelt")
    except metadata.PackageNotFoundError:
        return "0"


# The iTerm2 Toolbelt view


def iterm_installed() -> bool:
    return ITERM_APP.is_dir() or (Path.home() / "Applications" / "iTerm.app").is_dir()


def iterm_support_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "Application Support" / "iTerm2"


def shim_path(home: Path | None = None) -> Path:
    return iterm_support_dir(home) / "Scripts" / "AutoLaunch" / "ccbelt.py"


def render_shim(python: str) -> str:
    return _SHIM_TEMPLATE.format(marker=SHIM_MARKER, python=python)


def install_shim(home: Path | None = None, python: str | None = None) -> Path:
    path = shim_path(home)
    if path.exists() and SHIM_MARKER not in path.read_text(encoding="utf-8", errors="replace"):
        raise FileExistsError(f"{path} exists and was not created by ccbelt; not overwriting it")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_shim(python or sys.executable), encoding="utf-8")
    path.chmod(0o755)
    return path


def shim_installed(home: Path | None = None) -> bool:
    path = shim_path(home)
    return path.exists() and SHIM_MARKER in path.read_text(encoding="utf-8", errors="replace")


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


def start_toolbelt() -> bool:
    """Ask a running iTerm2 to run the AutoLaunch script now (it registers the Toolbelt view)."""
    for proc in psutil.process_iter(["cmdline"]):
        cmdline = proc.info.get("cmdline") or []
        if "ccbelt" in cmdline and "toolbelt" in cmdline:
            with contextlib.suppress(psutil.Error):
                proc.terminate()
    result = subprocess.run(
        ["/usr/bin/osascript", "-e", 'tell application "iTerm2" to launch API script named "ccbelt.py"'],
        capture_output=True,
        check=False,
        timeout=30,
    )
    if result.returncode != 0:
        logger.debug("osascript failed: %s", result.stderr.decode(errors="replace"))
    return result.returncode == 0


def _name(proc: psutil.Process) -> str:
    name = proc.info.get("name")
    return name if isinstance(name, str) else ""


# Uninstall


def uninstall(config: Config, home: Path | None = None, purge: bool = False) -> list[str]:
    removed: list[str] = []
    app = app_path(home)
    if app.exists():
        if is_our_app(app):
            unregister_login_item(home)
            quit_app()
            shutil.rmtree(app)
            removed.append(str(app))
        else:
            logger.warning("%s was not created by ccbelt; leaving it alone", app)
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


# Doctor


@dataclass(frozen=True, slots=True)
class Check:
    ok: bool
    label: str
    detail: str = ""
    hint: str = ""


def doctor(config: Config, home: Path | None = None) -> list[Check]:
    checks = [_check_app(home), _check_app_running(), check_server(config, "Open ccbelt from ~/Applications.")]
    checks.append(Check(True, "Terminals", ", ".join(_terminals()) or "none found"))
    if shim_installed(home):
        checks += [_check_iterm_version(), _check_api_enabled(), _check_shim(home)]
    checks += root_checks(config)
    checks.append(check_claude_on_path())
    return checks


def _check_app(home: Path | None) -> Check:
    app = app_path(home)
    if not is_our_app(app):
        return Check(False, "ccbelt.app", "missing", "Run `ccbelt install`.")
    python = app_python(home)
    if not python or not os.access(python, os.X_OK):
        return Check(False, "ccbelt.app", f"points at a missing Python: {python}", "Run `ccbelt install` again.")
    if os.path.realpath(python) != os.path.realpath(sys.executable):
        return Check(
            False, "ccbelt.app", f"runs another ccbelt ({python})", "Run `ccbelt install` from the ccbelt you use."
        )
    return Check(True, "ccbelt.app", str(app))


def _check_app_running() -> Check:
    ok = bool(app_processes())
    return Check(
        ok, "ccbelt.app running", "" if ok else "not running", "" if ok else "Open ccbelt from ~/Applications."
    )


def _terminals() -> list[str]:
    from ccbelt.macos.bridge import APPS, _bundle_exists

    return [app.label for app in APPS.values() if _bundle_exists(app)]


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
    ok = api_enabled()
    hint = "" if ok else "The Toolbelt view needs iTerm2 > Settings > General > Magic > Enable Python API."
    return Check(ok, "iTerm2 Python API enabled", "" if ok else "disabled", hint)


def _check_shim(home: Path | None) -> Check:
    path = shim_path(home)
    text = path.read_text(encoding="utf-8", errors="replace")
    assignments = [line.split("=", 1)[1] for line in text.splitlines() if line.startswith("PYTHON =")]
    python = assignments[0].strip().strip("'\"") if assignments else ""
    if not python or not os.access(python, os.X_OK):
        return Check(False, "Toolbelt script", f"points at a missing Python: {python}", "Run `ccbelt install` again.")
    if '"toolbelt"' not in text:
        return Check(False, "Toolbelt script", "from an older ccbelt", "Run `ccbelt install` again.")
    return Check(True, "Toolbelt script", str(path))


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
    return Check(ok, "Panel server running", base if ok else "not responding", "" if ok else hint)


def _run(cmd: list[str], timeout: float = 5) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False).stdout  # noqa: S603
    except (OSError, subprocess.SubprocessError):
        return ""
