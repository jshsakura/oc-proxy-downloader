"""
Common download utility functions
- Functions shared by local/proxy downloads to remove duplication
"""

from core import cancel_signal
from core import db_async
from core.background import spawn
from core import live_progress
import asyncio
import errno
import shutil
import time
import re
import os
from pathlib import Path
from urllib.parse import unquote
from sqlalchemy import and_
from core.models import StatusEnum, DownloadRequest
from core.config import get_download_path
from core.resume import RESUME_BACKTRACK, ResumeMismatch
from core.throttle import throttle
from utils.sse import send_sse_message
from services.sse_manager import sse_manager
# The legacy synchronous download manager has been removed


# Marks a download still in flight. A file WITHOUT it is one the user already
# has, which is why recovery paths must never delete a non-.part file.
PART_SUFFIX = '.part'


# Filesystems cap one name at 255 bytes. Leave room for ".part" and a "(n)" counter.
MAX_FILE_NAME_BYTES = 255 - len(PART_SUFFIX) - 8
# The end of a name that tells files apart: ".rar", and ".part2.rar" in a split set.
_NAME_TAIL_RE = re.compile(r"(?:\.part\d+)?\.[^.\s]{1,15}$", re.IGNORECASE)
_FALLBACK_NAME = "download"


def disk_file_name(filename):
    """The name to save under: decoded, path-safe and short enough for the disk."""
    name = filename
    # A host that mirrors a file from an address keeps the address's encoding as
    # the name ("Wild%20Park%20Manager.rar"). A name with a literal space was
    # never encoded as a whole, so its "%" is left alone.
    if "%" in name and " " not in name:
        try:
            decoded = unquote(name, errors="strict")
        except UnicodeDecodeError:
            decoded = name
        # "%2E" decodes to ".", which is a folder, not a name.
        if decoded.isprintable() and decoded.strip(". "):
            name = decoded
    name = re.sub(r'[<>:"/\\|?*]', '_', name)
    if not name.strip(". "):
        return _FALLBACK_NAME

    tail = _NAME_TAIL_RE.search(name)
    suffix = tail.group(0) if tail else ""
    stem = name[:len(name) - len(suffix)]
    budget = MAX_FILE_NAME_BYTES - len(suffix.encode("utf-8"))
    # Cutting bytes can split a character; "ignore" drops the broken tail.
    stem = stem.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    return stem + suffix


# Which download writes to which ``.part``. A path is chosen before the first byte
# arrives, so looking at the disk alone would hand one name to two downloads that
# start together, and both would write into the same file.
_part_owners = {}

# Read size, and how often a transfer looks up from its work.
_READ_SIZE = 64 * 1024
_CHECK_BYTES = 1024 * 1024
_CHECK_SEC = 1.0
# Antivirus and indexers hold a fresh file for a moment on Windows.
_RENAME_ATTEMPTS = 6
_RENAME_WAIT_SEC = 1.0


def claim_part(path, owner) -> bool:
    """Reserve a path for a download. False when another one is using it."""
    return _part_owners.setdefault(str(path), owner) == owner


def release_parts(owner) -> None:
    for path in [p for p, held_by in _part_owners.items() if held_by == owner]:
        del _part_owners[path]


def ensure_own_part(req) -> bool:
    """Move a download off a path another one is writing to. True if it moved."""
    if claim_part(req.save_path, req.id):
        return False
    req.save_path = generate_file_path(
        req.file_name or f"download_{req.id}", is_temporary=True, owner=req.id)
    return True


