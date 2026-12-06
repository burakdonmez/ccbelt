# ccbelt

All your Claude Code sessions in one list: a menu bar app on macOS that works with Terminal or
iTerm2, or a GNOME top-bar menu with WezTerm on Linux. Click one to jump to the tab it's running
in, or resume it in a new tab if it isn't open. A session is never opened twice.

<img src="docs/screenshot-iterm.png" alt="An iTerm2 window with a Claude Code session in the
main pane and the ccbelt panel in the Toolbelt on the right, listing sessions grouped by day.">

## What it does

<img src="docs/screenshot.png" width="300" align="right" alt="The ccbelt panel close up: a search
box, filter chips, and sessions with a profile badge, project, time, estimated cost, git branch
and message count.">

- **Every session in one list**, across all your projects and all your Claude profiles
  (`~/.claude`, `~/.claude-personal`, ...), grouped by Today / Yesterday / This week / month.
- **Open or jump:** click a session to focus its terminal tab, or resume it in a new tab in the
  right folder with the right profile. A green dot means it's open in a tab; it pulses while
  Claude is working.
- **Search** every prompt and reply in every session, not just titles.
- **Filters:** Running, Favorites, Expiring (Claude Code deletes a transcript 30 days after
  its last use; resuming it resets the clock), and per project.
- **New session:** the **+** button starts a fresh `claude` in any folder, under the profile
  you pick.
- **Rename and star** sessions. Names live in ccbelt only; Claude Code's own name stays visible
  underneath.
- **Estimated cost** per session, project and list, from the token usage Claude Code records
  (including subagents), at API list prices. On a Pro/Max plan this shows how much a session
  used, not money you paid.
- **Details** (ⓘ): Claude's own recap of the session, every prompt with its time, and a
  per-model token breakdown.
- **Keyboard (Mac app):** type to search, ↑/↓ select, Return open, ⌘I details, ⌘R rename,
  ⌘D favorite, ⌘N new session, ⌘, settings, Esc back or clear.

## Requirements

