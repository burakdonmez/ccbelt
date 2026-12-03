#!/bin/bash
# Loads the extension into a throwaway headless GNOME Shell and screenshots its menu.
# Needs a running ccbelt service (it reads ~/.local/state/ccbelt/panel.url).
# Usage: tests/gnome/headless.sh OUT_DIR [SEARCH_QUERY]
# Settings use an in-memory backend and a private D-Bus session, so the real desktop is untouched.
set -euo pipefail

if [[ "${1:-}" == "--inner" ]]; then
    out="$2"
    gnome-shell --headless --wayland --no-x11 --virtual-monitor 1600x1000 \
        --wayland-display="ccbelt-test-$$" >"$out/shell.log" 2>&1 &
    shell_pid=$!
    for _ in $(seq 1 40); do gnome-extensions list >/dev/null 2>&1 && break; sleep 0.5; done
    gnome-extensions enable ccbelt@burakdonmez.github.io
    for _ in $(seq 1 60); do grep -q "ccbelt-devtools: done" "$out/shell.log" && break; sleep 0.5; done
    gnome-extensions info ccbelt@burakdonmez.github.io | grep -E "State" || true
    kill "$shell_pid" 2>/dev/null || true
    wait "$shell_pid" 2>/dev/null || true
    exit 0
fi

out="$(realpath "${1:?usage: headless.sh OUT_DIR [SEARCH_QUERY]}")"
here="$(cd "$(dirname "$0")" && pwd)"
data="$out/data"
ext="$data/gnome-shell/extensions/ccbelt@burakdonmez.github.io"
mkdir -p "$ext"
cp -r "$here/../../src/ccbelt/gnome/extension/." "$ext/"
cp "$here/devtools.js" "$ext/"

export XDG_DATA_HOME="$data" GSETTINGS_BACKEND=memory CCBELT_DEVTOOLS="$out" CCBELT_DEVTOOLS_SEARCH="${2:-}"
timeout 120 dbus-run-session -- "$0" --inner "$out" 2>/dev/null | grep -v '^dbus-daemon' || true
grep -E "ccbelt-devtools|JS ERROR|ccbelt@" "$out/shell.log" || true