async def finish_part(part_path):
    """Give a finished ``.part`` its real name without replacing another file."""
    final_path = get_final_file_path(part_path)
    if final_path == part_path:
        return part_path
    target = Path(final_path)
    counter = 1
    while target.exists():
        target = Path(final_path).with_name(
            f"{Path(final_path).stem}({counter}){Path(final_path).suffix}")
        counter += 1
    for attempt in range(1, _RENAME_ATTEMPTS + 1):
        try:
            os.rename(part_path, target)
            return str(target)
        except OSError as error:
            print(f"[WARNING] 파일 이름 바꾸기 실패 {attempt}/{_RENAME_ATTEMPTS}: {error}")
            if attempt == _RENAME_ATTEMPTS:
                raise Exception(f"완료한 파일의 이름을 바꾸지 못했습니다: {error}") from error
            await asyncio.sleep(_RENAME_WAIT_SEC)


# error_messages.py recognises this text and words it in the user's language.
DISK_FULL = "디스크 용량이 부족합니다"
_DISK_FULL_ERRNOS = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}


def is_disk_full(error) -> bool:
    return isinstance(error, OSError) and error.errno in _DISK_FULL_ERRNOS


def assert_room_for(file_path, total_size):
    """Refuse a transfer that cannot fit, before it fills the disk."""
    if not total_size:
        return
    path = Path(file_path)
    held = path.stat().st_size if path.exists() else 0
    if total_size - held > shutil.disk_usage(path.parent).free:
        raise Exception(DISK_FULL)


def _drop_bad_tail(file, size, req):
    """Cut a tail the server disagrees with; the whole part on a repeat."""
    if not file.name.endswith(PART_SUFFIX):
        return  # a file the user already has is never cut
    again = getattr(req, "_resume_mismatched", False)
    req._resume_mismatched = True
    keep = 0 if again else max(0, size - RESUME_BACKTRACK)
    file.truncate(keep)
    print(f"[WARNING] 이어받기 내용이 서버와 다름 - {size} 중 {keep} bytes 만 남김")


def generate_file_path(filename, is_temporary=True, owner=None):
    """Generate a file save path, reserved for ``owner`` when one is given"""
    download_dir = get_download_path()

    file_path = download_dir / disk_file_name(filename)

    # Handle duplicate file names
    counter = 1
    original_path = file_path
    while (
        file_path.exists()
        or file_path.with_suffix(file_path.suffix + PART_SUFFIX).exists()
        or _part_owners.get(str(file_path) + PART_SUFFIX, owner) != owner
    ):
        stem = original_path.stem
        suffix = original_path.suffix
        file_path = original_path.parent / f"{stem}({counter}){suffix}"
        counter += 1

    # Add the .part extension while downloading
    if is_temporary:
        file_path = file_path.with_suffix(file_path.suffix + PART_SUFFIX)
        if owner is not None:
            claim_part(file_path, owner)

    return str(file_path)


def get_final_file_path(temp_file_path):
    """Generate the final file path from the temporary file (.part)"""
    if temp_file_path.endswith(PART_SUFFIX):
        return temp_file_path[:-len(PART_SUFFIX)]
    return temp_file_path


def extract_filename_from_headers(response, req, db):
    """Extract the file name from the Content-Disposition header"""
    content_disposition = response.headers.get('Content-Disposition', '')
    if content_disposition and 'filename' in content_disposition:
        filename_match = re.search(r'filename[*]?=(?:UTF-8\'\')?["\']?([^"\';\\r\\n]*)["\']?', content_disposition)
        if filename_match:
            extracted_filename = filename_match.group(1).strip()
            extracted_filename = unquote(extracted_filename)
            
            if (req.file_name.endswith('.tmp') or 
                req.file_name == '1fichier.com: Cloud Storage' or 
                req.file_name.startswith('1fichier_')):
                print(f"[LOG] Content-Disposition에서 파일명 추출: '{extracted_filename}'")
                req.file_name = extracted_filename
                db.commit()


def calculate_total_size(initial_size, content_length):
    """Calculate the total file size"""
    if initial_size > 0:
        total_size = initial_size + content_length
        print(f"[LOG] 이어받기 - 기존: {initial_size}, 남은 크기: {content_length}")
    else:
        total_size = content_length

    if total_size == 0:
        raise Exception("파일 크기가 0입니다. 다운로드 링크가 올바르지 않습니다.")

    return total_size