- [Claude Code](https://code.claude.com)
- [uv](https://docs.astral.sh/uv/) (recommended) or pipx with Python 3.11+
- **macOS:** macOS 14 (Sonoma) or newer, Apple's Command Line Tools (`xcode-select --install`;
  ccbelt compiles its menu bar app on your Mac), and Terminal or [iTerm2](https://iterm2.com)
- **Linux:** GNOME Shell 50 or newer and [WezTerm](https://wezterm.org) (developed on Fedora
  Silverblue / Bazzite with GNOME 51 on Wayland)

## Install on macOS

```sh
# 1. If you don't have uv yet (or: brew install uv)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Install ccbelt
uv tool install git+https://github.com/burakdonmez/ccbelt

# 3. Build and start the menu bar app
ccbelt install
```

`ccbelt install` compiles the menu bar app from its Swift source (the first build takes a minute
or two), puts it in `~/Applications/ccbelt.app` and starts it. A terminal icon appears in the menu
bar, with the number of open sessions next to it.

The first time you open it, it asks which terminal you use: **Terminal** or **iTerm2**. New
sessions open there; sessions already running in either terminal are found and focused wherever
they are. You can switch later in its Settings (the gear).

macOS asks a few things once:

- **"ccbelt wants to control Terminal / iTerm2"**: allow it. That's how ccbelt lists tabs,
  switches to them and opens new ones (AppleScript).
- **Accessibility** (Terminal only): Terminal has no "new tab" command for scripts, so ccbelt
  presses ⌘T for it, which needs this permission. Without it, sessions open in new windows
  instead. Settings has buttons for it.
- **Login items:** ccbelt adds itself so it starts when you log in. Turn that off in its Settings.

The app is signed on your Mac without an Apple developer account, so macOS treats each rebuild
(after `ccbelt install` on an upgrade) as a new app and asks for these permissions again.

**iTerm2 Toolbelt (optional).** If you have iTerm2, `ccbelt install` offers to show the same list
in iTerm2's side panel too (**View > Toolbelt > Claude Sessions**). That needs iTerm2's Python API
(Settings > General > Magic > Enable Python API), which install offers to turn on. The panel
shows what the menu bar app serves, so the app has to be running; the Toolbelt script starts it
if it isn't.

Using pipx instead of uv: `pipx install --python python3.12 git+https://github.com/burakdonmez/ccbelt`
(pipx's default Python on macOS can be too old).

## Install on Linux (GNOME + WezTerm)

ccbelt needs a terminal it can ask "which tabs are open, and on which tty?" and tell "switch to
that tab". On Linux, WezTerm can do both through `wezterm cli`. GNOME has no Toolbelt, so the
list lives in a GNOME Shell extension: a button in the top bar.

```sh
# 1. WezTerm. The nightly build is the one its maintainer recommends right now. Don't use the
#    Flatpak: its sandbox hides the tabs' ttys and the CLI from ccbelt.
mkdir -p ~/.local/bin
curl -L -o ~/.local/bin/wezterm \
  https://github.com/wezterm/wezterm/releases/download/nightly/WezTerm-nightly-Ubuntu26.04.AppImage
chmod +x ~/.local/bin/wezterm
# (A distro package or a build from wezterm.org works too, as long as `wezterm` is on PATH.)

# 2. ccbelt
uv tool install git+https://github.com/burakdonmez/ccbelt

# 3. Set it up
ccbelt install
```

`ccbelt install` copies the extension to `~/.local/share/gnome-shell/extensions/`, enables it,
and installs and starts a systemd user service (`~/.config/systemd/user/ccbelt.service`) that
runs the backend.

**Log out and back in once** after the first install: GNOME on Wayland only loads new
extensions at log-in. Then click the list icon in the top bar.

Clicking a session switches WezTerm to its tab and brings the window to the front. Sessions that
aren't open start in a new tab of your most recent WezTerm window. If WezTerm isn't running,
ccbelt starts it.

The AppImage has no menu entry of its own. To get WezTerm into GNOME's app grid, add a
`~/.local/share/applications/org.wezfurlong.wezterm.desktop` with
`Exec=/home/you/.local/bin/wezterm start --cwd .` and `StartupWMClass=org.wezfurlong.wezterm`.

## Update

```sh
uv tool upgrade ccbelt
ccbelt install   # rebuilds the Mac app / refreshes the GNOME extension, and restarts ccbelt
```

## Uninstall

```sh
ccbelt uninstall --purge   # stops ccbelt, removes what `install` added and ccbelt's cache
uv tool uninstall ccbelt
```

## Profiles

If you run Claude Code with more than one config dir (for example a work and a personal account
via `CLAUDE_CONFIG_DIR`), ccbelt finds them all: `~/.claude`, `$CLAUDE_CONFIG_DIR`, and any
`~/.claude-*` folder. Each row shows its profile, resuming always uses the right one, and the
new-session form lets you pick. To name them, create `config.toml` in
`~/Library/Application Support/ccbelt/` (macOS) or `~/.config/ccbelt/` (Linux):

```toml
[profile_names]
"~/.claude" = "Work"
"~/.claude-personal" = "Personal"

# Optional: extra config dirs to scan, or detected ones to skip
# include_roots = ["~/somewhere/.claude-client"]
# exclude_roots = []

# Linux, optional: where wezterm is, if not on PATH or in ~/.local/bin
# wezterm_path = "~/Applications/wezterm"
```

Then run `ccbelt restart`. Without names, `~/.claude` is "Default" and `~/.claude-<name>` is
"<Name>".

## Troubleshooting

- `ccbelt doctor` checks everything ccbelt needs: the app, its backend and (if you use it) the
  iTerm2 Toolbelt script on macOS; WezTerm, the service and the extension on Linux; your Claude
  folders; and whether the panel server answers.
- macOS, clicking a session does nothing or says ccbelt isn't allowed: open System Settings >
  Privacy & Security > Automation and allow ccbelt to control your terminal.
- macOS, sessions open in new Terminal windows instead of tabs: allow ccbelt under Privacy &
  Security > Accessibility (ccbelt's Settings has a button for it).
- iTerm2 Toolbelt blank or showing an error after an update: untick and re-tick **Claude
  Sessions** in **View > Toolbelt**.
- Logs on macOS: `~/Library/Application Support/ccbelt/ccbelt.log`; the Toolbelt script's in
  iTerm2 > Scripts > Manage > Console.
- Logs on Linux: `journalctl --user -u ccbelt` for the service, and
  `journalctl --user -b /usr/bin/gnome-shell | grep ccbelt` for the extension.
- Linux, the WezTerm window can't be dragged (only Super+drag moves it): WezTerm's own Wayland
  title bar doesn't work with GNOME. Put `config.enable_wayland = false` in
  `~/.config/wezterm/wezterm.lua` and restart WezTerm; GNOME then draws a normal title bar.
- Linux, no icon in the top bar: log out and back in once after the first install, then check
  `ccbelt doctor`.

## How it works

- **Sessions:** ccbelt reads Claude Code's transcripts (`<config dir>/projects/*/*.jsonl`). It
  parses them incrementally and caches the result in SQLite, so after the first scan only new
  lines are read.
- **Open tabs:** Claude Code keeps a list of its running processes in `<config dir>/sessions/`.
  ccbelt maps each one to its terminal device and matches that to the terminal's tabs (the `tty`
  that Terminal and iTerm2 report to AppleScript, or `tty_name` from `wezterm cli list`). No
  Claude Code hooks or settings changes are needed.
- **Opening:** a new tab types `cd <folder> && claude --resume <id>` into your normal shell, so
  your PATH and environment load as usual. Sessions from another profile get
  `CLAUDE_CONFIG_DIR=...` in front.
- **Panel:** a Python backend serves a small local API on `127.0.0.1`. On macOS, the SwiftUI
  menu bar app starts that backend as its child process and draws the list; the optional iTerm2
  Toolbelt view is a web page served by the same backend. On Linux, a GNOME Shell extension reads
  the same API and raises WezTerm's window (on Wayland, only the Shell may bring another app's
  window forward).

## Privacy and security

- Everything stays on your computer. ccbelt makes no network requests.
- Claude Code's files are only read, never modified.
- ccbelt's cache (`~/Library/Application Support/ccbelt/`, owner-only) holds the text of your
  prompts and Claude's replies, because that's what search runs on. You can delete it any time;
  it's rebuilt from the transcripts. Your favorites and names are kept next to it.
- The panel's server listens only on `127.0.0.1`, on a random port, and every request needs a
  random token (kept across restarts in an owner-only file, so the iTerm2 Toolbelt view keeps
  working). The page can't send commands, only session ids, folders and profile
  names, which ccbelt checks before quoting them into the shell.

## Credits

Many features, and several findings about Claude Code's undocumented transcript format, come
from [ChatBrain](https://github.com/Yusuf-EROGLU/ChatBrain) by Yusuf Eroglu (MIT), a macOS
menu bar app for the same records.

ccbelt is an independent project, not affiliated with Anthropic. Claude and Claude Code are
trademarks of Anthropic.

## Development

```sh
git clone https://github.com/burakdonmez/ccbelt && cd ccbelt
uv sync --group dev
uv run pytest                  # tests use synthetic data; no terminal needed
uv run ruff check && uv run ruff format --check && uv run mypy src
uv run ccbelt serve --preview  # the panel in a browser, without a terminal (prints its URL)
uv run ccbelt index --dump     # what the indexer sees on your machine
gjs -m tests/gnome/test_lib.js # the GNOME extension's list logic
tests/gnome/headless.sh OUT    # load the extension in a headless GNOME Shell, screenshot its menu
```

To run your checkout for real: `uv tool install --editable .` then `ccbelt install` (run it again
after changing the Swift app or the GNOME extension, since both are copied). The Mac app is a
Swift package in `src/ccbelt/macos/app/` (`swift build --package-path src/ccbelt/macos/app`, then
run `.build/debug/CCBelt` with `CCBELT_PYTHON` set to your venv's Python); the Toolbelt page is
plain HTML/CSS/JS in `src/ccbelt/web/static/`; the GNOME extension is in
`src/ccbelt/gnome/extension/`. `tests/macos_smoke.py` builds and launches the real app (CI runs it
on macOS).

## License

MIT
