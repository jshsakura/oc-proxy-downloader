# -*- coding: utf-8 -*-
"""Transfers against a real local HTTP server that misbehaves on purpose."""
import asyncio
import errno
import hashlib
import os
import random
import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
import pytest_asyncio
from aiohttp import web

import core.download_core as dc
from core import connectivity
from core.error_messages import KIND_TRANSIENT, KIND_UNKNOWN, classify_error
from core.models import DownloadRequest, StatusEnum
from core.resume import RESUME_OVERLAP, content_range_start, resume_offset
from services import download_service as ds
from utils import file_helpers

SIZE = 6 * 1024 * 1024 + 123
DATA = random.Random(7).randbytes(SIZE)
OTHER = random.Random(8).randbytes(SIZE)
IDS = iter(range(50_000, 60_000))


class Server:
    """Serves ``data`` and cuts the connection after each size in ``cuts``."""

    def __init__(self, data=DATA, cuts=(), ranges=True, shift=0, stall=False):
        self.data, self.cuts, self.ranges, self.shift, self.stall = data, list(cuts), ranges, shift, stall
        self.starts = []

    async def handle(self, request):
        start = 0
        asked = request.headers.get("Range")
        if asked and self.ranges:
            start = int(asked.split("=")[1].split("-")[0]) + self.shift
        self.starts.append(start)
        if start >= len(self.data):
            return web.Response(status=416, headers={"Content-Range": f"bytes */{len(self.data)}"})
        body = self.data[start:]
        headers = {"Content-Length": str(len(body)), "Content-Type": "application/octet-stream"}
        if asked and self.ranges:
            headers["Content-Range"] = f"bytes {start}-{len(self.data) - 1}/{len(self.data)}"
        response = web.StreamResponse(status=206 if asked and self.ranges else 200, headers=headers)
        await response.prepare(request)
        if self.cuts:
            await response.write(body[:self.cuts.pop(0)])
            if self.stall:
                await asyncio.sleep(3)
            request.transport.close()
            return response
        await response.write(body)
        return response


@pytest_asyncio.fixture
async def serve():
    runners = []

    async def start(server):
        app = web.Application()
        app.router.add_get("/{name}", server.handle)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        runners.append(runner)
        return f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}/a.bin"

    yield start
    for runner in runners:
        await runner.cleanup()


@pytest.fixture(autouse=True)
def _quiet(monkeypatch, tmp_path):
    monkeypatch.setattr(file_helpers, "get_download_path", lambda: tmp_path)
    monkeypatch.setattr(dc.sse_manager, "broadcast_message", AsyncMock())
    monkeypatch.setattr(dc.db_async, "commit", AsyncMock())
    monkeypatch.setattr(dc.db_async, "refresh", AsyncMock())
    monkeypatch.setattr(dc, "send_telegram_notification", MagicMock())
    monkeypatch.setattr(dc, "send_telegram_start_notification", MagicMock())
    monkeypatch.setattr(dc, "STREAM_INCOMPLETE_RETRY_BACKOFF_SEC", (0, 0, 0))
    monkeypatch.setattr(file_helpers, "_RENAME_WAIT_SEC", 0)


def request_for(url, **extra):
    return SimpleNamespace(**{**dict(
        id=next(IDS), url=url, original_url=url, file_name="a.bin", file_size="", save_path=None,
        status=StatusEnum.downloading, downloaded_size=0, total_size=0, error=None, failure_kind=None,
        attempt_count=0, attempts_json=None, next_retry_at=None, started_at=None, finished_at=None,
        use_proxy=False, mirror_urls=None, password=None), **extra})


async def fetch(req):
    await dc.DownloadCore()._download_file_directly(req, MagicMock(), req.url)


def assert_intact(req, data=DATA):
    assert req.status == StatusEnum.done
    assert hashlib.sha256(open(req.save_path, "rb").read()).digest() == hashlib.sha256(data).digest()


def partial(tmp_path, content):
    part = tmp_path / "a.bin.part"
    part.write_bytes(content)
    return str(part)


