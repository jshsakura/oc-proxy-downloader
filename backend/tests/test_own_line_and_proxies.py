# -*- coding: utf-8 -*-
"""Proxied transfers, MEGA resumes and link resolution while our own line is down."""
import os
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest
from aiohttp import web
from Crypto.Cipher import AES
from Crypto.Util import Counter

import core.download_core as dc
from core import mega_crypto as mc
from core import mega_hoster as mh
from core.models import StatusEnum
from tests.test_transfer_hardening import (  # noqa: F401  (fixtures)
    DATA, OTHER, Server, _quiet, assert_intact, partial, request_for, serve,
)


class Proxy:
    """A forward proxy that drops the client after ``budget`` bytes per request."""

    def __init__(self, budget=None, status=None):
        self.budget, self.status, self.hits = budget, status, 0

    async def handle(self, request):
        self.hits += 1
        if self.status:
            return web.Response(status=self.status)
        async with aiohttp.ClientSession() as session:
            async with session.get(str(request.url), headers={
                    k: v for k, v in request.headers.items() if k == "Range"}) as upstream:
                body = await upstream.read()
                reply = web.StreamResponse(status=upstream.status, headers={
                    k: v for k, v in upstream.headers.items()
                    if k in ("Content-Length", "Content-Range", "Content-Type")})
                await reply.prepare(request)
                if self.budget is not None:
                    await reply.write(body[:self.budget])
                    request.transport.close()
                    return reply
                await reply.write(body)
                return reply


async def start_proxy(proxy, runners):
    async def factory(request):
        return await proxy.handle(request)
    runner = web.ServerRunner(web.Server(factory))
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    runners.append(runner)
    return f"127.0.0.1:{site._server.sockets[0].getsockname()[1]}"


@pytest.fixture
def pool(monkeypatch):
    """A proxy list handed out in order, without the ones marked failed."""
    state = SimpleNamespace(addresses=[], failed=[])

    async def following(_db, _id=None):
        left = [a for a in state.addresses if a not in state.failed]
        return left[0] if left else (state.addresses[0] if state.addresses else None)

    async def fail(_db, address):
        state.failed.append(address)
    monkeypatch.setattr(dc.proxy_manager, "get_next_available_proxy", following)
    monkeypatch.setattr(dc.proxy_manager, "mark_proxy_failed", fail)
    monkeypatch.setattr(dc.proxy_manager, "get_user_proxy_list", AsyncMock(side_effect=lambda _db: state.addresses))
    monkeypatch.setattr(dc.proxy_manager, "get_total_failed_count", AsyncMock(return_value=0))
    return state


async def proxied(req):
    await dc.DownloadCore()._perform_file_download_async(req, MagicMock())


@pytest.mark.asyncio
async def test_a_proxy_that_dies_hands_the_part_to_the_next(serve, pool):
    runners, server = [], Server()
    url = await serve(server)
    pool.addresses = [await start_proxy(Proxy(budget=2_000_000), runners),
                      await start_proxy(Proxy(budget=2_000_000), runners),
                      await start_proxy(Proxy(), runners)]
    req = request_for(url, use_proxy=True)
    await proxied(req)
    assert_intact(req)
    assert pool.failed == pool.addresses[:2]
    assert server.starts[1] > 0 and server.starts[2] > server.starts[1]
    for runner in runners:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_the_only_proxy_is_used_again_after_a_drop(serve, pool):
    runners, proxy = [], Proxy(budget=2_500_000)
    url = await serve(Server())
    pool.addresses = [await start_proxy(proxy, runners)]
    req = request_for(url, use_proxy=True)
    await proxied(req)
    assert proxy.hits >= 3
    assert_intact(req)
    await runners[0].cleanup()


@pytest.mark.asyncio
async def test_unreachable_proxies_are_given_up_after_a_few(serve, pool):
    server = Server()
    pool.addresses = [f"127.0.0.1:{port}" for port in range(1, 20)]
    req = request_for(await serve(server), use_proxy=True)
    await proxied(req)
    assert req.status == StatusEnum.failed
    assert len(pool.failed) == dc.MAX_PROXY_SWITCHES
    assert server.starts == []  # never falls back to the direct line


