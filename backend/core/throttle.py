# -*- coding: utf-8 -*-
"""One speed limit shared by every running download.

All transfers run on the same event loop, so a single "next free moment" is
enough: each chunk books the time it is worth at the configured rate, and the
caller sleeps until its booking starts to be due.
"""
from __future__ import annotations

import asyncio
import time

BYTES_PER_MB = 1024 * 1024
# Sleeping for every 8 KB chunk would cost more than it paces, so a transfer may
# run this far ahead of its booking before it waits.
_SLACK_SEC = 0.05


class Throttle:
    def __init__(self) -> None:
        self._rate = 0.0
        self._free_at = 0.0

    def set_limit_mb(self, value) -> None:
        """Set the limit in MB/s. Anything that is not a positive number lifts it."""
        try:
            limit = float(value)
        except (TypeError, ValueError):
            limit = 0.0
        self._rate = limit * BYTES_PER_MB if limit > 0 else 0.0
        self._free_at = 0.0

    async def wait(self, size: int) -> None:
        if not self._rate:
            return
        now = time.monotonic()
        self._free_at = max(now, self._free_at) + size / self._rate
        ahead = self._free_at - now
        if ahead > _SLACK_SEC:
            await asyncio.sleep(ahead)


throttle = Throttle()