@pytest.mark.asyncio
async def test_many_drops_still_give_the_exact_file(serve):
    server = Server(cuts=[500_000] * 9)
    req = request_for(await serve(server))
    await fetch(req)
    assert_intact(req)
    assert len(server.starts) >= 10


@pytest.mark.asyncio
async def test_a_silent_connection_is_dropped_and_resumed(serve, monkeypatch):
    monkeypatch.setattr(dc, "TRANSFER_TIMEOUT", dc.aiohttp.ClientTimeout(total=None, sock_read=0.3))
    server = Server(cuts=[2_000_000], stall=True)
    req = request_for(await serve(server))
    await fetch(req)
    assert_intact(req)
    assert server.starts[1] > 0


@pytest.mark.asyncio
async def test_a_part_of_another_file_is_thrown_away(serve, tmp_path):
    req = request_for(await serve(Server()), save_path=partial(tmp_path, OTHER[:3_000_000]))
    await fetch(req)
    assert_intact(req)


@pytest.mark.asyncio
async def test_a_tail_zeroed_by_a_power_cut_keeps_the_good_bytes(serve, tmp_path, monkeypatch):
    monkeypatch.setattr(file_helpers, "RESUME_BACKTRACK", 1024 * 1024)
    server = Server()
    req = request_for(await serve(server), save_path=partial(tmp_path, DATA[:3_000_000] + bytes(200_000)))
    await fetch(req)
    assert_intact(req)
    assert server.starts[-1] > 2_000_000


@pytest.mark.asyncio
async def test_a_complete_part_is_only_finished(serve, tmp_path):
    server = Server()
    req = request_for(await serve(server), save_path=partial(tmp_path, DATA))
    await fetch(req)
    assert_intact(req)
    assert server.starts == [SIZE - RESUME_OVERLAP]


@pytest.mark.asyncio
async def test_a_server_without_ranges_starts_over(serve, tmp_path):
    req = request_for(await serve(Server(ranges=False)), save_path=partial(tmp_path, OTHER[:2_000_000]))
    await fetch(req)
    assert_intact(req)


@pytest.mark.asyncio
async def test_a_wrong_range_start_is_refused_and_the_part_kept(serve, tmp_path):
    req = request_for(await serve(Server(shift=10)), save_path=partial(tmp_path, DATA[:2_000_000]))
    with pytest.raises(Exception, match="이어받기 위치"):
        await fetch(req)
    assert open(req.save_path, "rb").read() == DATA[:2_000_000]
    assert req.failure_kind == KIND_TRANSIENT


@pytest.mark.asyncio
async def test_a_finished_file_is_never_cut(serve, tmp_path):
    kept = tmp_path / "a.bin"
    kept.write_bytes(OTHER[:2_000_000])
    req = request_for(await serve(Server()), save_path=str(kept))
    with pytest.raises(Exception):
        await fetch(req)
    assert kept.read_bytes() == OTHER[:2_000_000]


@pytest.mark.asyncio
async def test_same_name_at_the_same_time_makes_two_files(serve):
    a, b = request_for(await serve(Server())), request_for(await serve(Server(data=OTHER)))
    await asyncio.gather(fetch(a), fetch(b))
    assert a.save_path != b.save_path
    assert_intact(a)
    assert_intact(b, OTHER)


@pytest.mark.asyncio
async def test_two_rows_holding_one_path_are_separated(serve, tmp_path):
    shared = str(tmp_path / "a.bin.part")
    a = request_for(await serve(Server()), save_path=shared)
    b = request_for(await serve(Server(data=OTHER)), save_path=shared)
    await asyncio.gather(fetch(a), fetch(b))
    assert_intact(a)
    assert_intact(b, OTHER)


@pytest.mark.asyncio
async def test_a_file_that_appeared_meanwhile_is_not_replaced(tmp_path):
    (tmp_path / "a.bin").write_bytes(b"mine")
    final = await file_helpers.finish_part(partial(tmp_path, b"new"))
    assert (tmp_path / "a.bin").read_bytes() == b"mine"
    assert final.endswith("a(1).bin")


