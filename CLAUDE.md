# ccbelt: Claude Code sessions in a macOS menu bar app (Terminal or iTerm2) or a GNOME top-bar menu with WezTerm (Linux)

> This file is the source of truth for every Claude Code session.
> Read it at the start of every session. Update it when anything significant changes.

---

## What This App Is

An open-source tool that lists every Claude Code session on the machine: in a SwiftUI menu bar
app on macOS that drives Terminal.app or iTerm2 from outside (the user picks one on first open;
an optional iTerm2 Toolbelt view shows the same list inside iTerm2), or in a GNOME Shell top-bar
menu on Linux, where WezTerm is the terminal. Clicking a session focuses the tab it is running in, or opens a new
tab in the current window, `cd`s to the session's original folder and runs
`claude --resume <id>`. A session is never opened twice. The list refreshes itself.

For people who run many Claude Code sessions in Terminal, iTerm2 or WezTerm, possibly across several Claude config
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
workspace restore, terminals other than Terminal.app / iTerm2 (macOS) and WezTerm (Linux). On Linux,
phase 1 of the extension skips rename, the detail view and a global hotkey (see Up Next).

---

## Tech Stack

| Layer | Choice | Reason |
|---|---|---|
| Language | Python >= 3.11 (backend), Swift 5.10 mode (Mac app) | One backend for every UI; SwiftUI for a native menu bar app |
| macOS UI | SwiftUI `MenuBarExtra(.window)`, macOS 14+, Swift package built by `ccbelt install` | Owner's choice (2026-12-06) over the web panel in a popover and an NSMenu |
| Terminal.app / iTerm2 control (macOS) | AppleScript via `/usr/bin/osascript`, values as `on run argv` arguments | Same approach for both terminals; works from outside iTerm2 without the Python API's cookie |
| iTerm2 Toolbelt (macOS, optional) | `iterm2` (PyPI), macOS-only dependency | Only registers the Toolbelt web view |
| WezTerm integration (Linux) | `wezterm cli` subprocess (`--no-auto-start`) | Lists panes with `tty_name`, spawns, types, switches tabs |
| GNOME panel (Linux) | GNOME Shell extension (GJS, ESM, Soup 3), shell 50+ | GNOME has no Toolbelt; only the Shell can raise windows on Wayland |
| Linux runtime | systemd user service (`graphical-session.target`) | Starts with the session; WezTerm may come and go |
| Web server | `aiohttp`, bound to 127.0.0.1 | Async; serves the API, SSE and the Toolbelt web panel |
| Frontend | Plain HTML/CSS/JS, no build step | Easy for contributors to hack on |
| Cache | SQLite (stdlib), FTS5 | Incremental index + full-text search, rebuildable |
| Process info | `psutil` | Kernel lookup of a pid's TTY and start time; no `ps` subprocess |
| macOS runtime | `~/Applications/ccbelt.app` (ad-hoc signed, login item via SMAppService) runs `ccbelt serve --menubar` as its child | macOS attributes the child's Automation/Accessibility use to the app; the backend dies with it (stdin EOF) |
| Packaging | `uv tool install` / `pipx` from GitHub (PyPI later) | Isolated venv per tool |
| Lint / types / tests | ruff, mypy --strict, pytest (+ pytest-asyncio) | |
| CI | GitHub Actions on every push: macOS + Ubuntu, Python 3.11 to 3.13 (AppleScripts compiled with `osacompile` against real Terminal/iTerm2); `gjs` job; `macos-app` job builds, launches and quits the real app (`tests/macos_smoke.py`) | |

---

## Core Principles

1. **Never trust the transcript schema.** Claude Code's JSONL format is undocumented and changes
   between versions. The parser ignores unknown record types, defaults missing fields and never
   crashes on a bad line.
2. **Read-only on Claude's data.** Never write to `projects/`, `sessions/` or any `settings.json`.
   ccbelt's own state lives in `~/Library/Application Support/ccbelt/` (macOS) or
   `~/.local/state/ccbelt/` (Linux), 0700, files 0600.
3. **The local server is sensitive.** It can type into the user's terminal: 127.0.0.1 only, random
   port, a random token on every request (macOS keeps port and token across restarts in the 0600
   `panel.url`), Host header check, JSON-only POSTs, strict CSP. The
   frontend sends only ids, folders and profile keys; every value is validated server-side and
   every shell argument is `shlex.quote`d.
