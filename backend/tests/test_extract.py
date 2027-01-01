# -*- coding: utf-8 -*-
"""Archives are unpacked with the real 7-Zip, from fixtures made with the real RAR."""
import asyncio
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
import pytest_asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes import history
from core import archives
from core.archives import ArchiveError, Job, has_gap, volume_of, volumes_on_disk
from core.db import SessionLocal, engine
from core.models import Base, DownloadRequest, StatusEnum
from services import extract_service as es

FIXTURES = Path(__file__).parent / "data" / "archives"
TOOL = archives.find_7zip()
needs_7zip = pytest.mark.skipif(not TOOL, reason="7-Zip is not installed (set OC_7ZIP_DIR)")


@pytest.mark.parametrize("name, kind, index, title", [
    ("Game.part01.rar", "part", 1, "Game"), ("Game.PART2.RAR", "part", 2, "Game"),
    ("a.b.7z.003", "number", 3, "a.b"), ("a.zip.001", "number", 1, "a"),
    ("a.rar", "rar", 1, "a"), ("a.r00", "rar", 2, "a"), ("a.zip", "zip", 0, "a"), ("a.z01", "zip", 1, "a"),
    ("a.7z", "7z", 0, "a"),
])
def test_volume_names(name, kind, index, title):
    volume = volume_of(name)
    assert (volume.key[0], volume.index, volume.title) == (kind, index, title)


@pytest.mark.parametrize("name", ["a.nsp", "a.iso", "a.apk", "a.rar.txt", "a.part1.zip.nsp", "rar", "a.001"])
def test_other_files_are_not_archives(name):
    assert volume_of(name) is None


def test_gaps():
    assert has_gap({2, 3}) and has_gap({1, 3}) and has_gap(set())
    assert not has_gap({1, 2, 3}) and not has_gap({0}) and not has_gap({0, 1, 2})


def take(folder, *names):
    for name in names:
        shutil.copy(FIXTURES / name, folder / name)
    return folder / names[0]


def left_in(folder):
    return sorted(p.name for p in folder.iterdir())


@needs_7zip
def test_a_split_archive_comes_out_whole(tmp_path):
    first = take(tmp_path, "set.part1.rar", "set.part2.rar", "set.part3.rar")
    seen = []
    out = Job(on_progress=seen.append).unpack(first, tmp_path, "set", [])
    assert out == tmp_path / "game"
    assert (out / "rom.bin").stat().st_size == 9000 and (out / "설명.txt").read_text() == "hello"
    assert left_in(tmp_path) == ["game", "set.part1.rar", "set.part2.rar", "set.part3.rar"]


@needs_7zip
def test_a_missing_last_volume_leaves_nothing_behind(tmp_path):
    first = take(tmp_path, "set.part1.rar", "set.part2.rar")
    with pytest.raises(ArchiveError) as caught:
        Job().unpack(first, tmp_path, "set", [])
    assert caught.value.reason == archives.MISSING_VOLUME
    assert left_in(tmp_path) == ["set.part1.rar", "set.part2.rar"]


@needs_7zip
@pytest.mark.parametrize("name", ["body.rar", "head.rar"])
def test_the_password_is_found_in_the_list(tmp_path, name):
    archive = take(tmp_path, name)
    out = Job().unpack(archive, tmp_path, "x", ["wrong", "ziperto.com"])
    assert (out / "rom.bin").stat().st_size == 9000
    with pytest.raises(ArchiveError) as caught:
        Job().unpack(archive, tmp_path, "x", ["wrong"])
    assert caught.value.reason == archives.WRONG_PASSWORD
    assert left_in(tmp_path) == sorted([name, "game"])


@needs_7zip
def test_a_damaged_archive_leaves_nothing_behind(tmp_path):
    archive = take(tmp_path, "body.rar")
    data = bytearray(archive.read_bytes())
    data[4000:4100] = bytes(100)
    archive.write_bytes(data)
    with pytest.raises(ArchiveError) as caught:
        Job().unpack(archive, tmp_path, "x", ["ziperto.com"])
    assert caught.value.reason == archives.DAMAGED
    assert left_in(tmp_path) == ["body.rar"]


@needs_7zip
def test_loose_files_get_a_folder_and_nothing_is_replaced(tmp_path):
    with zipfile.ZipFile(tmp_path / "v1.2.zip", "w") as made:
        made.writestr("a.txt", "a")
        made.writestr("@b.txt", "b")
    (tmp_path / "v1.2").mkdir()
    (tmp_path / "v1.2" / "mine.txt").write_text("mine")
    out = Job().unpack(tmp_path / "v1.2.zip", tmp_path, "v1.2", [])
    assert out != tmp_path / "v1.2" and left_in(out) == ["@b.txt", "a.txt"]
    assert left_in(tmp_path / "v1.2") == ["mine.txt"]


