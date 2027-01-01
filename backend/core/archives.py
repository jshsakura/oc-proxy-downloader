# -*- coding: utf-8 -*-
"""Recognise archives and their volumes, and unpack them with 7-Zip.

Nothing is ever unpacked next to the user's files directly. The contents go into
a working folder first and move out only once every byte checked out, so a
broken archive leaves nothing behind that looks like a finished file.
"""
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

WORK_PREFIX = ".ocp-extract-"

# Why an archive could not be unpacked. The apps word these.
NO_TOOL = "no_tool"
MISSING_VOLUME = "missing_volume"
WRONG_PASSWORD = "password"
NO_SPACE = "no_space"
DAMAGED = "damaged"
CANCELLED = "cancelled"
WRITE_FAILED = "write_failed"

_PART_RAR = re.compile(r"^(.+)\.part(\d+)\.rar$", re.IGNORECASE)
_NUMBERED = re.compile(r"^(.+\.(?:7z|zip|rar))\.(\d{3})$", re.IGNORECASE)
_OLD_RAR = re.compile(r"^(.+)\.r(\d{2})$", re.IGNORECASE)
_OLD_ZIP = re.compile(r"^(.+)\.z(\d{2})$", re.IGNORECASE)
_SINGLE = re.compile(r"^(.+)\.(zip|rar|7z)$", re.IGNORECASE)

_RENAME_ATTEMPTS = 6
_RENAME_WAIT_SEC = 1.0


class ArchiveError(Exception):
    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        super().__init__(detail or reason)


@dataclass(frozen=True)
class Volume:
    """One file of an archive. ``index`` orders a set; its lowest one is opened."""
    key: Tuple[str, str]
    index: int
    title: str


def volume_of(name: str) -> Optional[Volume]:
    """What archive this file name belongs to, or ``None`` when it is not one."""
    for kind, pattern, shift in (
        ("part", _PART_RAR, 0), ("number", _NUMBERED, 0), ("rar", _OLD_RAR, 2), ("zip", _OLD_ZIP, 0),
    ):
        match = pattern.match(name)
        if match:
            title = match[1].rsplit(".", 1)[0] if kind == "number" else match[1]
            return Volume((kind, match[1].lower()), int(match[2]) + shift, title)
    match = _SINGLE.match(name)
    if not match:
        return None
    kind = match[2].lower()
    return Volume((kind, match[1].lower()), 1 if kind == "rar" else 0, match[1])


def volumes_on_disk(folder: Path, key) -> Dict[int, Path]:
    found = {}
    for path in folder.iterdir() if folder.is_dir() else ():
        volume = volume_of(path.name)
        if volume and volume.key == key and path.is_file():
            found[volume.index] = path
    return found


def has_gap(indices) -> bool:
    """Whether a volume before the last known one is absent."""
    ordered = sorted(indices)
    # Every kind starts at 1, except that ".zip" closes its own set as number 0.
    wanted = range(1, ordered[-1] + 1) if ordered else ()
    return not ordered or any(i not in indices for i in wanted)


def find_7zip() -> Optional[str]:
    names = ("7z.exe",) if sys.platform == "win32" else ("7zz",)
    folders = [os.environ.get("OC_7ZIP_DIR"), os.path.join(getattr(sys, "_MEIPASS", ""), "7zip")]
    for folder in filter(None, folders):
        for name in names:
            if os.path.isfile(os.path.join(folder, name)):
                return os.path.join(folder, name)
    return shutil.which("7zz")


