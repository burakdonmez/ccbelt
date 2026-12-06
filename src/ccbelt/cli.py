"""Command line entry point: `ccbelt serve | index | install | uninstall | doctor`."""

from __future__ import annotations

import argparse
import logging
import sys
import time
from collections.abc import Sequence
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ccbelt import install
from ccbelt.config import Config, ensure_state_dir, load_config
from ccbelt.indexer.scanner import Scanner
from ccbelt.indexer.store import Store

logger = logging.getLogger("ccbelt")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ccbelt", description="Claude Code sessions in the iTerm2 Toolbelt (macOS) or GNOME + WezTerm (Linux)."
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    index_cmd = sub.add_parser("index", help="build the session index and optionally print it")
    index_cmd.add_argument("--dump", action="store_true", help="print every visible session")
    index_cmd.add_argument("--all", action="store_true", help="include hidden (empty) sessions")
    index_cmd.add_argument("--db", type=Path, help="override the cache database path")

    serve_cmd = sub.add_parser("serve", help="run the panel server (started for you by the ccbelt app or systemd)")
    serve_cmd.add_argument(
        "--preview", action="store_true", help="serve the panel without a terminal, for UI work in a browser"
    )
    serve_cmd.add_argument("--menubar", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("toolbelt", help=argparse.SUPPRESS)
    install_cmd = sub.add_parser(
        "install", help="set ccbelt up (iTerm2 on macOS, GNOME + systemd on Linux) and start it"
    )
    install_cmd.add_argument("-y", "--yes", action="store_true", help="enable iTerm2's Python API without asking")
    sub.add_parser("restart", help="restart the panel (after an upgrade, for example)")
    uninstall_cmd = sub.add_parser("uninstall", help="stop ccbelt and remove what `install` added")
    uninstall_cmd.add_argument("--purge", action="store_true", help="also delete ccbelt's cache and logs")
    sub.add_parser("doctor", help="check that everything ccbelt needs is in place")

    args = parser.parse_args(argv)
    config = load_config()
    _setup_logging(config, verbose=args.verbose, to_file=args.command == "serve" and not args.preview)

    if args.command == "toolbelt":
        from ccbelt.iterm.toolbelt import run_toolbelt

        run_toolbelt(config)
        return 0

    if args.command == "index":
        return _cmd_index(config, dump=args.dump, include_hidden=args.all, db=args.db)
    if args.command == "serve":
        from ccbelt.app import serve, serve_preview

        if args.preview:
            serve_preview(config)
        else:
            serve(config, menubar=args.menubar)
        return 0
    if sys.platform != "darwin" and args.command in ("install", "restart", "uninstall", "doctor"):
        return _linux_command(args.command, config, purge=getattr(args, "purge", False))
    if args.command == "install":
        return _cmd_install(assume_yes=args.yes)
    if args.command == "restart":
        return _cmd_restart()
    if args.command == "uninstall":
        return _cmd_uninstall(config, purge=args.purge)
    if args.command == "doctor":
        return _cmd_doctor(config)
    return 2


TOOLBELT_HINT = 'Show the panel: View > Toolbelt > Show Toolbelt, then tick "Claude Sessions" in View > Toolbelt.\n'


def _cmd_install(*, assume_yes: bool) -> int:
    out = sys.stdout
    try:
        path = install.install()
    except FileExistsError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    out.write(f"Installed the iTerm2 AutoLaunch script: {path}\n")

    if not install.api_enabled():
        out.write("\niTerm2's Python API is off. ccbelt needs it to add its panel and open tabs.\n")
        if assume_yes or _confirm("Turn it on now? [Y/n] "):
            if install.enable_api():
                out.write("Turned it on. Restart iTerm2 (quit with Cmd-Q and reopen) to start ccbelt.\n")
            else:
                out.write(
                    "Couldn't change the setting. Turn on iTerm2 > Settings > General > Magic > "
                    "Enable Python API, then restart iTerm2.\n"
                )
        else:
            out.write("Turn on iTerm2 > Settings > General > Magic > Enable Python API, then restart iTerm2.\n")
        out.write("\n" + TOOLBELT_HINT)
        return 0

    if not install.iterm_running():
        out.write("\nccbelt will start the next time you open iTerm2.\n" + TOOLBELT_HINT)
        return 0

    install.stop_running()
    if install.start_now():
        out.write("\nccbelt is running.\n" + TOOLBELT_HINT)
    else:
        out.write(
            "\nCouldn't start it automatically. In iTerm2, choose Scripts > AutoLaunch > ccbelt.py "
            "(or restart iTerm2).\n" + TOOLBELT_HINT
        )
    out.write("Run `ccbelt doctor` if the panel doesn't appear.\n")
    return 0


def _cmd_restart() -> int:
    stopped = install.stop_running()
    if not install.iterm_running():
        sys.stdout.write("iTerm2 isn't running; ccbelt starts with it.\n")
        return 0
    if install.start_now():
        sys.stdout.write("Restarted ccbelt.\n" if stopped else "Started ccbelt.\n")
        return 0
    sys.stderr.write("Couldn't start ccbelt. Try Scripts > AutoLaunch > ccbelt.py in iTerm2, or `ccbelt doctor`.\n")
    return 1


def _confirm(prompt: str) -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(prompt).strip().lower()
    except EOFError:
        return False
    return answer in ("", "y", "yes")


def _cmd_uninstall(config: Config, *, purge: bool) -> int:
    if install.stop_running():
        sys.stdout.write("Stopped the running panel.\n")
    removed = install.uninstall(config, purge=purge)
    for path in removed:
        sys.stdout.write(f"Removed {path}\n")
    if not removed:
        sys.stdout.write("Nothing to remove.\n")
    if not purge and config.state_dir.exists():
        sys.stdout.write(f"Kept the cache in {config.state_dir} (use --purge to delete it).\n")
    sys.stdout.write("Claude Code's own files and settings were never modified.\n")
    return 0


def _linux_command(command: str, config: Config, *, purge: bool) -> int:
    from ccbelt import install_linux

    out = sys.stdout
    if command == "install":
        try:
            done = install_linux.install()
        except FileExistsError as exc:
            sys.stderr.write(f"{exc}\n")
            return 1
        out.write(f"Installed the GNOME Shell extension: {done.extension}\n")
        out.write(f"Installed the systemd user service: {done.unit}\n")
        out.write(
            "The service is running.\n" if done.service_started else "The service did not start; see `ccbelt doctor`.\n"
        )
        if done.extension_loaded:
            out.write("\nccbelt is ready: click its icon in the top bar.\n")
        else:
            out.write(
                "\nLog out and back in once so GNOME loads the extension. Its icon then appears in the top bar.\n"
            )
        out.write("Run `ccbelt doctor` if something looks wrong.\n")
        return 0 if done.service_started else 1
    if command == "restart":
        if install_linux.restart():
            out.write("Restarted ccbelt.\n")
            return 0
        sys.stderr.write("Couldn't restart ccbelt. Run `ccbelt install`, or see `journalctl --user -u ccbelt`.\n")
        return 1
    if command == "uninstall":
        removed = install_linux.uninstall(config, purge=purge)
        for path in removed:
            out.write(f"Removed {path}\n")
        if not removed:
            out.write("Nothing to remove.\n")
        if not purge and config.state_dir.exists():
            out.write(f"Kept the cache in {config.state_dir} (use --purge to delete it).\n")
        out.write("Claude Code's own files and settings were never modified.\n")
        return 0
    return _print_checks(install_linux.doctor(config))


def _cmd_doctor(config: Config) -> int:
    return _print_checks(install.doctor(config))


def _print_checks(checks: list[install.Check]) -> int:
    for check in checks:
        mark = "ok  " if check.ok else "FAIL"
        detail = f" ({check.detail})" if check.detail else ""
        sys.stdout.write(f"[{mark}] {check.label}{detail}\n")
        if not check.ok and check.hint:
            sys.stdout.write(f"       {check.hint}\n")
    return 0 if all(c.ok for c in checks) else 1


def _setup_logging(config: Config, *, verbose: bool, to_file: bool) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if to_file:
        ensure_state_dir(config.state_dir)
        handlers.append(RotatingFileHandler(config.log_path, maxBytes=1_000_000, backupCount=2))
        config.log_path.chmod(0o600)
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )


def _cmd_index(config: Config, *, dump: bool, include_hidden: bool, db: Path | None) -> int:
    if db is None:
        ensure_state_dir(config.state_dir)
    store = Store(db or config.db_path)
    scanner = Scanner(store, config.roots)
    started = time.monotonic()
    scanner.scan()
    elapsed = time.monotonic() - started
    sessions = scanner.sessions()
    visible = [s for s in sessions if include_hidden or not s.hidden]
    logger.info(
        "roots=%s files=%d visible=%d scan=%.2fs",
        [str(r) for r in config.roots],
        len(sessions),
        len([s for s in sessions if not s.hidden]),
        elapsed,
    )
    if dump:
        out = sys.stdout
        for s in sorted(visible, key=lambda s: s.last_active or 0.0, reverse=True):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(s.last_active)) if s.last_active else "-"
            flag = " (hidden)" if s.hidden else ""
            out.write(
                f"{s.session_id[:8]}  {when}  {s.message_count:>4} msgs  {s.project:<14.14} "
                f"{(s.git_branch or '-'):<24.24} {s.root.name:<16} {s.name[:60]}{flag}\n"
            )
    store.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
