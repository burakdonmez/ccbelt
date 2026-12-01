"""Keeps the snapshot fresh: polls the filesystem and wakes early on iTerm2 layout events."""

from __future__ import annotations

import asyncio
import contextlib
import logging

from ccbelt.service import SessionService
from ccbelt.web.server import Broadcaster

logger = logging.getLogger(__name__)

POLL_SECONDS = 2.0


class Watcher:
    def __init__(self, service: SessionService, broadcaster: Broadcaster, interval: float = POLL_SECONDS) -> None:
        self._service = service
        self._broadcaster = broadcaster
        self._interval = interval
        self._wake = asyncio.Event()

    def poke(self) -> None:
        self._wake.set()

    async def run(self) -> None:
        while True:
            try:
                if await self._service.refresh():
                    self._broadcaster.publish(self._service.snapshot)
            except Exception:
                logger.exception("refresh failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=self._interval)
            self._wake.clear()
