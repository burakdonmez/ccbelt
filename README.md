# ccbelt

All your Claude Code sessions in an iTerm2 side panel. Click one to jump to the tab it's
running in, or resume it in a new tab if it isn't open. A session is never opened twice.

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

- macOS with [iTerm2](https://iterm2.com) 3.4 or newer (developed on 3.7)
- [Claude Code](https://code.claude.com)
- [uv](https://docs.astral.sh/uv/) (recommended) or pipx with Python 3.11+

## Install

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

## Update

```sh
uv tool upgrade ccbelt
ccbelt restart
```

## Uninstall

```sh
ccbelt uninstall --purge   # stops the panel, removes the AutoLaunch script and ccbelt's cache
uv tool uninstall ccbelt
```

## Profiles

If you run Claude Code with more than one config dir (for example a work and a personal account
via `CLAUDE_CONFIG_DIR`), ccbelt finds them all: `~/.claude`, `$CLAUDE_CONFIG_DIR`, and any
`~/.claude-*` folder. Each row shows its profile, resuming always uses the right one, and the
new-session form lets you pick. To name them, create
`~/Library/Application Support/ccbelt/config.toml`:

```toml
[profile_names]
"~/.claude" = "Work"
"~/.claude-personal" = "Personal"

# Optional: extra config dirs to scan, or detected ones to skip
# include_roots = ["~/somewhere/.claude-client"]
# exclude_roots = []
```

Then run `ccbelt restart`. Without names, `~/.claude` is "Default" and `~/.claude-<name>` is
"<Name>".

## Troubleshooting

- `ccbelt doctor` checks iTerm2, the Python API setting, the AutoLaunch script, your Claude
  folders, and whether the panel is running.
- Panel blank or showing an error after an update: untick and re-tick **Claude Sessions** in
  **View > Toolbelt**.
- Logs: `~/Library/Application Support/ccbelt/ccbelt.log`, or iTerm2 > Scripts > Manage >
  Console.

## How it works

- **Sessions:** ccbelt reads Claude Code's transcripts (`<config dir>/projects/*/*.jsonl`). It
  parses them incrementally and caches the result in SQLite, so after the first scan only new
  lines are read.
- **Open tabs:** Claude Code keeps a list of its running processes in `<config dir>/sessions/`.
  ccbelt maps each one to its terminal device and matches that to iTerm2's tabs. No Claude Code
  hooks or settings changes are needed.
- **Opening:** a new tab types `cd <folder> && claude --resume <id>` into your normal shell, so
  your PATH and environment load as usual. Sessions from another profile get
  `CLAUDE_CONFIG_DIR=...` in front.
- **Panel:** a small local web page that iTerm2 shows in its Toolbelt, served by ccbelt on
  `127.0.0.1`.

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
uv run ccbelt serve --preview  # the panel in a browser, without iTerm2 (prints its URL)
uv run ccbelt index --dump     # what the indexer sees on your machine
```

To run your checkout inside iTerm2: `uv tool install --editable .` then `ccbelt install`.
The panel frontend is plain HTML/CSS/JS in `src/ccbelt/web/static/`, with no build step.

## License

MIT
