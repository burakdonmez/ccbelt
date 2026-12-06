# ccbelt: Claude Code sessions in the iTerm2 Toolbelt (macOS) or a GNOME top-bar menu with WezTerm (Linux)

> This file is the source of truth for every Claude Code session.
> Read it at the start of every session. Update it when anything significant changes.

---

## What This App Is

An open-source tool that lists every Claude Code session on the machine: in an iTerm2 Toolbelt
panel on macOS (View > Toolbelt > Claude Sessions), or in a GNOME Shell top-bar menu on Linux,
where WezTerm is the terminal. Clicking a session focuses the tab it is running in, or opens a new
tab in the current window, `cd`s to the session's original folder and runs
`claude --resume <id>`. A session is never opened twice. The list refreshes itself.

For people who run many Claude Code sessions in iTerm2 or WezTerm, possibly across several Claude config
dirs (profiles, e.g. work and personal). Claude Code only. Everything is local: transcripts are
read, never modified or sent anywhere.

Features: date-grouped list, sort, open/focus, live refresh, full-text search, filters (running /
favorites / expiring / project), favorites, rename (ccbelt only), working pulse, transcript expiry
warnings, estimated cost per session, named profiles with per-row badges, a new-session form
(folder + profile), detail view with a local summary, keyboard navigation. Many features and
format findings come from ChatBrain (github.com/Yusuf-EROGLU/ChatBrain, MIT), a Swift menu bar
app over the same records.

Out of scope (decided 2026-12-01): AI summaries via the Anthropic API, archived sessions recovered
from `history.jsonl`, moving a project folder, Turkish-specific search folding, forking,
workspace restore, terminals other than iTerm2 (macOS) and WezTerm (Linux). On Linux,
phase 1 of the extension skips rename, the detail view and a global hotkey (see Up Next).

---

## Tech Stack

| Layer | Choice | Reason |
|---|---|---|
| Language | Python >= 3.11 | The official `iterm2` package is Python |
| iTerm2 integration (macOS) | `iterm2` (PyPI), macOS-only dependency | Toolbelt web view tool, tabs, sessions, monitors |
| WezTerm integration (Linux) | `wezterm cli` subprocess (`--no-auto-start`) | Lists panes with `tty_name`, spawns, types, switches tabs |
| GNOME panel (Linux) | GNOME Shell extension (GJS, ESM, Soup 3), shell 50+ | GNOME has no Toolbelt; only the Shell can raise windows on Wayland |
| Linux runtime | systemd user service (`graphical-session.target`) | Starts with the session; WezTerm may come and go |
| Web server | `aiohttp`, bound to 127.0.0.1 | Async, same event loop as `iterm2`; serves panel + SSE |
| Frontend | Plain HTML/CSS/JS, no build step | Easy for contributors to hack on |
| Cache | SQLite (stdlib), FTS5 | Incremental index + full-text search, rebuildable |
| Process info | `psutil` | Kernel lookup of a pid's TTY and start time; no `ps` subprocess |
| macOS runtime | iTerm2 AutoLaunch shim that `exec`s our venv's Python | Inherits iTerm2's auth cookie, starts/stops with iTerm2, own deps |
| Packaging | `uv tool install` / `pipx` from GitHub (PyPI later) | Isolated venv per tool |
| Lint / types / tests | ruff, mypy --strict, pytest (+ pytest-asyncio) | |
| CI | GitHub Actions: macOS + Ubuntu, Python 3.11 to 3.13; `gjs` job for the extension's helpers | |

---

## Core Principles

1. **Never trust the transcript schema.** Claude Code's JSONL format is undocumented and changes
   between versions. The parser ignores unknown record types, defaults missing fields and never
   crashes on a bad line.
2. **Read-only on Claude's data.** Never write to `projects/`, `sessions/` or any `settings.json`.
   ccbelt's own state lives in `~/Library/Application Support/ccbelt/` (macOS) or
   `~/.local/state/ccbelt/` (Linux), 0700, files 0600.