@needs_7zip
def test_a_zip_cannot_write_outside_its_folder(tmp_path):
    inside = tmp_path / "downloads"
    inside.mkdir()
    with zipfile.ZipFile(inside / "evil.zip", "w") as made:
        made.writestr("../../escaped.txt", "x")
        made.writestr("ok.txt", "x")
    try:
        Job().unpack(inside / "evil.zip", inside, "evil", [])
    except ArchiveError:
        pass
    assert left_in(tmp_path) == ["downloads"]
    assert not (tmp_path.parent / "escaped.txt").exists()


@needs_7zip
def test_korean_names_without_a_utf8_mark(tmp_path):
    path = tmp_path / "kr.zip"
    with zipfile.ZipFile(path, "w") as made:
        made.writestr("AAAA.txt", "x")
        made.writestr("b.txt", "y")
    path.write_bytes(path.read_bytes().replace(b"AAAA", "한글".encode("cp949")))
    assert archives._legacy_zip_encoding(path) == "cp949"
    if archives.sys.platform != "win32":  # Windows itself decides there
        assert left_in(Job().unpack(path, tmp_path, "kr", [])) == ["b.txt", "한글.txt"]


@needs_7zip
def test_no_room_is_told_before_writing(tmp_path, monkeypatch):
    first = take(tmp_path, "set.part1.rar", "set.part2.rar", "set.part3.rar")
    monkeypatch.setattr(archives.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(1, 1, 100))
    with pytest.raises(ArchiveError) as caught:
        Job().unpack(first, tmp_path, "set", [])
    assert caught.value.reason == archives.NO_SPACE


@needs_7zip
def test_a_cancelled_job_cleans_up(tmp_path):
    first = take(tmp_path, "set.part1.rar", "set.part2.rar", "set.part3.rar")
    job = Job()
    job.cancel()
    with pytest.raises(ArchiveError) as caught:
        job.unpack(first, tmp_path, "set", [])
    assert caught.value.reason == archives.CANCELLED
    assert len(left_in(tmp_path)) == 3


@pytest_asyncio.fixture
async def service(tmp_path, monkeypatch):
    Base.metadata.create_all(engine)
    with SessionLocal() as db:
        db.query(DownloadRequest).delete()
        db.commit()
    config = {"auto_extract": True}
    monkeypatch.setattr(es, "get_config", lambda: config)
    monkeypatch.setattr(es, "get_download_path", lambda: tmp_path)
    made = es.ExtractService()
    made.config = config
    await made.start()
    yield made
    await made.stop()


def add(folder, name, status=StatusEnum.done, **extra):
    with SessionLocal() as db:
        suffix = "" if status == StatusEnum.done else ".part"
        row = DownloadRequest(url="https://x.test/" + name, file_name=name, status=status,
                              save_path=str(folder / (name + suffix)), **extra)
        db.add(row)
        db.commit()
        return row.id


def row(row_id):
    with SessionLocal() as db:
        found = db.get(DownloadRequest, row_id)
        return found.extract_state, found.extract_note, found.extract_path


async def settled(row_id, *states):
    limit = time.monotonic() + 20
    while time.monotonic() < limit:
        if row(row_id)[0] in states:
            return row(row_id)
        await asyncio.sleep(0.02)
    raise AssertionError(row(row_id))


@needs_7zip
@pytest.mark.asyncio
async def test_a_set_waits_for_its_last_volume_in_any_order(service, tmp_path):
    take(tmp_path, "set.part3.rar")
    third = add(tmp_path, "set.part3.rar")
    first = add(tmp_path, "set.part1.rar", StatusEnum.downloading)
    second = add(tmp_path, "set.part2.rar", StatusEnum.stopped)
    service.download_finished(third)
    await settled(third, es.WAITING)

    def arrived(row_id, name):
        take(tmp_path, name)
        with SessionLocal() as db:
            found = db.get(DownloadRequest, row_id)
            found.status, found.save_path = StatusEnum.done, str(tmp_path / name)
            db.commit()
        service.download_finished(row_id)
    arrived(first, "set.part1.rar")
    await settled(first, es.WAITING)
    assert row(third)[0] is None  # one set, one line in the list
    arrived(second, "set.part2.rar")
    assert await settled(first, es.DONE, es.FAILED) == (es.DONE, None, str(tmp_path / "game"))
    assert row(second)[0] is None and not (tmp_path / "game(1)").exists()


@needs_7zip
@pytest.mark.asyncio
async def test_an_old_failure_of_a_volume_we_have_does_not_hold_the_set(service, tmp_path):
    names = ["set.part1.rar", "set.part2.rar", "set.part3.rar"]
    take(tmp_path, *names)
    ids = [add(tmp_path, name) for name in names]
    add(tmp_path, "set.part2.rar", StatusEnum.failed)
    service.download_finished(ids[2])
    await settled(ids[0], es.DONE)


