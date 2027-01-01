# -*- coding: utf-8 -*-
"""What happens when something nobody planned for goes wrong."""
import asyncio
import gc
import sqlite3
import threading

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine

from api.routes import settings
from core import background, config, db
from core.error_messages import classify_error


@pytest.mark.asyncio
async def test_a_task_nobody_awaits_finishes_and_reports(capsys):
    done = []

    async def work():
        await asyncio.sleep(0.01)
        gc.collect()
        done.append(1)
        raise ValueError("잃어버리면 안 되는 오류")
    background.spawn(work())
    gc.collect()
    await asyncio.sleep(0.05)
    assert done and "잃어버리면 안 되는 오류" in capsys.readouterr().out
    assert not background._tasks


@pytest.mark.asyncio
async def test_errors_in_callbacks_and_threads_are_logged(capsys, monkeypatch):
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    loop = asyncio.get_running_loop()
    background.watch_everything(loop)
    loop.call_soon(lambda: 1 / 0)
    thread = threading.Thread(target=lambda: [][1])
    thread.start()
    thread.join()
    await asyncio.sleep(0.01)
    out = capsys.readouterr().out
    assert "ZeroDivisionError" in out and "IndexError" in out


def use(monkeypatch, path):
    monkeypatch.setattr(db, "DB_PATH", path)
    monkeypatch.setattr(db, "engine", create_engine(f"sqlite:///{path}"))


def test_a_broken_database_is_kept_and_replaced(monkeypatch, tmp_path):
    path = tmp_path / "downloads.db"
    path.write_bytes(b"this is not sqlite" * 400)
    use(monkeypatch, path)
    assert db.set_broken_database_aside() is True
    kept = list(tmp_path.glob("downloads.broken-*.db"))
    assert len(kept) == 1 and kept[0].read_bytes().startswith(b"this is not")
    assert db.set_broken_database_aside() is False


def test_a_good_database_is_left_alone(monkeypatch, tmp_path):
    path = tmp_path / "downloads.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE a (b)")
    use(monkeypatch, path)
    assert db.set_broken_database_aside() is False
    assert [p.name for p in tmp_path.iterdir()] == ["downloads.db"]


@pytest.fixture
def settings_file(monkeypatch, tmp_path):
    path = tmp_path / "config.json"
    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(config, "CONFIG_FILE", path)
    monkeypatch.delenv("DOWNLOAD_PATH", raising=False)
    return path


@pytest.mark.parametrize("broken", [b"", b'{"theme": ', b"[1, 2]", b"null", b"\xff\xfe\x00bad"])
def test_settings_that_cannot_be_read_are_kept_before_a_save(settings_file, broken):
    settings_file.write_bytes(broken)
    assert config.get_config()["language"] == "ko"
    assert settings_file.read_bytes() == broken
    assert config.save_config({"theme": "dark"}) is True
    assert config.get_config()["theme"] == "dark"
    kept = list(settings_file.parent.glob("config.broken-*.json"))
    assert len(kept) == 1 and kept[0].read_bytes() == broken


def test_a_save_that_cannot_be_written_is_not_called_saved(settings_file, monkeypatch):
    def refuse(*_args):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(config, "_atomic_write_json", refuse)
    with pytest.raises(HTTPException) as caught:
        settings.update_settings_endpoint({"theme": "dark"}, None)
    assert caught.value.status_code == 500 and "저장하지 못했습니다" in caught.value.detail


def test_a_folder_that_cannot_be_used_is_refused_and_not_stored(settings_file, tmp_path):
    (tmp_path / "file").write_text("x")
    with pytest.raises(HTTPException) as caught:
        settings.update_settings_endpoint({"download_path": str(tmp_path / "file" / "sub")}, None)
    assert caught.value.status_code == 400
    assert config.get_config()["download_path"] == config.DEFAULT_CONFIG["download_path"]
    settings.update_settings_endpoint({"download_path": str(tmp_path / "new")}, None)
    assert config.get_download_path() == tmp_path / "new"


@pytest.mark.parametrize("raw, expected", [
    ("[WinError 3] 지정된 경로를 찾을 수 없습니다: 'E:\\\\down'", "저장 위치를 찾을 수 없습니다"),
    ("[Errno 13] Permission denied: '/x/y.part'", "저장 위치에 쓸 수 없습니다"),
    ("[WinError 112] 디스크 공간이 부족합니다", "공간이 모자랍니다"),
    ("[WinError 32] 다른 프로세스가 파일을 사용 중", "다른 프로그램이"),
    ("[Errno 5] Input/output error", "저장 장치가 오류를"),
    ("[Errno -2] Name or service not known", ""),
])
def test_trouble_with_the_disk_is_named(raw, expected):
    summary = classify_error("download", raw).summary
    assert expected in summary
    assert expected or "저장" not in summary