3. **The local server is sensitive.** It can type into the user's terminal: 127.0.0.1 only, random
   port, per-launch token on every request, Host header check, JSON-only POSTs, strict CSP. The
   frontend sends only ids, folders and profile keys; every value is validated server-side and
   every shell argument is `shlex.quote`d.
4. **Fail safe on live state.** If running sessions can't be determined, keep the last known state
   and refuse to open anything, rather than risk two processes writing one transcript.
5. **Only the bridges touch a terminal.** `iterm/bridge.py` is the only `iterm2` importer and
   `wezterm/bridge.py` the only caller of `wezterm cli`; both implement `terminal.Terminal`.
   Everything else is testable without a terminal. `iterm2` is imported lazily, so Linux never
   needs it.
6. **Measure, don't guess.** Format rules come from real transcripts; prices from a dated source.

---

## Data Model / Config

### Config roots (profiles)
Claude stores data under a config root: `~/.claude` by default, or `$CLAUDE_CONFIG_DIR`. A machine
can have several. Roots are auto-detected (`~/.claude`, `$CLAUDE_CONFIG_DIR`, any `~/.claude-*`
with a `projects/` dir), adjustable with `include_roots` / `exclude_roots` in `config.toml`. Each
root is a profile; `[profile_names]` in `config.toml` names them, otherwise `.claude` -> Default
and `.claude-<name>` -> <Name>. Resuming a session from a non-default root runs
`CLAUDE_CONFIG_DIR=<root> claude --resume <id>`.

### On-disk layout per root (observed with Claude Code 2.1.3xx)
- `projects/<encoded-cwd>/<sessionId>.jsonl`: transcript. The folder encoding is lossy (`/` and
  `.` become `-`); never decode it, read `cwd` from records.
- `projects/<encoded>/<sessionId>/subagents/*.jsonl`: subagent transcripts, all `isSidechain`.
  Their token usage is added to the parent session; they are never listed as sessions.
- `projects/<encoded>/<sessionId>/custom-title.json`: `{"customTitle": "..."}` from `/rename`.
- `sessions/<pid>.json`: Claude's live process registry: `pid`, `sessionId`, `kind`
  (`interactive` | `bg`), `status` (`idle` | `busy` | `waiting`), `procStart` (macOS: UTC date in
  `ps -o lstart` format; Linux: clock ticks, field 22 of `/proc/<pid>/stat`).
- `settings.json`: `cleanupPeriodDays` (transcript retention; default 30, 0 = never delete).

### Transcript records used
- `user`: prompts (filtered by `promptSource`, `origin.kind`, `isMeta`, `toolUseResult`, prefixes).
- `assistant`: replies, `message.id` (one reply spans several records), `message.usage`,
  `message.model`.
- `system/away_summary`: Claude's own end-of-turn recap.
- `custom-title`, `ai-title`: titles, no timestamp, re-appended over time.

### SessionInfo (derived)
| Field | Source |
|---|---|
| session_id | file stem (never the `session_id` field, which can hold a previous id) |
| root | config root the file lives under |
| cwd | `cwd` of the first message (launch folder; cwd can change later) |
| git_branch | latest `gitBranch`; `HEAD` means no branch |
| name | custom title > latest ai-title > first real prompt |
| last_active / started_at | max / min message timestamp (lines are not in time order) |
| message_count | real prompts + distinct replies |
| usage, subagent_usage | token buckets `model\|fast\|long` -> [input, cache 5m, cache 1h, read, output] |
| hidden | no real prompt |

### Open-tab detection
`sessions/<pid>.json` -> pid -> controlling TTY (Linux: `/proc/<pid>/stat` read fresh; else psutil; start time verified against `procStart`)
-> terminal tab with the same tty (iTerm2's `tty` variable, or `tty_name` from
`wezterm cli list`). Live sessions whose TTY is not in the terminal (other terminals, `bg` jobs,
tmux) are "running elsewhere" and are not resumed. Exception: a headless Remote Control child
(`entrypoint: "sdk-cli"`, a session started from the Claude app) is taken over on click when idle:
stopped with SIGTERM, then resumed in a tab.