@needs_7zip
@pytest.mark.asyncio
async def test_a_volume_that_failed_for_good_ends_the_wait(service, tmp_path):
    take(tmp_path, "set.part1.rar", "set.part2.rar", "set.part3.rar")
    first = add(tmp_path, "set.part1.rar")
    extra = add(tmp_path, "set.part4.rar", StatusEnum.downloading)
    service.download_finished(first)
    await settled(first, es.WAITING)
    with SessionLocal() as db:
        db.get(DownloadRequest, extra).status = StatusEnum.failed
        db.commit()
    service.recheck()
    await settled(first, es.DONE)  # the set never had a fourth volume


@needs_7zip
@pytest.mark.asyncio
async def test_a_set_that_lacks_a_volume_says_so_until_it_arrives(service, tmp_path):
    take(tmp_path, "set.part1.rar", "set.part3.rar")
    first = add(tmp_path, "set.part1.rar")
    service.download_finished(first)
    assert (await settled(first, es.FAILED))[1] == archives.MISSING_VOLUME
    take(tmp_path, "set.part2.rar")
    service.download_finished(add(tmp_path, "set.part2.rar"))
    await settled(first, es.DONE)


@needs_7zip
@pytest.mark.asyncio
async def test_password_asked_then_given_then_the_archive_removed(service, tmp_path):
    take(tmp_path, "head.rar")
    row_id = add(tmp_path, "head.rar")
    service.download_finished(row_id)
    assert (await settled(row_id, es.FAILED))[1] == archives.WRONG_PASSWORD
    service.config["delete_archives_after_extract"] = True
    await asyncio.sleep(0.05)
    assert service.request(row_id, "ziperto.com")
    await settled(row_id, es.DONE)
    assert left_in(tmp_path) == ["game"]


@needs_7zip
@pytest.mark.asyncio
async def test_the_password_list_is_used(service, tmp_path):
    service.config["archive_passwords"] = "nope\n ziperto.com \n"
    take(tmp_path, "body.rar")
    row_id = add(tmp_path, "body.rar")
    service.download_finished(row_id)
    await settled(row_id, es.DONE)


@pytest.mark.asyncio
async def test_nothing_happens_when_it_is_off_or_not_an_archive(service, tmp_path):
    (tmp_path / "a.nsp").write_bytes(b"x")
    plain = add(tmp_path, "a.nsp")
    service.download_finished(plain)
    assert service.request(plain) is False
    service.config["auto_extract"] = False
    take(tmp_path, "body.rar")
    row_id = add(tmp_path, "body.rar")
    service.download_finished(row_id)
    await asyncio.sleep(0.2)
    assert row(plain)[0] is None and row(row_id)[0] is None


@needs_7zip
@pytest.mark.asyncio
async def test_a_run_cut_off_by_a_crash_starts_again(service, tmp_path):
    await service.stop()
    (tmp_path / f"{archives.WORK_PREFIX}dead").mkdir()
    take(tmp_path, "set.part1.rar", "set.part2.rar", "set.part3.rar")
    row_id = add(tmp_path, "set.part1.rar", extract_state=es.RUNNING)
    await service.start()
    await settled(row_id, es.DONE)
    assert not list(tmp_path.glob(f"{archives.WORK_PREFIX}*"))


@pytest.mark.asyncio
async def test_without_7zip_the_row_says_so(service, tmp_path, monkeypatch):
    monkeypatch.setattr(es, "find_7zip", lambda: None)
    take(tmp_path, "body.rar")
    row_id = add(tmp_path, "body.rar")
    service.download_finished(row_id)
    assert (await settled(row_id, es.FAILED))[1] == archives.NO_TOOL
    await asyncio.sleep(0.05)


@needs_7zip
def test_numbered_7z_volumes(tmp_path):
    (tmp_path / "rom.bin").write_bytes(bytes(range(256)) * 40)
    subprocess.run([TOOL, "a", "-v4k", "-mx0", "-bso0", str(tmp_path / "n.7z"), str(tmp_path / "rom.bin")], check=True)
    (tmp_path / "rom.bin").unlink()
    found = volumes_on_disk(tmp_path, volume_of("n.7z.001").key)
    assert sorted(found) == [1, 2, 3]
    assert Job().unpack(found[1], tmp_path, "n", []).read_bytes() == bytes(range(256)) * 40
    found[3].unlink()
    with pytest.raises(ArchiveError) as caught:
        Job().unpack(found[1], tmp_path, "n", [])
    assert caught.value.reason == archives.MISSING_VOLUME


@pytest.mark.asyncio
async def test_both_lists_carry_the_state(service, tmp_path):
    app = FastAPI()
    app.include_router(history.router)
    add(tmp_path, "a.rar", original_url="https://given.test/1", extract_state=es.FAILED, extract_note=archives.WRONG_PASSWORD)
    row_of = TestClient(app).get("/api/downloads/completed?page=1&page_size=50").json()["downloads"][0]
    assert row_of["original_url"] == "https://given.test/1"
    assert row_of["save_path"] == str(tmp_path / "a.rar")
    assert (row_of["extract_state"], row_of["extract_note"], row_of["extract_path"]) == ("failed", "password", None)
