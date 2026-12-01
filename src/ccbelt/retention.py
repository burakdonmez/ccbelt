"""When Claude Code will delete a transcript.

Claude Code deletes a transcript `cleanupPeriodDays` (default 30) after the file's last
modification, and `cleanupPeriodDays: 0` turns the cleanup off. Resuming a session touches the
file, which resets the clock. (Rule as measured and read from Claude Code by ChatBrain.)
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PERIOD_DAYS = 30
WARNING_DAYS = 7
DAY_SECONDS = 86400.0


@dataclass(slots=True)
class Retention:
    """Per-root cleanup period, re-read only when a root's settings.json changes."""

    _cache: dict[Path, tuple[int | None, int | None]] = field(default_factory=dict)

    def period_days(self, root: Path) -> int | None:
        """Days until deletion for this root, or None when the cleanup is switched off."""
        settings = root / "settings.json"
        try:
            mtime: int | None = settings.stat().st_mtime_ns
        except OSError:
            mtime = None
        cached = self._cache.get(root)
        if cached is not None and cached[0] == mtime:
            return cached[1]
        period = _read_period(settings) if mtime is not None else DEFAULT_PERIOD_DAYS
        self._cache[root] = (mtime, period)
        return period

    def expires_at(self, root: Path, file_mtime: float) -> float | None:
        period = self.period_days(root)
        return None if period is None else file_mtime + period * DAY_SECONDS


def _read_period(settings: Path) -> int | None:
    try:
        data = json.loads(settings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_PERIOD_DAYS
    value = data.get("cleanupPeriodDays") if isinstance(data, dict) else None
    if isinstance(value, bool) or not isinstance(value, int | float):
        return DEFAULT_PERIOD_DAYS
    if value == 0:
        return None
    if value >= 1 and value == int(value):
        return int(value)
    return DEFAULT_PERIOD_DAYS