### ccbelt's own files (`~/Library/Application Support/ccbelt/`; Linux: `~/.local/state/ccbelt/`, config in `~/.config/ccbelt/config.toml`)
`index.sqlite3` (rebuildable cache incl. prompt/reply text for search), `userdata.sqlite3`
(favorites, names; never reset), `config.toml` (user settings), `ccbelt.log`, `panel.url`
(running panel URL with token, for `doctor` and browser debugging).

---

## Folder Structure

```
src/ccbelt/
  config.py          roots, profiles, state dir, config.toml
  model.py           dataclasses shared across modules
  indexer/parser.py  pure incremental JSONL reducer
  indexer/store.py   SQLite cache + FTS5 search
  indexer/scanner.py walks roots (incl. subagents), incremental re-parse
  live/registry.py   Claude's sessions/<pid>.json + pid -> tty
  terminal.py        the Terminal protocol both bridges implement
  iterm/bridge.py    the only iterm2 importer
  wezterm/bridge.py  the only wezterm cli caller
  service.py         joins index + live + terminal + user data; actions
  userdata.py        favorites + custom names
  retention.py       cleanupPeriodDays -> transcript expiry
  summary.py         local summary: recap > last reply > prompts
  projects.py        unique project labels (a/Core vs b/Core)
  pricing.py         API price table + token buckets -> estimated cost
  web/server.py      aiohttp app, token middleware, SSE
  web/static/        index.html, app.css, app.js
  watcher.py         polling + iTerm2 monitors -> change events
  app.py             wiring; serve (iTerm2 / WezTerm by platform) and serve --preview
  install.py         macOS: AutoLaunch shim, API pref, start/stop; doctor checks shared with Linux
  install_linux.py   Linux: systemd user unit, extension copy + enable, doctor
  gnome/extension/   GNOME Shell extension: extension.js (menu), api.js (HTTP), lib.js (pure)
  cli.py             install | restart | uninstall | doctor | serve | index
tests/               pytest classes, synthetic transcripts only
tests/gnome/         gjs tests for lib.js; headless.sh + devtools.js drive a headless Shell
```

---

## Decisions Log

- 2026-11-18: No Claude Code hooks. Claude's own `sessions/<pid>.json` registry joined to iTerm2
  by TTY detects open tabs with zero settings.json edits and no stale state. Hooks
  (`SessionStart`/`SessionEnd` with `CLAUDE_PID` + `ITERM_SESSION_ID`) are the fallback
  LiveSource if the registry ever disappears.
- 2026-11-18: Multi-root support from day one (`~/.claude-*` auto-detect + config).
- 2026-11-18: Row name = custom title > ai-title > first prompt.
- 2026-11-18: Runtime = AutoLaunch basic script that `os.execv`s our venv Python, keeping iTerm2's
  injected `ITERM2_COOKIE`/`ITERM2_KEY`. launchd rejected: it needs AppleScript cookie requests
  with a permission prompt and retry loops while iTerm2 is closed.
- 2026-11-18: Incremental indexing by byte offset (files are append-only in practice). A 64-byte
  anchor before the offset detects in-place rewrites; inode change or shrink -> full reparse.