@dataclass
class Job:
    """One unpacking run. ``cancel`` may be called from another thread."""
    on_progress: Callable[[int], None] = lambda _percent: None
    cancelled: bool = False
    _process: Optional[subprocess.Popen] = field(default=None, repr=False)

    def cancel(self) -> None:
        self.cancelled = True
        process = self._process
        if process and process.poll() is None:
            process.kill()

    def _run(self, command: str, *switches: str, paths: List[str]) -> Tuple[int, str]:
        tool = find_7zip()
        if not tool:
            raise ArchiveError(NO_TOOL)
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        self._process = subprocess.Popen(
            # "--" keeps a name that begins with "-" or "@" a name.
            [tool, command, *switches, "-sccUTF-8", "-y", "--", *paths], stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=flags)
        output, shown = bytearray(), -1
        if self.cancelled:  # asked between two runs, when there was nothing to kill
            self._process.kill()
        with self._process as process:
            while chunk := process.stdout.read1(65536):
                percents = re.findall(rb"(\d{1,3})%", chunk)
                if percents and int(percents[-1]) != shown:
                    shown = int(percents[-1])
                    self.on_progress(min(shown, 100))
                output += chunk
        if self.cancelled:
            raise ArchiveError(CANCELLED)
        return process.returncode, output.decode("utf-8", "replace")

    def unpack(self, archive: Path, into: Path, title: str, passwords: List[str]) -> Path:
        """Unpack beside the archive and return what appeared there."""
        password, entries = self._open(archive, passwords)
        need = sum(size for size, _, _ in entries)
        if need > shutil.disk_usage(into).free:
            raise ArchiveError(NO_SPACE)
        work = into / f"{WORK_PREFIX}{uuid.uuid4().hex[:12]}"
        work.mkdir()
        try:
            encoding = None if sys.platform == "win32" else _legacy_zip_encoding(archive)
            if encoding:
                self._unpack_legacy_zip(archive, work, encoding)
            else:
                code, text = self._run(
                    "x", "-bsp1", f"-p{password}", f"-o{work}", paths=[str(archive)])
                if code not in (0, 1):  # 1 is a warning, such as bytes after the end
                    failure = _explain(text)
                    # The password already opened a file, so it is the data.
                    raise ArchiveError(DAMAGED, str(failure)) if failure.reason == WRONG_PASSWORD else failure
            return _move_out(work, into, title)
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _open(self, archive: Path, passwords: List[str]):
        """Find the password that works, without unpacking everything to learn it."""
        refused = None
        for password in ["", *passwords]:
            code, text = self._run("l", "-slt", f"-p{password}", paths=[str(archive)])
            if code not in (0, 1):
                refused = _explain(text)
                if refused.reason != WRONG_PASSWORD:
                    raise refused
                continue
            entries = _entries(text)
            locked = [entry for entry in entries if entry[1]]
            if not locked:
                return password, entries
            # The smallest locked file answers fastest. -spd takes its name as it is.
            size, _, name = min(locked)
            code, text = self._run("t", "-spd", f"-p{password}", paths=[str(archive), name])
            if code in (0, 1):
                return password, entries
            refused = _explain(text)
            if refused.reason != WRONG_PASSWORD:
                raise refused
        raise refused

    def _unpack_legacy_zip(self, archive: Path, work: Path, encoding: str) -> None:
        with zipfile.ZipFile(archive, metadata_encoding=encoding) as source:
            members = source.infolist()
            try:
                for number, member in enumerate(members, 1):
                    if self.cancelled:
                        raise ArchiveError(CANCELLED)
                    source.extract(member, work)
                    self.on_progress(number * 100 // len(members))
            except (zipfile.BadZipFile, EOFError) as error:
                raise ArchiveError(DAMAGED, str(error)) from error


def _explain(text: str) -> ArchiveError:
    lowered = text.lower()
    lines = [line.strip() for line in text.splitlines() if "error" in line.lower() or "missing" in line.lower()]
    detail = " / ".join(lines)[:300]
    for reason, marks in (
        (MISSING_VOLUME, ("missing volume", "unexpected end of archive")),
        (WRONG_PASSWORD, ("wrong password",)),
        (NO_SPACE, ("no space left", "not enough space", "disk full")),
        (WRITE_FAILED, ("permission denied", "access is denied", "cannot open output file", "read-only")),
    ):
        if any(mark in lowered for mark in marks):
            return ArchiveError(reason, detail)
    return ArchiveError(DAMAGED, detail)


def _entries(listing: str) -> List[Tuple[int, bool, str]]:
    """(size, encrypted, name) of every file in a ``7z l -slt`` listing."""
    found = []
    for block in listing.replace("\r", "").partition("\n----------\n")[2].split("\n\n"):
        values = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        if values.get("Path") and values.get("Folder") != "+" and not values.get("Attributes", "").startswith("D"):
            found.append((int(values.get("Size") or 0), values.get("Encrypted") == "+", values["Path"]))
    return found


def _legacy_zip_encoding(archive: Path) -> Optional[str]:
    """The code page of a zip whose names carry no UTF-8 mark.

    Korean Windows writes such zips. 7-Zip follows the system there, but outside
    Windows it has no such code page and the names come out broken.
    """
    if archive.suffix.lower() != ".zip" or not zipfile.is_zipfile(archive):
        return None
    with zipfile.ZipFile(archive) as source:
        members = source.infolist()
    supported = (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2, zipfile.ZIP_LZMA)
    if any(m.flag_bits & 0x1 or m.compress_type not in supported for m in members):
        return None
    raw = b"\n".join(m.orig_filename.encode("cp437") for m in members if not m.flag_bits & 0x800)
    if raw.isascii():
        return None
    for encoding in ("utf-8", "cp949", "cp932"):
        try:
            raw.decode(encoding)
        except UnicodeDecodeError:
            continue
        return encoding
    return None


def _free_name(target: Path) -> Path:
    # A folder's dots are part of its name, a file's last one is its type.
    stem, suffix = (target.stem, target.suffix) if target.suffix and len(target.suffix) < 6 else (target.name, "")
    candidate, counter = target, 1
    while candidate.exists():
        candidate = target.with_name(f"{stem}({counter}){suffix}")
        counter += 1
    return candidate


def _move_out(work: Path, into: Path, title: str) -> Path:
    """One item comes out as it is; several go into a folder named like the archive."""
    items = list(work.iterdir())
    if not items:
        raise ArchiveError(DAMAGED, "empty archive")
    source = items[0] if len(items) == 1 else work
    target = _free_name(into / (source.name if len(items) == 1 else title))
    for attempt in range(1, _RENAME_ATTEMPTS + 1):
        try:
            os.rename(source, target)
            return target
        except OSError as error:  # antivirus holds fresh files for a moment on Windows
            if attempt == _RENAME_ATTEMPTS:
                raise ArchiveError(WRITE_FAILED, str(error)) from error
            time.sleep(_RENAME_WAIT_SEC)


def clear_leftovers(folder: Path) -> None:
    """Remove working folders of a run that was cut off."""
    if folder.is_dir():
        for path in folder.glob(f"{WORK_PREFIX}*"):
            shutil.rmtree(path, ignore_errors=True)