@pytest.mark.asyncio
async def test_a_refusal_is_not_carried_to_another_proxy(serve, pool):
    runners, second = [], Proxy()
    url = await serve(Server())
    pool.addresses = [await start_proxy(Proxy(status=403), runners), await start_proxy(second, runners)]
    req = request_for(url, use_proxy=True)
    await proxied(req)
    assert req.status == StatusEnum.failed
    assert second.hits == 0 and pool.failed == []
    for runner in runners:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_an_empty_proxy_list_never_uses_the_direct_line(serve, pool):
    server = Server()
    req = request_for(await serve(server), use_proxy=True)
    await proxied(req)
    assert req.status == StatusEnum.failed
    assert server.starts == []


KEY, IV = mc.a32_to_bytes((11, 22, 33, 44)), (55, 66, 0, 0)


def encrypted(data):
    counter = Counter.new(128, initial_value=((IV[0] << 32) + IV[1]) << 64)
    return AES.new(KEY, AES.MODE_CTR, counter=counter).encrypt(data)


def mac_of(data):
    mac = mh._ChainedCbcMac(KEY, IV)
    for offset, length in mc.get_chunks(len(data)):
        mac.update(data[offset:offset + length])
    return mac.result()


class MegaServer:
    """Serves /a.bin and /a.bin/<from>-<to>, cutting each answer after ``cuts``."""

    def __init__(self, data=DATA, cuts=(), status=()):
        self.body, self.cuts, self.status, self.starts = encrypted(data), list(cuts), list(status), []

    async def handle(self, request):
        tail = request.match_info.get("span") or ""
        start = int(tail.split("-")[0]) if tail else 0
        self.starts.append(start)
        if self.status:
            return web.Response(status=self.status.pop(0))
        body = self.body[start:]
        reply = web.StreamResponse(headers={"Content-Length": str(len(body))})
        await reply.prepare(request)
        if self.cuts:
            await reply.write(body[:self.cuts.pop(0)])
            request.transport.close()
            return reply
        await reply.write(body)
        return reply


@pytest.fixture
def mega(monkeypatch):
    runners = []

    async def start(server, data=DATA):
        app = web.Application()
        app.router.add_get("/a.bin", server.handle)
        app.router.add_get("/a.bin/{span}", server.handle)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        runners.append(runner)
        url = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/a.bin"
        info = mh.MegaFileInfo(url, len(data), "a.bin", KEY, IV, mac_of(data))
        monkeypatch.setattr(dc, "fetch_mega_file_info", AsyncMock(return_value=info))
        return request_for("https://mega.nz/file/abc#key")

    yield start


async def fetch_mega(req):
    await dc.DownloadCore()._download_mega_async(req, MagicMock())


@pytest.mark.asyncio
async def test_mega_carries_on_after_every_drop(mega):
    server = MegaServer(cuts=[1_500_000] * 3)
    req = await mega(server)
    await fetch_mega(req)
    assert_intact(req)
    assert server.starts == sorted(server.starts) and server.starts[1] > 0


@pytest.mark.asyncio
async def test_mega_carries_on_after_a_restart(mega, tmp_path):
    server = MegaServer()
    req = await mega(server)
    req.save_path = partial(tmp_path, DATA[:3_000_001])
    await fetch_mega(req)
    assert_intact(req)
    assert 2_000_000 < server.starts[0] <= 3_000_001


@pytest.mark.asyncio
async def test_a_mega_part_with_wrong_bytes_is_fetched_again_once(mega, tmp_path):
    server = MegaServer()
    req = await mega(server)
    req.save_path = partial(tmp_path, OTHER[:3_000_000])
    await fetch_mega(req)
    assert_intact(req)
    assert server.starts[1] == 0 and len(server.starts) == 2