async def download_file_content(response, file_path, initial_size, total_size, req, db):
    """Perform the actual file download"""
    downloaded = initial_size
    last_update_size = downloaded
    checked_size = downloaded
    checked_at = time.monotonic()
    assert_room_for(file_path, total_size)

    try:
        with open(file_path, 'r+b' if initial_size > 0 else 'wb') as f:
            # The resumed body repeats the tail of the file. Only bytes that
            # match it prove that this is still the same file.
            f.seek(initial_size)
            tail = f.read() if initial_size > 0 else b""
            part_size = f.tell()
            f.seek(initial_size)
            async for chunk in response.content.iter_chunked(_READ_SIZE):
                if tail:
                    seen = min(len(tail), len(chunk))
                    if chunk[:seen] != tail[:seen]:
                        _drop_bad_tail(f, part_size, req)
                        raise ResumeMismatch("받아 둔 내용이 서버의 파일과 달라 전송이 중간에 끊겼습니다")
                    tail = tail[seen:]
                if chunk:
                    try:
                        f.write(chunk)
                        downloaded += len(chunk)
                    except OSError as write_error:
                        # Detect file-write errors such as disk space exhaustion
                        if is_disk_full(write_error):
                            print(f"[ERROR] 디스크 용량 부족: {write_error}")

                            # Stop all pending downloads
                            try:

                                # Change all pending and downloading requests to stopped
                                pending_downloads = await db_async.all_rows(db.query(DownloadRequest).filter(
                                    and_(
                                        DownloadRequest.id != req.id,  # exclude the currently failed download
                                        DownloadRequest.status.in_([StatusEnum.pending, StatusEnum.downloading, StatusEnum.parsing])
                                    )
                                ))

                                stopped_count = 0
                                for download in pending_downloads:
                                    download.status = StatusEnum.stopped
                                    download.error = "디스크 용량 부족으로 인한 자동 정지"
                                    stopped_count += 1

                                if stopped_count > 0:
                                    await db_async.commit(db)
                                    print(f"[LOG] 디스크 용량 부족으로 {stopped_count}개 다운로드 자동 정지")

                                    # Send updates over SSE for the stopped downloads
                                    loop = asyncio.get_event_loop()
                                    if loop.is_running():
                                        for download in pending_downloads:
                                            spawn(sse_manager.broadcast_message("status_update", {
                                                "id": download.id,
                                                "status": "stopped",
                                                "message": "디스크 용량 부족으로 인한 자동 정지"
                                            }))

                            except Exception as stop_error:
                                print(f"[WARNING] 대기중 다운로드 정지 실패: {stop_error}")

                            raise Exception(DISK_FULL)
                        else:
                            print(f"[ERROR] 파일 쓰기 오류: {write_error}")
                            raise Exception(f"파일 쓰기 실패: {str(write_error)}")
                    except Exception as write_error:
                        print(f"[ERROR] 파일 쓰기 중 알 수 없는 오류: {write_error}")
                        raise

                await throttle.wait(len(chunk))

                # Look up every 1MB, and every second on a slow line.
                now = time.monotonic()
                if (
                    cancel_signal.is_cancelled(req.id)
                    or downloaded - checked_size >= _CHECK_BYTES
                    or now - checked_at >= _CHECK_SEC
                ):
                    checked_size = downloaded
                    checked_at = now
                    # Check for a download stop
                    if not cancel_signal.is_cancelled(req.id):
                        await db_async.refresh(db, req)
                    if cancel_signal.is_cancelled(req.id) or req.status == StatusEnum.stopped:
                        print(f"[LOG] 다운로드 중 정지됨: {req.id}")
                        req.status = StatusEnum.stopped
                        req.downloaded_size = downloaded
                        await db_async.commit(db)

                        # Send a stopped-status SSE
                        try:

                            loop = asyncio.get_event_loop()
                            if loop.is_running():
                                spawn(sse_manager.broadcast_message("status_update", {
                                    "id": req.id,
                                    "status": "stopped",
                                    "progress": round((downloaded / total_size * 100), 1) if total_size > 0 else 0,
                                    "download_speed": 0,  # explicitly set speed to 0 when stopped
                                    "message": "다운로드가 중지되었습니다."
                                }))
                        except Exception as sse_error:
                            print(f"[WARNING] 정지 상태 SSE 전송 실패: {sse_error}")

                        return downloaded

                    # Check whether a progress update is needed
                    if should_update_progress(downloaded, last_update_size, total_size, req):
                        try:
                            last_update_size = await send_progress_update(
                                downloaded, total_size, last_update_size, req, db
                            )
                        except Exception as sse_error:
                            print(f"[WARNING] SSE 업데이트 실패: {sse_error}")
                            last_update_size = downloaded

            print(f"[LOG] 파일 다운로드 완료: {downloaded} bytes")

    except Exception as e:
        print(f"[ERROR] 다운로드 중 오류: {e}")
        print(f"[ERROR] 오류 타입: {type(e).__name__}")
        raise

    req.downloaded_size = downloaded
    await db_async.commit(db)
    return downloaded


