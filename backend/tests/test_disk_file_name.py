# -*- coding: utf-8 -*-
"""The name a download is saved under."""

import os

from utils.file_helpers import MAX_FILE_NAME_BYTES, PART_SUFFIX, disk_file_name, generate_file_path


def test_percent_encoded_name_is_saved_decoded():
    # Saved on 2026-12-24 as "Wild%20Park%20Manager%20[...].rar".
    name = "Wild%20Park%20Manager%20[0100CFF010202800][v196608][1.30][UPD].rar"

    assert disk_file_name(name) == "Wild Park Manager [0100CFF010202800][v196608][1.30][UPD].rar"


def test_percent_sign_in_an_ordinary_name_is_kept():
    assert disk_file_name("Save 100%20 Complete.rar") == "Save 100%20 Complete.rar"
    assert disk_file_name("100%.rar") == "100%.rar"


def test_encoding_that_is_not_text_is_kept_as_it_is():
    assert disk_file_name("game%FF%FE.rar") == "game%FF%FE.rar"
    assert disk_file_name("game%00.rar") == "game%00.rar"


def test_decoded_path_separator_cannot_leave_the_download_folder():
    assert disk_file_name("..%2F..%2Fetc%2Fpasswd") == ".._.._etc_passwd"


def test_long_name_is_cut_to_fit_and_keeps_its_extension():
    # 2026-11-11: a 300-character token failed with "File name too long".
    saved = disk_file_name("가" * 200 + ".rar")

    assert saved.endswith(".rar")
    assert len(saved.encode("utf-8")) <= MAX_FILE_NAME_BYTES
    assert saved.startswith("가" * 50)


def test_long_split_archive_parts_stay_distinct():
    first = disk_file_name("x" * 300 + ".part1.rar")
    second = disk_file_name("x" * 300 + ".part2.rar")

    assert first.endswith(".part1.rar") and second.endswith(".part2.rar")
    assert len(first.encode("utf-8")) <= MAX_FILE_NAME_BYTES


def test_name_that_is_only_dots_cannot_point_at_a_folder(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.file_helpers.get_download_path", lambda: tmp_path)

    assert disk_file_name("%2E") == "%2E"
    assert disk_file_name("%20") == "%20"
    for name in (".", "..", "", " "):
        assert disk_file_name(name) == "download"
        assert os.path.dirname(generate_file_path(name)) == str(tmp_path)


def test_long_name_without_an_extension_can_be_created(tmp_path, monkeypatch):
    monkeypatch.setattr("utils.file_helpers.get_download_path", lambda: tmp_path)

    path = generate_file_path("EjMR7gwft1Bt" * 30)
    open(path, "wb").close()

    assert path.endswith(PART_SUFFIX)
