# -*- coding: utf-8 -*-
"""Fetch one file over several connections, and hand the bytes out in order.

Hosts often cap the speed of a connection, not of a visitor. Other programs give
each connection its own region of a preallocated file, which needs a map of holes
that has to survive a crash. Here the pieces meet in memory and the file on disk
is always a plain beginning of the download, so every resume rule keeps working.
"""
import asyncio
from collections import deque
from typing import AsyncIterator, Callable, List, Tuple

import aiohttp

SEGMENT = 8 * 1024 * 1024
# Below this the extra connections cost more than they bring.
MIN_SPLIT_SIZE = 32 * 1024 * 1024
_ATTEMPTS = 4
_BACKOFF_SEC = 1.0

_LINE_ERRORS = (
    aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, asyncio.TimeoutError, ConnectionError,
)

Fetch = Callable[[int, int], AsyncIterator[bytes]]


class LaneRefused(Exception):
    """The host does not want this additional connection."""


class LanesRefused(Exception):
    """The host wants none of them. Ask for the file over a single connection."""


class _Piece:
    def __init__(self, number: int, start: int, end: int):
        self.number, self.start, self.end = number, start, end
        self.got = 0
        self.ready = deque()

    @property
    def whole(self) -> bool:
        return self.start + self.got >= self.end


def segments(start: int, total: int) -> List[Tuple[int, int]]:
    return [(at, min(at + SEGMENT, total)) for at in range(start, total, SEGMENT)]


async def ordered(parts: List[Tuple[int, int]], fetch: Fetch, lanes: int) -> AsyncIterator[bytes]:
    """Yield the bytes of ``parts`` in order while ``lanes`` tasks fetch ahead.

    Close the iterator (``contextlib.aclosing``) so the tasks end with it.
    """
    pieces = [_Piece(number, *part) for number, part in enumerate(parts)]
    waiting = deque(pieces)
    window = lanes + 2  # pieces held in memory at most
    head = 0
    alive = lanes
    failure = None
    changed = asyncio.Condition()

    async def tell() -> None:
        async with changed:
            changed.notify_all()

    async def fill(piece: _Piece) -> None:
        attempt = 0
        while not piece.whole:
            before = piece.got
            try:
                async for chunk in fetch(piece.start + piece.got, piece.end):
                    piece.got += len(chunk)
                    piece.ready.append(chunk)
                    await tell()
                if not piece.whole:
                    raise aiohttp.ClientPayloadError("전송이 중간에 끊겼습니다")
            except _LINE_ERRORS:
                attempt = 1 if piece.got > before else attempt + 1
                if attempt >= _ATTEMPTS:
                    raise
                await asyncio.sleep(_BACKOFF_SEC * attempt)

    async def lane() -> None:
        nonlocal alive, failure
        refusals = 0
        try:
            while waiting and failure is None:
                async with changed:
                    await changed.wait_for(
                        lambda: failure is not None or not waiting or waiting[0].number - head < window)
                if failure is not None or not waiting:
                    break
                piece = waiting.popleft()
                try:
                    await fill(piece)
                    refusals = 0
                except LaneRefused:
                    # Someone who is still welcome takes it, before anything later.
                    waiting.appendleft(piece)
                    refusals += 1
                    # A host may count a connection for a moment after it closed,
                    # so the last one left asks again before giving up.
                    if alive > 1 or refusals >= _ATTEMPTS:
                        break
                    await asyncio.sleep(_BACKOFF_SEC * refusals)
        except Exception as error:
            failure = failure or error
        finally:
            alive -= 1
            await tell()

    tasks = [asyncio.create_task(lane()) for _ in range(min(lanes, len(pieces)))]
    alive = len(tasks)
    try:
        for head, piece in enumerate(pieces):
            await tell()
            while True:
                while piece.ready:
                    yield piece.ready.popleft()
                if piece.whole:
                    break
                if failure is not None:
                    raise failure
                if alive == 0:
                    raise LanesRefused()
                async with changed:
                    if not piece.ready and not piece.whole and failure is None and alive:
                        await changed.wait()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