def should_update_progress(downloaded, last_update_size, total_size, req):
    """Check whether a progress update is needed - optimized interval"""
    current_time = time.time()
    last_update_time = getattr(req, '_last_sse_send_time', 0)
    time_since_last_update = current_time - last_update_time

    # On the first update, or immediately on completion, otherwise every 3 seconds (a reasonable interval)
    should_update = (
        (last_update_time == 0) or  # first update
        (downloaded >= total_size) or  # immediately on completion
        (time_since_last_update >= 3.0)  # update every 3 seconds (so it doesn't change too often)
    )

    # Progress-update logging removed (too noisy)

    return should_update


async def send_progress_update(downloaded, total_size, last_update_size, req, db):
    """Send a progress update.

    Async because of the commit below, not the SSE: the broadcast is scheduled
    onto the running loop, so this has to stay on the loop's thread — it is only
    the database write that gets moved off it.
    """
    progress = (downloaded / total_size * 100) if total_size > 0 else 0.0
    current_time = time.time()
    last_update_time = getattr(req, '_last_sse_send_time', 0)
    time_diff = current_time - last_update_time

    # Check the speed-calculation conditions

    # Improved speed calculation (computed in bytes per second)
    if time_diff > 0 and downloaded > last_update_size:
        size_diff = downloaded - last_update_size
        new_speed = size_diff / time_diff  # B/s (matches the frontend formatSpeed)

        # Apply smoothing with the previous speed (avoid abrupt changes)
        speed_attr = '_last_proxy_download_speed' if hasattr(req, '_last_proxy_download_speed') else '_last_local_download_speed'
        prev_speed = getattr(req, speed_attr, new_speed)

        if prev_speed > 0:
            # Smooth with a weighted average (70% previous speed + 30% new speed)
            download_speed = prev_speed * 0.7 + new_speed * 0.3
        else:
            download_speed = new_speed

        # Update the speed variable
        if hasattr(req, '_last_proxy_download_speed'):
            req._last_proxy_download_speed = download_speed
        else:
            req._last_local_download_speed = download_speed

        req._last_sse_send_time = current_time
        # Speed calculation done
    else:
        # Skip the speed calculation
        # On the first update, or reuse the previous speed
        if last_update_time == 0:
            # First update: estimate and compute the speed
            if time_diff > 0.1 and downloaded > 0:  # if at least 0.1s has elapsed and there is data
                download_speed = downloaded / time_diff
                print(f"[DEBUG] 첫 번째 업데이트: 추정 속도 {download_speed:.0f} B/s")
            else:
                download_speed = 0
                # First update: speed cannot be computed
            req._last_sse_send_time = current_time
        else:
            # Keep the previous speed as-is (display stably until stop)
            speed_attr = '_last_proxy_download_speed' if hasattr(req, '_last_proxy_download_speed') else '_last_local_download_speed'
            download_speed = getattr(req, speed_attr, 0)
            # Keep the previous speed

    # If the speed is too small, show it as 0 (10 B/s or less)
    if download_speed < 10:
        download_speed = 0

    # Update the speed variable (store it even if 0)
    speed_attr = '_last_proxy_download_speed' if hasattr(req, '_last_proxy_download_speed') else '_last_local_download_speed'
    setattr(req, speed_attr, download_speed)

    # Use the sse_manager
    try:

        # Asynchronous SSE send
        speed_bps = int(download_speed) if download_speed > 0 else 0
        # Also park it where a list refetch can find it — the stream alone
        # cannot keep the column filled, since every refetch replaces the row.
        live_progress.record_speed(req.id, speed_bps)

        sse_data = {
            "id": req.id,
            "downloaded_size": downloaded,
            "total_size": total_size,
            "progress": round(min(100.0, progress), 1),
            "download_speed": speed_bps,
            "status": "downloading"
        }

        # SSE send-data logging removed (too noisy)

        loop = asyncio.get_event_loop()
        if loop.is_running():
            spawn(sse_manager.broadcast_message("status_update", sse_data))
    except Exception as sse_error:
        print(f"[WARNING] SSE 진행률 전송 실패: {sse_error}")
    
    # Optimize the database update too (every 5 seconds)
    last_db_update_time = getattr(req, '_last_db_update_time', 0)
    if current_time - last_db_update_time >= 5.0 or downloaded >= total_size:
        req.downloaded_size = downloaded
        await db_async.commit(db)
        req._last_db_update_time = current_time
    
    return downloaded


