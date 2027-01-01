# -*- coding: utf-8 -*-
"""Several connections for one file must give exactly the file one would."""
import asyncio
import random
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web

import core.download_core as dc
from core import lanes, mega_hoster as mh
from core.models import StatusEnum
from tests.test_own_line_and_proxies import MegaServer, fetch_mega, mega, outage  # noqa: F401
from tests.test_transfer_hardening import _quiet, assert_intact, partial, request_for, serve  # noqa: F401

BIG = random.Random(3).randbytes(5_000_000)


@pytest.fixture(autouse=True)
def _small(monkeypatch):
    monkeypatch.setattr(lanes, "SEGMENT", 300_000)
    monkeypatch.setattr(mh, "SEGMENT", 300_000)
    monkeypatch.setattr(dc, "MIN_SPLIT_SIZE", 1_000_000)
    monkeypatch.setattr(mh, "MIN_SPLIT_SIZE", 1_000_000)
    monkeypatch.setattr(lanes, "_BACKOFF_SEC", 0)
    monkeypatch.setattr(dc, "SPLIT_FALLBACK_WAIT_SEC", 0.3)


class Ranged:
    """Serves exact ranges and can drop, refuse or slow down single answers."""

    def __init__(self, most=99, drops=0, slow=0.0, etags=None, linger=0.0):
        self.linger = linger  # how long a closed connection is still counted
        self.most, self.drops, self.slow, self.etags = most, drops, slow, etags
        self.open = self.peak = 0
        self.asked = []

    async def handle(self, request):
        asked = request.headers.get("Range")
        first, last = 0, len(BIG) - 1
        if asked:
            a, b = asked.split("=")[1].split("-")
            first, last = int(a), int(b) if b else last
        self.asked.append((first, last))
        self.open += 1
        self.peak = max(self.peak, self.open)
        try:
            if self.open > self.most:
                return web.Response(status=429)
            headers = {"Content-Length": str(last - first + 1), "Accept-Ranges": "bytes",
                       "Content-Type": "application/octet-stream"}
            if self.etags:
                headers["ETag"] = self.etags.pop(0) if len(self.etags) > 1 else self.etags[0]
            if asked:
                headers["Content-Range"] = f"bytes {first}-{last}/{len(BIG)}"
            reply = web.StreamResponse(status=206 if asked else 200, headers=headers)
            await reply.prepare(request)
            if self.drops and asked:
                self.drops -= 1
                await reply.write(BIG[first:first + 100_000])
                request.transport.close()
                return reply
            for at in range(first, last + 1, 50_000):
                await reply.write(BIG[at:min(at + 50_000, last + 1)])
                await asyncio.sleep(self.slow)
            return reply
        finally:
            asyncio.get_running_loop().call_later(self.linger, self._forget)

    def _forget(self):
        self.open -= 1


async def get(core, req):
    await core._download_file_directly(req, MagicMock(), req.url)


@pytest.mark.asyncio
async def test_four_connections_give_the_exact_file(serve):
    server = Ranged(slow=0.001)
    req = request_for(await serve(server))
    await get(dc.DownloadCore(), req)
    assert_intact(req, BIG)
    assert server.peak >= 4


@pytest.mark.asyncio
async def test_drops_in_single_lanes_are_repaired_there(serve):
    server = Ranged(drops=9)
    req = request_for(await serve(server))
    await get(dc.DownloadCore(), req)
    assert_intact(req, BIG)
    assert req.attempt_count == 0


@pytest.mark.asyncio
async def test_a_resume_is_split_too(serve, tmp_path):
    server = Ranged()
    req = request_for(await serve(server), save_path=partial(tmp_path, BIG[:2_000_000]))
    await get(dc.DownloadCore(), req)
    assert_intact(req, BIG)
    assert min(first for first, _ in server.asked) > 1_900_000


@pytest.mark.asyncio
@pytest.mark.parametrize("most", [1, 2, 3])
@pytest.mark.parametrize("linger", [0, 0.15])
async def test_a_host_that_counts_connections_still_gives_the_file(serve, monkeypatch, most, linger):
    monkeypatch.setattr(lanes, "_BACKOFF_SEC", 0.1)
    server, core = Ranged(most=most, slow=0.001, linger=linger), dc.DownloadCore()
    req = request_for(await serve(server))
    await get(core, req)
    assert_intact(req, BIG)


