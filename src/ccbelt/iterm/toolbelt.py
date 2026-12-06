"""The iTerm2 Toolbelt view: the only `iterm2` importer.

iTerm2 starts this through the AutoLaunch shim. It only registers the panel URL as a Toolbelt web
view; the ccbelt app runs the server and controls the terminal. If the app isn't running, it is
started in the background.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
from typing import Any

import iterm2

from ccbelt.config import Config

logger = logging.getLogger(__name__)

TOOL_IDENTIFIER = "ccbelt.sessions"
TOOL_DISPLAY_NAME = "Claude Sessions"
APP_BUNDLE_ID = "io.github.burakdonmez.ccbelt"
POLL_SECONDS = 2.0


def run_toolbelt(config: Config) -> None:
    async def main(connection: Any) -> None:
        registered = ""
        launched = False
        while True:
            url = _read_url(config)
            if url and url != registered:
                await iterm2.tool.async_register_web_view_tool(
                    connection, TOOL_DISPLAY_NAME, TOOL_IDENTIFIER, False, url
                )
                logger.info("registered the Toolbelt view")
                registered = url
            elif not url and not launched:
                _launch_app()
                launched = True
            await asyncio.sleep(POLL_SECONDS)

    iterm2.run_forever(main)


def _read_url(config: Config) -> str:
    try:
        return config.url_path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _launch_app() -> None:
    result = subprocess.run(  # noqa: S603 - fixed argv
        ["/usr/bin/open", "-g", "-b", APP_BUNDLE_ID], capture_output=True, check=False, timeout=15
    )
    if result.returncode != 0:
        logger.warning("could not start the ccbelt app: %s", result.stderr.decode(errors="replace").strip())
