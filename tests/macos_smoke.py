"""End-to-end check on a macOS CI runner: build ccbelt.app, launch it, talk to its backend, quit it.

Not collected by pytest (it builds and launches the real app). Run: `uv run python tests/macos_smoke.py`.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.request

import psutil

from ccbelt import install
from ccbelt.config import load_config


def wait_for(what: str, check: object, timeout: float = 30.0) -> object:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check() if callable(check) else None
        if result:
            return result
        time.sleep(0.3)
    raise SystemExit(f"timed out waiting for {what}")


def get(url: str, path: str) -> object:
    base, _, token = url.partition("/?t=")
    request = urllib.request.Request(f"{base}/{path}", headers={"X-Ccbelt-Token": token})  # noqa: S310
    with urllib.request.urlopen(request, timeout=5) as response:  # noqa: S310
        return json.load(response)


def main() -> None:
    config = load_config()
    assert install.have_build_tools(), "no Command Line Tools"
    started = time.monotonic()
    staged = install.build_app(config, log=print)
    print(f"built {staged} in {time.monotonic() - started:.0f}s")
    subprocess.run(["/usr/bin/codesign", "--verify", "--strict", str(staged)], check=True)  # noqa: S603
    assert (staged / "Contents" / "Resources" / install.PYTHON_RESOURCE).read_text().strip() == sys.executable

    config.url_path.unlink(missing_ok=True)
    binary = staged / "Contents" / "MacOS" / install.APP_EXECUTABLE
    app = subprocess.Popen([str(binary)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)  # noqa: S603
    try:
        url = str(wait_for("the backend's panel.url", lambda: config.url_path.exists() and config.url_path.read_text()))
        url = url.strip()
        snapshot = wait_for("a snapshot", lambda: get(url, "api/sessions"))
        assert isinstance(snapshot, dict) and "sessions" in snapshot, snapshot
        settings = get(url, "api/settings")
        print("settings:", settings)
        assert isinstance(settings, dict) and settings["terminal"] in ("iterm2", "terminal"), settings
        backends = install.running_servers()
        assert backends, "the app did not start a backend"
        assert all(p.ppid() == app.pid for p in backends), "the backend is not the app's child"
    finally:
        app.terminate()
        app.wait(timeout=10)
    # The backend notices its stdin closing and stops by itself.
    gone, alive = psutil.wait_procs(backends, timeout=10)
    assert not alive, f"backend outlived the app: {alive}"
    print(f"ok: app started the backend, API answered, backend stopped with the app ({len(gone)} process)")
    if app.stderr is not None:
        sys.stdout.write(app.stderr.read().decode(errors="replace")[-2000:])


if __name__ == "__main__":
    main()
