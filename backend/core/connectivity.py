# -*- coding: utf-8 -*-
"""Tell "this machine is offline" apart from "that host is down".

A dropped Wi-Fi or a laptop waking up fails every transfer at once. Spending the
retry budget on it would leave the whole list failed for something no host did,
so a transfer asks here first and waits for the line to come back.
"""
import asyncio

# Reached by address, so a dead DNS resolver does not decide the answer. Only the
# TCP handshake is made; nothing is sent.
_ANCHORS = (("1.1.1.1", 443), ("8.8.8.8", 443))
_CONNECT_TIMEOUT_SEC = 3


async def _reachable(host: str, port: int) -> bool:
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), _CONNECT_TIMEOUT_SEC)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


async def is_online(host: str = "", port: int = 443) -> bool:
    """Whether the target or any well-known address still accepts a connection."""
    targets = [*_ANCHORS, *([(host, port)] if host else [])]
    return any(await asyncio.gather(*(_reachable(h, p) for h, p in targets)))