4. **Fail safe on live state.** If running sessions can't be determined, keep the last known state
   and refuse to open anything, rather than risk two processes writing one transcript.
5. **Only the bridges touch a terminal.** `macos/bridge.py` is the only osascript caller and
   `wezterm/bridge.py` the only caller of `wezterm cli`; both implement `terminal.Terminal`.
   `iterm/toolbelt.py` is the only `iterm2` importer (Toolbelt registration only). Everything else
   is testable without a terminal. `iterm2` is imported lazily, so Linux never needs it.
6. **Measure, don't guess.** Format rules come from real transcripts; prices from a dated source.
7. **The Mac app is a client.** All logic stays in the Python backend; the Swift app draws,
   calls the API and supervises the backend. A new feature lands in the service/API first.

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
  `promptSource: "sdk"` = a message sent from the Claude app (Remote Control), always `origin.kind: human`.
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
-> terminal tab with the same tty (AppleScript `tty` of an iTerm2 session or a Terminal tab, or
`tty_name` from `wezterm cli list`). On macOS tabs of both terminals are listed (only while that
app runs: `tell application` would launch it); ids are `iterm2:<unique id>` / `terminal:<tty>`. Live sessions whose TTY is not in the terminal (other terminals, `bg` jobs)
are "running elsewhere" and are not resumed. A session in a tmux pane (registry `tmux: "<session>:@<window>.%<pane>"`,
socket from the process's `TMUX` variable) counts as open when a tab is a tmux client showing that window, and a
click opens a tab attached to it (grouped session, `destroy-unattached`) instead of refusing. Exception: a headless Remote Control child
(`entrypoint: "sdk-cli"`, a session started from the Claude app) is taken over on click when idle:
stopped with SIGTERM, then resumed in a tab. Every refresh also stops an idle headless copy of a session
that has a non-headless process too (duplicate guard), with a desktop notification on Linux.

### ccbelt's own files (`~/Library/Application Support/ccbelt/`; Linux: `~/.local/state/ccbelt/`, config in `~/.config/ccbelt/config.toml`)
`index.sqlite3` (rebuildable cache incl. prompt/reply text for search), `userdata.sqlite3`
(favorites, names, `settings` table with the Mac terminal choice; never reset), `config.toml`
(user settings), `ccbelt.log`, `panel.url` (running panel URL with token, for `doctor`, the
Toolbelt script and browser debugging; macOS reuses its port and token on the next start),
`app-build/` (macOS: Swift build dir and `build.log`).

### Mac app API additions
`GET /api/settings` -> `{terminal, chosen, available: [{key, label}], needsAccessibility}`;
`POST /api/settings {terminal}`. Only registered when the backend has a terminal choice (macOS).
`ccbelt serve --menubar` prints `CCBELT_URL <url>` on stdout and exits when stdin closes.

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
  live/tmux.py       the only tmux caller: a process's pane, clients viewing a window, attach command
  terminal.py        the Terminal protocol both bridges implement, TerminalChoice
  macos/bridge.py    the only osascript caller: Terminal.app + iTerm2, the terminal choice
  macos/app/         the SwiftUI menu bar app (Swift package + Info.plist template)
  iterm/toolbelt.py  the only iterm2 importer: registers the Toolbelt web view
  wezterm/bridge.py  the only wezterm cli caller
  service.py         joins index + live + terminal + user data; actions
  userdata.py        favorites + custom names
  retention.py       cleanupPeriodDays -> transcript expiry
  summary.py         local summary: recap > last reply > prompts
  projects.py        unique project labels (a/Core vs b/Core)
  pricing.py         API price table + token buckets -> estimated cost
  web/server.py      aiohttp app, token middleware, SSE
  web/static/        index.html, app.css, app.js
  watcher.py         polling -> change events
  app.py             wiring; serve (macOS / WezTerm by platform) and serve --preview
  install.py         macOS: build + sign + install ccbelt.app, Toolbelt shim; doctor checks shared with Linux
  install_linux.py   Linux: systemd user unit, extension copy + enable, doctor
  gnome/extension/   GNOME Shell extension: extension.js (menu), api.js (HTTP), lib.js (pure)
  cli.py             install | restart | uninstall | doctor | serve | index (+ hidden toolbelt)
tests/               pytest classes, synthetic transcripts only; macos_smoke.py (CI, real app)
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
- 2026-12-06: macOS moves to a menu bar app that controls the terminal from outside (owner request: "like
  the Linux top bar, not inside iTerm2"), for Terminal.app or iTerm2, chosen on first open (skipped when
  only Terminal exists) and switchable in Settings. Owner's choices: native SwiftUI popover over the web
  panel in a popover (asked after it was clear a native menu could have search and rename too), keep the
  iTerm2 Toolbelt as a second view, Terminal.app opens tabs via Accessibility (falls back to a window).
- 2026-12-06: Both terminals are driven with AppleScript (osascript), and iTerm2 drops the Python API for
  control: one approach for both, and no cookie request/permission dance from outside iTerm2 (the reason
  launchd was rejected on 2026-11-18). iTerm2's AppleScript is officially "deprecated" but shipped; verify
  on the owner's version. Scripts take values only as `on run argv` arguments. Tabs of every *running*
  terminal are listed (psutil name check first, plus `is running` in the script), so focus works in
  either; only opening uses the choice. Listing failures (e.g. Automation denied) skip that terminal,
  which makes its sessions "elsewhere" (never resumed): fail safe.
- 2026-12-06: Terminal.app has no scriptable "new tab". The open script presses Cmd-T via System Events
  (Accessibility + Automation of System Events), waits for the tab count to grow, then `do script ... in`
  that tab. Any failure -> `do script` in a new window, and `needsAccessibility` tells the app to show
  the permission hint. A freshly launched Terminal reuses its first window. `before` is a reserved word
  in AppleScript (found by the osacompile CI test).
- 2026-12-06: Runtime = the app spawns `ccbelt serve --menubar` (the venv Python path is written into the
  bundle's `Resources/backend-python` at install) and restarts it with backoff. The child is the app's,
  so macOS shows ccbelt (not python) in permission prompts. The backend exits on stdin EOF, so it can't
  outlive a crashed app; the read runs in a daemon thread (an executor thread would block shutdown).
- 2026-12-06: Toolbelt kept as an extra view on the same backend: the AutoLaunch shim now runs
  `ccbelt toolbelt`, which only registers the web view with the URL from `panel.url` (re-registering
  when it changes) and opens the app if no backend runs. Because the backend can restart under a
  registered Toolbelt, the server reuses its previous port and token (from `panel.url`) when the port is
  free; `panel.url` is no longer deleted on exit on macOS.
- 2026-12-06: `ccbelt install` compiles the Swift package with the Command Line Tools (copied to
  `app-build/src`, scratch in `app-build/.build`), assembles the bundle, ad-hoc signs it and replaces
  `~/Applications/ccbelt.app` (only if its bundle id is ours). No Developer ID: macOS re-asks permissions
  after each rebuild. The app turns on "open at login" once on first launch (SMAppService); uninstall runs
  the binary with `--unregister-login` since only the app can remove its login item.
- 2026-12-06: Swift package uses tools-version 5.10 (Swift 5 language mode) to avoid Swift 6 strict
  concurrency errors in a codebase that can only be compiled in CI from the Linux dev machine. The
  terminal choice lives in `userdata.sqlite3` (settings table), not config.toml, so the app never rewrites
  the hand-edited TOML.
- 2026-12-06: Bug from real use (owner: "phone sessions don't show up on the mini PC, and they diverge"). (1) Messages
  sent from the Claude app are `promptSource: "sdk"`, which the filter rejected: phone sessions had no name, no
  prompt count and no search text, and stayed hidden until Claude's first reply. Measured on every local transcript:
  all 26 `sdk` prompts are `origin.kind: human`; accepted now (SCHEMA_VERSION 7; 8 after the old service overwrote the v7 cache). (2) A take-over leaves two entries
  in the app for one conversation: the tab registers a new Remote Control session (CLI-style title) and the old
  app entry stays. The 2026-12-04 check holds (`claude remote-control` doesn't respawn a stopped copy on its own),
  but *opening the old entry in the app* starts a new headless copy that resumes the same transcript with the
  context it had at take-over time: two writers, and the conversation splits. Seen live: leylek ran in a WezTerm
  tab and as a headless copy started 3 h later. Claude Code doesn't link the two app entries and ccbelt can't
  archive the old one (no API), so the service stops such a copy on its next refresh (2 s poll) while it is idle,
  leaves a busy one until it goes idle, tries each pid once, and sends a `notify-send` notification on Linux.
  Copies that are only headless (no tab or terminal process) are never stopped by the guard.
- 2026-12-07: Bug from real use: the owner closed leylek's WezTerm tab, a phone session reopened it with
  `claude-rc open` (homelab: a window in the private `tmux -L claude-rc` server), and clicking it in ccbelt said
  "running somewhere else". Taking it over (stop + resume) was rejected: it restarts the process and the tab would
  register yet another app entry. Instead ccbelt attaches: a tab runs `tmux -S <socket> new-session -t <session>
  ; set-option destroy-unattached on ; select-window -t @<window>`. A grouped session shares windows but keeps
  its own current window, so it never changes what another client sees, and it disappears with the tab; the
  Claude process and its Remote Control entry are untouched. The registry gives session/window/pane but not the
  server, so the socket comes from the process's `TMUX` environment variable. Open-state = a tmux client
  (`list-clients`, one call per server per refresh) showing that window has a tab's tty. Headless app copies
  inherit the launcher's `TMUX` and `tmux` field, so they are never treated as tmux-hosted (otherwise attaching
  to the launcher window would mark every phone session open). Verified live: open -> tab attached to @3, state
  "open", second click focuses, same pid.

---

## Build Status

Run mode: straight through (macOS menu bar plan, approved 2026-12-06; phase 5 needs the Mac and the owner)

### Done
- [x] Investigation (session format, iTerm2 API, hooks) and plan
- [x] Indexer (incremental, anchored), live registry (psutil), iTerm2 bridge, service, server, SSE
- [x] Panel: date groups, sort, search, filters, favorites, rename, working pulse, expiry,
      cost, profiles, new-session form, detail view, keyboard navigation, light/dark
- [x] CLI: install / restart / uninstall / doctor / serve (+ --preview) / index
- [x] Test suite (208 pytest + gjs tests + macOS app smoke test in CI, synthetic data, no terminal or network), ruff, mypy --strict, CI
- [x] README screenshots from demo data (panel close-up and panel inside iTerm2)
- [x] Accept Claude app (`sdk`) prompts; duplicate guard stops idle app copies of sessions open on this computer
- [x] Sessions running in tmux open as a tab attached to their window (focus if already attached)
- [x] Linux: WezTerm bridge, XDG paths, Linux procStart, systemd user service, GNOME Shell
      extension (search, filters, project/sort, date groups, star, copy, new session, window
      raise), install / restart / uninstall / doctor, gjs + headless-Shell tests, CI on Ubuntu

### Up Next
- [ ] macOS menu bar app (plan approved 2026-12-06, branch `macos-menubar`):
  - [x] Phase 1: AppleScript bridge for iTerm2 + Terminal.app, terminal setting, `serve --menubar`,
        register-only Toolbelt shim
  - [x] Phase 2: SwiftUI app core (backend supervisor, API + SSE client, list, filters, search, open)
  - [x] Phase 3: SwiftUI rename, detail, new session, keyboard, terminal chooser, settings
  - [x] Phase 4: install / restart / uninstall / doctor, Swift build in CI, README, 0.3.0
  - [ ] Phase 5: verify on the Mac with the owner: `ccbelt install` from the branch, Automation prompts for
        iTerm2/Terminal/System Events, first-open chooser, open/focus in both terminals, Terminal tab vs
        window fallback, Accessibility prompt, login item, Toolbelt view still works (and survives
        `ccbelt restart`), `ccbelt uninstall` removes the login item, popover look in light/dark,
        keyboard shortcuts, README screenshot of the menu bar app
- [ ] Verify on the Mac: closing a tab clears the dot; `/clear` moves the dot to the new session
- [ ] Check whether the Toolbelt entry disappears when the script dies
- [ ] Merge `macos-menubar` into master after phase 5
- [ ] Publish to PyPI so `uv tool install ccbelt` works
- [ ] Linux: verify on the real desktop after log-in (window raise, new session, cold start via the menu)
- [ ] Linux phase 2: rename, detail view (recap, prompts, token breakdown), global hotkey
- [ ] macOS: notification when the duplicate guard stops an app copy (Linux only for now; via the Swift app)
- [ ] Show `waiting` (Claude needs input) as its own state in both UIs
- [ ] Linux screenshot for the README from demo data
- [ ] Linux: `wezterm cli` timeouts leave orphaned AppImage FUSE processes; kill the process group (or call the
      extracted binary) so nothing leaks