def validate_downloaded_file(downloaded, content_type, file_path):
    """Validate the downloaded file"""
    if downloaded == 0:
        raise Exception("다운로드 실패 - 받은 데이터가 없습니다")
    
    if any(wrong_type in content_type for wrong_type in ['text/html', 'text/css', 'text/javascript', 'application/json']):
        raise Exception(f"잘못된 파일 타입 다운로드: {content_type} ({downloaded} bytes)")
    
    if downloaded < 1024:
        print(f"[LOG] 경고: 다운로드된 파일이 매우 작음 ({downloaded} bytes)")
        try:
            with open(file_path, 'rb') as check_file:
                check_content = check_file.read(512)
                check_text = check_content.decode('utf-8', errors='ignore').lower()
                error_patterns = ['<html', '<body', 'error', '404', '403', 'not found', 'access denied']
                if any(pattern in check_text for pattern in error_patterns):
                    raise Exception(f"다운로드된 파일이 에러 페이지입니다 ({downloaded} bytes)")
        except UnicodeDecodeError:
            pass
        except Exception as check_error:
            print(f"[LOG] 파일 내용 확인 중 오류: {check_error}")


def check_file_resume_status(file_path, initial_size, req):
    """Check the file resume status"""
    if not file_path.exists():
        return "new_download", 0

    current_size = file_path.stat().st_size

    # When the file is already 100% downloaded
    if req.total_size and current_size >= req.total_size:
        print(f"[LOG] 파일이 이미 100% 다운로드 완료: {current_size}/{req.total_size}")
        return "completed", current_size

    # Check whether resuming is possible
    if current_size > 0 and initial_size > 0:
        # A situation where a resume can be attempted
        print(f"[LOG] 이어받기 가능 - 현재 크기: {current_size}, 초기 크기: {initial_size}")
        return "resume_attempt", current_size
    elif current_size > 0:
        # The file exists but there is no resume setting
        print(f"[LOG] 기존 파일 발견 - 크기: {current_size}")
        return "existing_file", current_size
    
    return "new_download", 0