@pytest.mark.asyncio
async def test_a_host_that_refuses_ranges_is_remembered(serve):
    class NoSecond(Ranged):
        async def handle(self, request):
            asked = request.headers.get("Range")
            if asked and not asked.endswith("-"):
                self.asked.append("refused")
                return web.Response(status=403)
            return await super().handle(request)
    server, core = NoSecond(), dc.DownloadCore()
    url = await serve(server)
    first, second = request_for(url), request_for(url)
    await get(core, first)
    assert_intact(first, BIG)
    refused = server.asked.count("refused")
    await get(core, second)
    assert_intact(second, BIG)
    assert refused and server.asked.count("refused") == refused


@pytest.mark.asyncio
async def test_a_link_that_works_once_is_not_lost(serve):
    class Once(Ranged):
        async def handle(self, request):
            if self.asked:
                self.asked.append("late")
                return web.Response(status=404)
            return await super().handle(request)
    server = Once()
    req = request_for(await serve(server))
    await get(dc.DownloadCore(), req)
    assert_intact(req, BIG)
    assert server.asked == [(0, len(BIG) - 1), "late"]


@pytest.mark.asyncio
async def test_pieces_of_a_changed_file_are_never_mixed(serve):
    req = request_for(await serve(Ranged(etags=['"a"', '"b"'])))
    await get(dc.DownloadCore(), req)
    assert_intact(req, BIG)


@pytest.mark.asyncio
async def test_stopping_closes_every_connection(serve):
    server, core = Ranged(slow=0.02), dc.DownloadCore()
    req = request_for(await serve(server))
    task = asyncio.create_task(get(core, req))
    while server.peak < 4:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(0.2)
    assert server.open == 0
    assert not [t for t in asyncio.all_tasks() if "lane" in repr(t.get_coro())]


@pytest.mark.parametrize("url, setting, expected", [
    ("https://plain.example/a.zip", 4, 4), ("https://plain.example/a.zip", 1, 1),
    ("https://plain.example/a.zip", 99, 8), ("https://plain.example/a.zip", "x", 1),
    ("https://1fichier.com/?abc", 4, 1), ("https://node3.datanodes.to/a", 4, 1),
    ("https://gofile.io/d/abc", 4, 1), ("https://mega.nz/file/a#b", 8, 4),
])
def test_only_hosts_without_a_limit_get_more(monkeypatch, url, setting, expected):
    core = dc.DownloadCore()
    monkeypatch.setattr(dc, "get_config", lambda: {"connections_per_file": setting})
    assert core._connections_for(request_for(url), url) == expected


@pytest.mark.asyncio
async def test_lanes_hold_only_a_few_pieces_in_memory():
    started = []

    async def fetch(first, end):
        started.append(first)
        yield bytes(end - first)
    body = lanes.ordered(lanes.segments(0, 30_000_000), fetch, 4)
    await body.__anext__()
    await asyncio.sleep(0.05)
    assert len(started) <= 9
    await body.aclose()


@pytest.mark.asyncio
async def test_a_lane_error_that_stays_reaches_the_caller():
    async def fetch(first, _end):
        if first >= 600_000:
            raise aiohttp.ClientPayloadError("gone")
        yield bytes(300_000)
    got = 0
    with pytest.raises(aiohttp.ClientPayloadError):
        async for chunk in lanes.ordered(lanes.segments(0, 3_000_000), fetch, 4):
            got += len(chunk)
    assert got == 600_000


class MegaRanges(MegaServer):
    async def handle(self, request):
        span = request.match_info.get("span")
        if not span:
            return await super().handle(request)
        first, last = map(int, span.split("-"))
        self.starts.append(first)
        return web.Response(body=self.body[first:last + 1])


@pytest.mark.asyncio
async def test_mega_over_several_connections(mega):
    server = MegaRanges(BIG)
    req = await mega(server, BIG)
    await fetch_mega(req)
    assert_intact(req, BIG)
    assert len(server.starts) > 5


@pytest.mark.asyncio
async def test_an_outage_in_the_middle_of_a_split_transfer(serve, monkeypatch):
    server = Ranged(drops=40)
    outage(monkeypatch, 3)
    req = request_for(await serve(server))
    await get(dc.DownloadCore(), req)
    assert_intact(req, BIG)
    assert req.status == StatusEnum.done