- 2026-11-18: Name `ccbelt` (avoid "Claude" in the name for trademark reasons).
- 2026-11-18: Tests are written after features are done (owner's preference).
- 2026-12-01: Bug from real use: `ps` timed out (5 s, likely during wake from sleep), every
  session briefly looked closed and a click could have opened a duplicate. Replaced `ps` with
  psutil (a few ms) and made a failed live read keep the last known state; opening is refused
  while the live state is unknown.
- 2026-12-01: `procStart` is written in UTC with C-locale formatting; local time is also accepted
  (as in ChatBrain). Records without it are kept, not dropped.
- 2026-12-01: Real-prompt filter follows ChatBrain: reject non-human `promptSource` /
  `origin.kind`, strip `<system-reminder>` blocks before prefix checks, narrow slash-command
  regex. Deviation: `promptSource: "queued"` is accepted (typed while Claude was busy).
- 2026-12-01: Timestamps are not monotonic within a file; started/last active are min/max.
- 2026-12-01: Summary = `system/away_summary` recap > last reply's leading lines > prompts.
  Claude appends "(turn off recaps in /config)" to recaps; stripped.
- 2026-12-01: Search = SQLite FTS5 (`unicode61 remove_diacritics 2`) over every prompt and reply,
  unioned with an in-memory match on names/project/branch so a fresh rename is findable. The
  cache therefore stores prompt/reply text; the README says so.
- 2026-12-01: Favorites and names live in `userdata.sqlite3`, separate from the rebuildable cache,
  never under a Claude config dir (Claude re-appends its own title every turn anyway).
- 2026-12-01: Expiry = file mtime + `cleanupPeriodDays` (per root, default 30, 0 = off); warn at
  7 days. Live sessions never show as expiring.
- 2026-12-01: Rename was too hidden in the detail view (owner feedback). Rows have a ✎ button
  (same size as ☆) that edits inline. A renamed row shows ccbelt's name on top and Claude's own
  name ("Claude: …") small underneath, so the name `/resume` shows is never lost. One shared
  editor serves row and detail: pre-filled, Enter or blur saves, Esc cancels, empty restores;
  list renders are held while it is open.
- 2026-12-01: Cost per session (owner request). Source = `message.usage`, counted once per reply
  id (every record of a reply repeats it), plus subagent transcripts (all `isSidechain`, so usage
  is counted before the sidechain check). Claude's own `cost-state` record was rejected: it covers
  only the last run (roughly half the summed total on one measured session) and forked sessions
  inherit the parent's total. Rows show API-equivalent cost (owner's choice over raw tokens: cache
  reads dominate raw totals but cost 10% or less of input). Parser stores token buckets; prices
  are applied at display time from `pricing.py` (list prices as of 2026-11-03), so a price update
  needs no re-index. Unknown models are reported as unpriced, never guessed.
- 2026-12-01: The project-only "New chat" button was too hidden and silently picked the profile.
  Replaced by a + button / `n` opening a form: folder (known projects by recency, or any existing
  absolute/~ path) and profile (preselected to the one last used in that folder). Profiles get
  display names from `[profile_names]` in config.toml. Every row shows a profile badge (owner's
  choice), colored by profile order.
- 2026-12-01: `ccbelt serve --preview` runs the panel without iTerm2 on a throwaway temp cache, so
  UI work and headless-Chrome screenshots never touch the running instance's files.
- 2026-12-01: iTerm2 3.7 provisions its own Python for scripts with uv (in its support folder);
  older versions prompt to download a runtime. The shim only needs the standard library, so
  either works; no separate runtime step is required.
- 2026-12-01: `ccbelt install` does the whole setup: writes the shim, offers to enable the Python
  API (`defaults write`, effective after an iTerm2 restart), and if iTerm2 is running starts the
  panel immediately via `osascript ... launch API script named "ccbelt.py"` (restarting any running
  instance, so it doubles as the post-upgrade step). `ccbelt restart` and `uninstall` stop/start
  the running server via psutil.
- 2026-12-01: Multi-word search matched only when all words were in the same message (found by
  the tests). Now each word is matched per session and the results intersected.
- 2026-12-01: Filter chips got text labels (owner feedback: the hourglass alone was unclear).
- 2026-12-01: Published at github.com/burakdonmez/ccbelt (public). Install from GitHub with uv or
  pipx for now; PyPI later.
- 2026-12-01: A session started with a skill (`/code-review 4635 ...`) was hidden: the slash
  filter rejected its only prompt, so it counted zero prompts. Built-in commands are recorded in
  `<command-name>` tags; raw `/name args` text is a skill invocation with a request, so only a bare
  `/name` is rejected now, and a session is hidden only with no prompts and no replies. Parser
  semantic changes need a SCHEMA_VERSION bump so caches reparse.
- 2026-12-01: README screenshots come from `serve --preview` with HOME pointed at a demo home and
  `CLAUDE_CONFIG_DIR` unset (it leaks a real profile in otherwise). The iTerm2 shot is the real
  panel rendered into a drawn iTerm2 window, not a capture of the user's screen.