@pytest.mark.asyncio
async def test_a_locked_file_is_renamed_once_it_is_free(tmp_path, monkeypatch):
    real, tries = os.rename, []

    def rename(src, dst):
        tries.append(dst)
        if len(tries) < 3:
            raise PermissionError(errno.EACCES, "in use")
        real(src, dst)

    monkeypatch.setattr(file_helpers.os, "rename", rename)
    assert (await file_helpers.finish_part(partial(tmp_path, b"new"))).endswith("a.bin")


@pytest.mark.asyncio
async def test_a_file_that_stays_locked_is_not_called_done(serve, monkeypatch):
    def rename(*_):
        raise PermissionError(errno.EACCES, "in use")

    monkeypatch.setattr(file_helpers.os, "rename", rename)
    req = request_for(await serve(Server()))
    with pytest.raises(Exception, match="이름을 바꾸지"):
        await fetch(req)
    assert req.status == StatusEnum.failed
    assert os.path.getsize(req.save_path) == SIZE


@pytest.mark.asyncio
async def test_no_room_fails_before_writing(serve, monkeypatch):
    monkeypatch.setattr(file_helpers.shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(10, 9, 1))
    req = request_for(await serve(Server()))
    with pytest.raises(Exception, match="디스크 용량"):
        await fetch(req)
    assert not os.path.exists(req.save_path)
    assert "공간" in req.error and req.next_retry_at is None


@pytest.mark.asyncio
async def test_offline_waits_without_spending_retries(serve, monkeypatch):
    answers = iter([False, False, True])

    async def online(*_):
        return next(answers, True)

    monkeypatch.setattr(dc, "is_online", online)
    monkeypatch.setattr(dc, "OFFLINE_POLL_SEC", 0)
    monkeypatch.setattr(dc, "STREAM_INCOMPLETE_RETRY_BACKOFF_SEC", ())
    req = request_for(await serve(Server(cuts=[1_000_000])))
    await fetch(req)
    assert_intact(req)


@pytest.mark.asyncio
async def test_is_online_believes_the_target(serve, monkeypatch):
    monkeypatch.setattr(connectivity, "_ANCHORS", ())
    url = await serve(Server())
    assert await connectivity.is_online("127.0.0.1", int(url.split(":")[2].split("/")[0]))
    assert not await connectivity.is_online("127.0.0.1", 1)


@pytest.mark.parametrize("text, kind", [
    ("전송이 중간에 끊겼습니다 (1/2 bytes)", KIND_TRANSIENT), ("TimeoutError", KIND_TRANSIENT),
    ("Server disconnected", KIND_TRANSIENT), (file_helpers.DISK_FULL, KIND_UNKNOWN),
    ("[Errno 28] No space left on device", KIND_UNKNOWN),
])
def test_line_failures_are_named(text, kind):
    verdict = classify_error("다운로드", text)
    assert verdict.kind == kind
    assert "분류하지 못했습니다" not in verdict.summary


def test_resume_rules():
    assert resume_offset(1000) == 1000
    assert resume_offset(10 * RESUME_OVERLAP) == 9 * RESUME_OVERLAP
    assert content_range_start("bytes 5-9/10") == 5
    assert content_range_start("bytes */10") is None


@pytest.mark.parametrize("desktop, expected", [("1", StatusEnum.pending), ("0", StatusEnum.stopped)])
@pytest.mark.asyncio
async def test_restart_carries_on_only_in_the_desktop_app(monkeypatch, desktop, expected):
    monkeypatch.setenv("OC_DESKTOP", desktop)
    row = SimpleNamespace(status=StatusEnum.downloading, error=None, next_retry_at=None)
    monkeypatch.setattr(ds, "SessionLocal", MagicMock())
    monkeypatch.setattr(ds.db_async, "all_rows", AsyncMock(side_effect=[[row], [], []]))
    monkeypatch.setattr(ds.db_async, "commit", AsyncMock())
    monkeypatch.setattr(ds.sse_manager, "broadcast_message", AsyncMock())
    service = ds.DownloadService()
    service._start_pending_downloads_after_restart = AsyncMock()
    await service._reset_all_downloads()
    assert row.status == expected
