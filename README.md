# ccbelt

All your Claude Code sessions in one list: an iTerm2 side panel on macOS, or a GNOME top-bar
menu with WezTerm on Linux. Click one to jump to the tab it's running in, or resume it in a new
tab if it isn't open. A session is never opened twice.

<img src="docs/screenshot-iterm.png" alt="An iTerm2 window with a Claude Code session in the
main pane and the ccbelt panel in the Toolbelt on the right, listing sessions grouped by day.">

## What it does

<img src="docs/screenshot.png" width="300" align="right" alt="The ccbelt panel close up: a search
box, filter chips, and sessions with a profile badge, project, time, estimated cost, git branch
and message count.">

- **Every session in one list**, across all your projects and all your Claude profiles
  (`~/.claude`, `~/.claude-personal`, ...), grouped by Today / Yesterday / This week / month.
- **Open or jump:** click a session to focus its iTerm2 tab, or resume it in a new tab in the
  right folder with the right profile. A green dot means it's open in iTerm2; it pulses while
  Claude is working.
- **Search** every prompt and reply in every session, not just titles.
- **Filters:** Running, Favorites, Expiring (Claude Code deletes a transcript 30 days after
  its last use; resuming it resets the clock), and per project.
- **New session:** the **+** button (or `n`) starts a fresh `claude` in any folder, under the
  profile you pick.
- **Rename and star** sessions. Names live in ccbelt only; Claude Code's own name stays visible
  underneath.
- **Estimated cost** per session, project and list, from the token usage Claude Code records
  (including subagents), at API list prices. On a Pro/Max plan this shows how much a session
  used, not money you paid.
- **Details** (⋯): Claude's own recap of the session, every prompt with its time, and a
  per-model token breakdown.
- **Keyboard:** `/` search, `n` new session, ↑/↓ select, Return open, → details, Esc back.

## Requirements

- [Claude Code](https://code.claude.com)
- [uv](https://docs.astral.sh/uv/) (recommended) or pipx with Python 3.11+
- **macOS:** [iTerm2](https://iterm2.com) 3.4 or newer (developed on 3.7)
- **Linux:** GNOME Shell 50 or newer and [WezTerm](https://wezterm.org) (developed on Fedora
  Silverblue / Bazzite with GNOME 51 on Wayland)

## Install on macOS (iTerm2)

```sh
# 1. If you don't have uv yet (or: brew install uv)
curl -LsSf https://astral.sh/uv/install.sh | sh

# 2. Install ccbelt
uv tool install git+https://github.com/burakdonmez/ccbelt

# 3. Set it up in iTerm2
ccbelt install
```

Then open the panel: **View > Toolbelt > Show Toolbelt**, and tick **Claude Sessions** under
**View > Toolbelt**.

`ccbelt install` does three things:

1. Adds one small script to `~/Library/Application Support/iTerm2/Scripts/AutoLaunch/`, so
   iTerm2 starts ccbelt every time it opens.
2. If iTerm2's Python API is off, asks to turn it on (the same switch as iTerm2 > Settings >
   General > Magic > Enable Python API). iTerm2 needs a restart after that.
3. If iTerm2 is running, starts ccbelt right away.

The first time, iTerm2 may take a moment to set up the Python it uses for scripts, and macOS
may ask whether your terminal may control iTerm2 (that's how `ccbelt install` starts the panel
without a restart). Both are one-time.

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
ccbelt install   # Linux: also refreshes the extension; on macOS `ccbelt restart` is enough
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

- `ccbelt doctor` checks everything ccbelt needs: iTerm2, its Python API and the AutoLaunch
  script on macOS; WezTerm, the service and the extension on Linux; your Claude folders; and
  whether the panel server answers.
- Panel blank or showing an error after an update: untick and re-tick **Claude Sessions** in
  **View > Toolbelt**.
- Logs on macOS: `~/Library/Application Support/ccbelt/ccbelt.log`, or iTerm2 > Scripts >
  Manage > Console.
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
  ccbelt maps each one to its terminal device and matches that to the terminal's tabs (iTerm2's
  `tty` variable, or `tty_name` from `wezterm cli list`). No Claude Code hooks or settings
  changes are needed.
- **Opening:** a new tab types `cd <folder> && claude --resume <id>` into your normal shell, so
  your PATH and environment load as usual. Sessions from another profile get
  `CLAUDE_CONFIG_DIR=...` in front.
- **Panel:** on macOS, a small local web page that iTerm2 shows in its Toolbelt, served by
  ccbelt on `127.0.0.1`. On Linux, a GNOME Shell extension that reads the same local API and
  raises WezTerm's window (on Wayland, only the Shell may bring another app's window forward).

## Privacy and security

- Everything stays on your Mac. ccbelt makes no network requests.
- Claude Code's files are only read, never modified.
- ccbelt's cache (`~/Library/Application Support/ccbelt/`, owner-only) holds the text of your
  prompts and Claude's replies, because that's what search runs on. You can delete it any time;
  it's rebuilt from the transcripts. Your favorites and names are kept next to it.
- The panel's server listens only on `127.0.0.1`, on a random port, and every request needs a
  random per-launch token. The page can't send commands, only session ids, folders and profile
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
uv run pytest                  # tests use synthetic data; no iTerm2 needed
uv run ruff check && uv run ruff format --check && uv run mypy src
uv run ccbelt serve --preview  # the panel in a browser, without a terminal (prints its URL)
uv run ccbelt index --dump     # what the indexer sees on your machine
gjs -m tests/gnome/test_lib.js # the GNOME extension's list logic
tests/gnome/headless.sh OUT    # load the extension in a headless GNOME Shell, screenshot its menu
```

To run your checkout for real: `uv tool install --editable .` then `ccbelt install` (on Linux,
run `ccbelt install` again after changing the extension, since it is copied). The iTerm2 panel is
plain HTML/CSS/JS in `src/ccbelt/web/static/`; the GNOME extension is in
`src/ccbelt/gnome/extension/`. Neither has a build step.

## License

MIT
