# -*- coding: utf-8 -*-
"""Unpacks finished downloads, one archive at a time.

A split archive is unpacked when its last volume arrives. The state lives on one
row, the volume that opens the archive, so the list shows one result per set.
Everything here runs on a thread of its own: unpacking takes minutes and must
hold up neither the event loop nor the pools the downloads use.
"""
import asyncio
import datetime
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional

from sqlalchemy import or_

from core.archives import (
    CANCELLED, MISSING_VOLUME, NO_TOOL, ArchiveError, Job, clear_leftovers, find_7zip, has_gap,
    volume_of, volumes_on_disk,
)
from core.config import get_config, get_download_path
from core.db import SessionLocal
from core.models import DownloadRequest, StatusEnum
from services.sse_manager import sse_manager
from utils.file_helpers import PART_SUFFIX, disk_file_name

WAITING, QUEUED, RUNNING, DONE, FAILED = "waiting", "queued", "running", "done", "failed"


def _expected_name(req) -> str:
    """The name a row has, or will have, on disk."""
    if req.save_path:
        return Path(req.save_path).name.removesuffix(PART_SUFFIX)
    return disk_file_name(req.file_name) if req.file_name else ""


class ExtractService:
    def __init__(self):
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._pool: Optional[ThreadPoolExecutor] = None
        self._jobs: Dict[int, Job] = {}

    async def start(self):
        self._loop = asyncio.get_running_loop()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="extract")
        self._pool.submit(self._guard, self._recover)

    async def stop(self):
        pool, self._pool = self._pool, None
        if not pool:
            return
        # The rows stay queued or running, so the next start takes them up again.
        for job in list(self._jobs.values()):
            job.cancel()
        await asyncio.to_thread(pool.shutdown, wait=True, cancel_futures=True)

    def _guard(self, work, *args) -> None:
        """A pool swallows exceptions; this row must not take the next one along."""
        try:
            work(*args)
        except Exception as error:
            print(f"[ERROR] 압축 풀기 작업 오류: {type(error).__name__}: {error}")

    def _recover(self) -> None:
        try:
            clear_leftovers(get_download_path())
        except OSError as error:  # an unplugged drive must not keep the rows from being tried
            print(f"[WARNING] 다운로드 폴더를 정리하지 못했습니다: {error}")
        with SessionLocal() as db:
            rows = db.query(DownloadRequest.id).filter(
                DownloadRequest.extract_state.in_([QUEUED, RUNNING])).all()
        for (row_id,) in rows:
            self._enqueue(row_id, "")

    def download_finished(self, req_id: int) -> None:
        """Called for every finished file; most are not archives."""
        if self._pool and get_config().get("auto_extract"):
            self._pool.submit(self._guard, self._consider, req_id)

    def request(self, req_id: int, password: str = "") -> bool:
        """The user asked for it. False when the row is not an archive."""
        with SessionLocal() as db:
            req = db.get(DownloadRequest, req_id)
            opener = self._opener(db, req) if req else None
            if not opener or not self._pool:
                return False
            opener_id = opener.id
        if opener_id not in self._jobs:
            self._set(opener_id, QUEUED)
            self._enqueue(opener_id, password)
        return True

    def cancel(self, req_id: int) -> None:
        with SessionLocal() as db:
            req = db.get(DownloadRequest, req_id)
            opener = self._opener(db, req) if req else None
            opener_id = opener.id if opener else req_id
        job = self._jobs.get(opener_id)
        if job:
            job.cancel()

    def _enqueue(self, req_id: int, password: str) -> None:
        self._jobs[req_id] = Job(on_progress=lambda percent: self._send(
            {"id": req_id, "extract_state": RUNNING, "extract_progress": percent}))
        self._pool.submit(self._guard, self._extract, req_id, password)

    def _opener(self, db, req):
        """The row of the volume that opens this archive, or ``None``."""
        volume = volume_of(Path(req.save_path).name) if req.save_path else None
        if not volume:
            return None
        found = volumes_on_disk(Path(req.save_path).parent, volume.key)
        if not found:
            return req
        first = str(found[min(found)])
        return db.query(DownloadRequest).filter(
            DownloadRequest.save_path == first, DownloadRequest.status == StatusEnum.done,
        ).order_by(DownloadRequest.id.desc()).first() or req

    def _still_coming(self, db, volume, found) -> bool:
        """Whether a volume we do not have is being downloaded or will be.

        A row that failed for good does not count. The archive itself knows
        whether that volume was needed, and "a part is missing" helps more than
        waiting for ever.
        """
        rows = db.query(DownloadRequest).filter(
            DownloadRequest.status != StatusEnum.done,
            or_(DownloadRequest.status != StatusEnum.failed, DownloadRequest.next_retry_at.isnot(None)),
        ).all()
        for row in rows:
            other = volume_of(_expected_name(row))
            if other and other.key == volume.key and other.index not in found:
                return True
        return False

    def recheck(self) -> None:
        """Look again at waiting sets: their last volume may have failed or been deleted."""
        if self._pool:
            self._pool.submit(self._guard, self._recheck)

    def _recheck(self) -> None:
        with SessionLocal() as db:
            rows = db.query(DownloadRequest.id).filter(DownloadRequest.extract_state == WAITING).all()
        for (row_id,) in rows:
            self._consider(row_id)

    def _consider(self, req_id: int) -> None:
        """A file arrived. Unpack it once its set is whole."""
        with SessionLocal() as db:
            req = db.get(DownloadRequest, req_id)
            volume = volume_of(Path(req.save_path).name) if req and req.save_path else None
            if not volume:
                return
            found = volumes_on_disk(Path(req.save_path).parent, volume.key)
            opener_id = self._opener(db, req).id
            waiting = self._still_coming(db, volume, found)
            # The set's state moves to its opening volume once that one is here.
            members = [str(path) for path in found.values()]
            stale = [row.id for row in db.query(DownloadRequest).filter(
                DownloadRequest.save_path.in_(members), DownloadRequest.extract_state.isnot(None),
                DownloadRequest.id != opener_id)]
            unchanged = waiting and opener_id == req_id and req.extract_state == WAITING
        for row_id in stale:
            self._set(row_id, None)
        if unchanged or opener_id in self._jobs:
            return
        self._set(opener_id, WAITING if waiting else QUEUED)
        if not waiting:
            self._enqueue(opener_id, "")

    def _passwords(self, db, found, req, given: str) -> List[str]:
        rows = db.query(DownloadRequest.password).filter(
            DownloadRequest.save_path.in_([str(path) for path in found.values()])).all()
        known = (get_config().get("archive_passwords") or "").splitlines()
        candidates = [given, req.password, *(password for (password,) in rows), *(line.strip() for line in known)]
        return list(dict.fromkeys(filter(None, candidates)))

    def _extract(self, req_id: int, given: str) -> None:
        job = self._jobs[req_id]
        try:
            with SessionLocal() as db:
                req = db.get(DownloadRequest, req_id)
                if not req:
                    return
                opener = Path(req.save_path)
                volume = volume_of(opener.name)
                found = volumes_on_disk(opener.parent, volume.key)
                passwords = self._passwords(db, found, req, given)
            self._set(req_id, RUNNING)
            if not find_7zip():
                raise ArchiveError(NO_TOOL)
            if has_gap(found):
                raise ArchiveError(MISSING_VOLUME)
            result = job.unpack(found[min(found)], opener.parent, volume.title, passwords)
        except ArchiveError as error:
            if not self._pool:
                return  # closing down; the row keeps its state for the next start
            if error.reason == CANCELLED:
                self._set(req_id, None)
                return
            print(f"[WARNING] 압축 풀기 실패 id={req_id}: {error.reason} {error}")
            self._set(req_id, FAILED, note=error.reason)
        except Exception as error:
            # Whatever it was, the row must not keep saying "unpacking".
            print(f"[ERROR] 압축 풀기 실패 id={req_id}: {type(error).__name__}: {error}")
            self._set(req_id, FAILED, note="write_failed")
        else:
            print(f"[LOG] 압축 풀기 완료 id={req_id}: {result}")
            if get_config().get("delete_archives_after_extract"):
                for path in found.values():
                    path.unlink(missing_ok=True)
            self._set(req_id, DONE, path=str(result))
        finally:
            del self._jobs[req_id]

    def _set(self, req_id: int, state: Optional[str], note: str = None, path: str = None) -> None:
        with SessionLocal() as db:
            req = db.get(DownloadRequest, req_id)
            if not req:
                return
            req.extract_state, req.extract_note, req.extract_path = state, note, path
            name = req.file_name
            db.commit()
        self._send({"id": req_id, "filename": name, "extract_state": state, "extract_note": note,
                    "extract_path": path, "at": datetime.datetime.now().isoformat()})

    def _send(self, data: dict) -> None:
        loop = self._loop
        if loop and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(sse_manager.broadcast_message("extract_update", data), loop)


extract_service = ExtractService()