- 2026-12-03: Linux port (owner on Bazzite / GNOME 51 / Wayland). Terminal = WezTerm, chosen over
  Ghostty and Ptyxis because only WezTerm can list tabs with their tty and switch to one from
  outside (`wezterm cli list`, `activate-pane`). Ghostty on Linux can only open tabs (no list or
  focus API, scripting still under discussion); Ptyxis exposes only GApplication actions. Owner's
  call: revisit Ghostty if it gains a scripting API.
- 2026-12-03: Linux panel = GNOME Shell extension (top-bar menu), not a separate window: GNOME on
  Wayland ignores focus requests from other apps, so WezTerm can switch its tab but not come to
  the front; the Shell can (`Main.activateWindow`). The backend returns a window hint (WezTerm's
  wm_class, GUI pids, window title) and the extension raises the match. For a just-opened tab
  the title is omitted (it updates a moment later); the most recent WezTerm window is right.
- 2026-12-03: The extension polls `GET /api/sessions` (2 s open, 10 s closed) instead of SSE:
  simpler and sturdier in GJS. It reads URL + token from `panel.url` and reloads them once when
  a request fails (the service restarted with a new port).
- 2026-12-03: WezTerm details: `send-text --no-paste` (a bracketed paste would sit in the prompt);
  every CLI call uses `--no-auto-start` (otherwise it may start a mux server); when no GUI runs,
  ccbelt starts `wezterm start` via `systemd-run --user --scope` so it lives outside ccbelt's
  unit and survives `ccbelt restart`. `wezterm cli list` costs about 40 ms through the AppImage.
- 2026-12-03: Use the WezTerm nightly AppImage, not the Flatpak (sandbox hides ttys and the CLI)
  and not the 2024 stable (maintainer recommends nightlies; WezTerm was paused, then resumed in
  mid-2026).