@pytest.mark.asyncio
async def test_a_whole_mega_part_needs_no_transfer(mega, tmp_path):
    server = MegaServer()
    req = await mega(server)
    req.save_path = partial(tmp_path, DATA)
    await fetch_mega(req)
    assert_intact(req)
    assert server.starts == []


@pytest.mark.asyncio
async def test_a_finished_file_survives_a_second_mega_download(mega, tmp_path):
    kept = tmp_path / "a.bin"
    kept.write_bytes(b"mine")
    req = await mega(MegaServer())
    req.save_path = str(kept)
    await fetch_mega(req)
    assert kept.read_bytes() == b"mine"
    assert_intact(req)


@pytest.mark.asyncio
async def test_mega_quota_is_a_wait_and_not_a_loop(mega):
    server = MegaServer(status=[509] * 5)
    req = await mega(server)
    await fetch_mega(req)
    assert req.status == StatusEnum.failed and req.failure_kind == "rate_limited"
    assert len(server.starts) == 1


def outage(monkeypatch, polls):
    """is_online says no ``polls`` times, then yes."""
    answers = [False] * polls
    monkeypatch.setattr(dc, "is_online", AsyncMock(side_effect=lambda *_: answers.pop(0) if answers else True))
    monkeypatch.setattr(dc, "OFFLINE_POLL_SEC", 0)


@pytest.mark.asyncio
async def test_mega_waits_out_an_outage_before_the_first_byte(mega, monkeypatch):
    req = await mega(MegaServer())
    info = dc.fetch_mega_file_info.return_value
    monkeypatch.setattr(dc, "fetch_mega_file_info", AsyncMock(side_effect=[aiohttp.ClientConnectionError(), info]))
    outage(monkeypatch, 3)
    await fetch_mega(req)
    assert_intact(req)
    assert req.attempt_count == 0


@pytest.mark.asyncio
async def test_resolving_a_link_waits_out_an_outage(monkeypatch):
    core, calls = dc.DownloadCore(), []
    core.send_download_update = AsyncMock()
    outage(monkeypatch, 2)

    def resolve():
        calls.append(1)
        if len(calls) == 1:
            raise Exception("connection error")
        return {"download_link": "x"}
    token = dc._current_request.set(7)
    assert await core._run_parser("https://example.com/f", resolve) == {"download_link": "x"}
    dc._current_request.reset(token)
    stalls = [c.args[1].get("stall") for c in core.send_download_update.await_args_list]
    assert stalls == ["offline", ""]


@pytest.mark.asyncio
@pytest.mark.parametrize("message, calls_made", [
    ("HTTP 404: Not Found", 1), ("<urlopen error [Errno 11001] getaddrinfo failed>", 4)])
async def test_only_a_failed_name_lookup_is_asked_again_while_online(message, calls_made):
    core, calls = dc.DownloadCore(), []

    def resolve():
        calls.append(1)
        raise Exception(message)
    token = dc._current_request.set(8)
    with pytest.raises(Exception, match="HTTP 404|getaddrinfo"):
        await core._run_parser("https://example.com/f", resolve)
    dc._current_request.reset(token)
    assert len(calls) == calls_made


@pytest.mark.asyncio
async def test_a_link_that_ran_out_during_our_outage_is_resolved_once_more(serve, monkeypatch):
    server = Server(cuts=[2_000_000])
    first, second = await serve(server), await serve(Server())
    monkeypatch.setattr(dc, "is_special_hoster_url", lambda _url: True)
    outage(monkeypatch, 2)

    original = server.handle

    async def expiring(request):
        if server.starts:
            return web.Response(status=403)
        return await original(request)
    server.handle = expiring
    core = dc.DownloadCore()
    gone = await serve(server)
    core._reparse_special_for_retry = AsyncMock(return_value={"download_link": second})
    req = request_for(gone)
    await core._download_file_directly(req, MagicMock(), gone, parse_url=gone)
    assert_intact(req)
    core._reparse_special_for_retry.assert_awaited_once()
    assert first