- 2026-12-03: "Copy resume command" moved to the client on Linux: `/api/copy` returns the command
  and `copied: false`, and the extension uses St.Clipboard. macOS keeps server-side `pbcopy`
  (Safari's clipboard API needs a user gesture that an awaited fetch loses).
- 2026-12-03: GNOME loads a newly installed extension only at log-in on Wayland, and
  `gnome-extensions enable` fails for an extension the Shell hasn't seen; `ccbelt install` then
  appends it to `org.gnome.shell enabled-extensions` directly.
- 2026-12-03: Fedora Atomic records cwd as `/var/home/<user>` while `$HOME` is `/home/<user>`;
  the extension's `tildify` replaces either, prefix-only (a naive replace produced `/var~/...`).
- 2026-12-03: `~` in config.toml now expands against the `home` passed to `load_config`, not
  `$HOME` (found by the new Linux config test).
- 2026-12-03: The bridge finds the GUI itself (`find_gui_socket`: newest `gui-sock-<pid>` in
  `$XDG_RUNTIME_DIR/wezterm` whose pid is a live `wezterm-gui`) and passes it as
  `WEZTERM_UNIX_SOCKET`. Left alone, `wezterm cli` follows a display-named symlink; the service
  has WAYLAND_DISPLAY, so it took `wayland-wayland-0-...` while the GUI ran under XWayland, and
  that link pointed at a GUI that had quit. Every click then "cold-started" and timed out.
- 2026-12-03: WezTerm's native Wayland window can't be dragged on GNOME 51 (only Super+drag works),
  with its own title bar or with INTEGRATED_BUTTONS. Owner runs `enable_wayland = false` in
  `~/.config/wezterm/wezterm.lua`; under XWayland, GNOME draws and drags the title bar.
- 2026-12-03: Extension testing without logging out: `tests/gnome/headless.sh` runs
  `gnome-shell --headless` on a private D-Bus with `GSETTINGS_BACKEND=memory`, and a test-only
  `devtools.js` (loaded only when `CCBELT_DEVTOOLS` is set, never installed) opens the menu and
  screenshots it with `Shell.Screenshot`. The Wayland socket path must stay under 108 bytes, so
  the harness keeps the real `XDG_RUNTIME_DIR`. No mutter-devkit on Bazzite.
- 2026-12-04: Bug (Linux): after a reboot, clicking a running session did nothing ("running elsewhere") for
  every WezTerm tab opened after ccbelt started. psutil's `Process.terminal()` maps device numbers through a
  `/dev/tty*` + `/dev/pts/*` scan that it memoizes on first use (`_psposix.get_terminal_map`), so ptys created
  later read as no terminal. The service starts at boot, before WezTerm, so only `/dev/pts/0` was known.
  Fix: `live/registry._pts_tty` reads `tty_nr` from `/proc/<pid>/stat` on every refresh and maps Unix98 pty
  majors 136-143 to `/dev/pts/<n>`; psutil stays the fallback (macOS, non-pty terminals). Before a reboot it
  had worked by luck: ccbelt had been restarted after the tabs were open. Also seen: `wezterm cli` calls that
  hit the 5 s timeout leave the AppImage's FUSE process behind (`fuse_dev_do_read`, reparented to systemd).
- 2026-12-04: Take over sessions started from the Claude app (owner's choice over "explain only" and "ask each
  time"). Such a session runs as a terminal-less child of `claude remote-control` (`--print --sdk-url`,
  registry `entrypoint: "sdk-cli"`), so there is no tab to focus, and resuming it while that copy runs would put
  two processes on one conversation. On click, if every live copy is headless and none is `busy`, ccbelt sends
  SIGTERM, waits up to 10 s, re-reads the registry, and only then resumes it in a tab; with
  `remoteControlAtStartup` on, the tab session shows up in the app again. Busy -> "still working" message;
  any other "elsewhere" process is still refused. Checked first that `claude remote-control` does not respawn
  a child stopped this way (its count drops and the registry entry goes away).

---

## Build Status

Run mode: straight through (macOS menu bar plan, approved 2026-12-06; phase 5 needs the Mac and the owner)

### Done
- [x] Investigation (session format, iTerm2 API, hooks) and plan
- [x] Indexer (incremental, anchored), live registry (psutil), iTerm2 bridge, service, server, SSE
- [x] Panel: date groups, sort, search, filters, favorites, rename, working pulse, expiry,
      cost, profiles, new-session form, detail view, keyboard navigation, light/dark
- [x] CLI: install / restart / uninstall / doctor / serve (+ --preview) / index
- [x] Test suite (144 pytest + gjs tests, synthetic data, no terminal or network), ruff, mypy --strict, CI
- [x] README screenshots from demo data (panel close-up and panel inside iTerm2)
- [x] Linux: WezTerm bridge, XDG paths, Linux procStart, systemd user service, GNOME Shell
      extension (search, filters, project/sort, date groups, star, copy, new session, window
      raise), install / restart / uninstall / doctor, gjs + headless-Shell tests, CI on Ubuntu

### Up Next
- [ ] macOS menu bar app (plan approved 2026-12-06, branch `macos-menubar`):
  - [ ] Phase 1: AppleScript bridge for iTerm2 + Terminal.app, terminal setting, `serve --menubar`,
        register-only Toolbelt shim
  - [ ] Phase 2: SwiftUI app core (backend supervisor, API + SSE client, list, filters, search, open)
  - [ ] Phase 3: SwiftUI rename, detail, new session, keyboard, terminal chooser, settings
  - [ ] Phase 4: install / restart / uninstall / doctor, Swift build in CI, README, 0.3.0
  - [ ] Phase 5: verify on the Mac with the owner
- [ ] Verify in iTerm2: closing a tab clears the dot; `/clear` moves the dot to the new session
- [ ] Check whether the Toolbelt entry disappears when the script dies
- [ ] Publish to PyPI so `uv tool install ccbelt` works
- [ ] Linux: verify on the real desktop after log-in (window raise, new session, cold start via the menu)
- [ ] Linux phase 2: rename, detail view (recap, prompts, token breakdown), global hotkey
- [ ] Show `waiting` (Claude needs input) as its own state in both UIs
- [ ] Linux screenshot for the README from demo data
- [ ] Re-verify on macOS after the terminal-neutral refactor (iTerm2 open/focus, copy)
- [ ] Linux: `wezterm cli` timeouts leave orphaned AppImage FUSE processes; kill the process group (or call the
      extracted binary) so nothing leaks
