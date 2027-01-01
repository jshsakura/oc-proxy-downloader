# -*- coding: utf-8 -*-
import os
import threading
import queue
import tempfile
import httpx
import asyncio
from pathlib import Path
from fastapi import APIRouter, Request, HTTPException, Depends
from fastapi.responses import Response
from sqlalchemy.orm import Session

from core import fichier_auth, terabox_login
from core.config import (CONFIG_DIR, get_config, save_config, get_download_path, get_default_download_path, resolve_download_path,
                         IS_STANDALONE, mask_secrets, restore_masked_secrets,
                         get_or_create_api_token, regenerate_api_token)
from core.db import get_db
from core.i18n import get_translations
from core.version import CURRENT_VERSION
from core.download_core import download_core
from core.hoster_common import HosterParseError, resolve_flaresolverr_url
from services.notification_service import send_telegram_notification


def parse_version(version_str):
    """Parse a version string into a comparable tuple"""
    # Strip the v prefix
    version = version_str.lstrip('v')
    # Split on '.' and convert into an integer tuple
    try:
        parts = [int(x) for x in version.split('.')]
        # Pad to a 3-part version (e.g. 2.0 -> 2.0.0)
        while len(parts) < 3:
            parts.append(0)
        return tuple(parts[:3])  # use only the first 3 parts
    except ValueError:
        return (0, 0, 0)


def is_newer_version(latest_version, current_version):
    """Check whether latest_version is newer than current_version"""
    latest_tuple = parse_version(latest_version)
    current_tuple = parse_version(current_version)
    return latest_tuple > current_tuple

router = APIRouter(prefix="/api", tags=["settings"])

try:
    import tkinter as tk
    from tkinter import filedialog
    GUI_AVAILABLE = True
except ImportError:
    GUI_AVAILABLE = False


@router.get("/settings")
def get_settings_endpoint(request: Request):
    """Get settings"""
    try:
        # Stored credentials never leave the server in readable form.
        config = get_config()
        response = mask_secrets(config)

        # The editable value can intentionally be empty: at runtime that means
        # "inherit FLARESOLVERR_URL from Docker Compose".  Returning only the
        # stored value made a working integration look unconfigured in the UI.
        # Keep the stored field empty (so saving another setting does not freeze
        # the inherited value into config.json), and expose the resolved value as
        # read-only metadata for display.
        response["flaresolverr_url_effective"] = resolve_flaresolverr_url()
        if (config.get("flaresolverr_url") or "").strip():
            response["flaresolverr_url_source"] = "settings"
        elif (os.environ.get("FLARESOLVERR_URL") or "").strip():
            response["flaresolverr_url_source"] = "environment"
        else:
            response["flaresolverr_url_source"] = "default"
        return response
    except Exception as e:
        print(f"[ERROR] Get settings failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/settings/api-token")
def get_api_token_endpoint(request: Request):
    """Return the server-to-server API token (generating one on first read).

    Auth-gated like the rest of /api/*, so only a logged-in user sees it. This is
    where the token is exposed for copying into an integration (oc-scraper) —
    never an env var the user has to hand-edit.
    """
    try:
        return {"api_token": get_or_create_api_token()}
    except Exception as e:
        print(f"[ERROR] Get API token failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/settings/api-token/regenerate")
def regenerate_api_token_endpoint(request: Request):
    """Rotate the API token, revoking the previous one immediately."""
    try:
        return {"api_token": regenerate_api_token()}
    except Exception as e:
        print(f"[ERROR] Regenerate API token failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


def refuse_unusable_folder(folder: str) -> None:
    """Say so now rather than failing every download that follows."""
    try:
        path = resolve_download_path(folder)
        path.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=path):
            pass
    except OSError as error:
        print(f"[WARNING] 쓸 수 없는 저장 위치: {error}")
        raise HTTPException(status_code=400, detail="저장 위치에 쓸 수 없습니다. 폴더와 권한을 확인하세요.")


@router.post("/settings")
def update_settings_endpoint(settings: dict, request: Request):
    """Update settings"""
    try:
        stored = get_config()
        incoming_email = (settings.get("fichier_email") or "").strip()
        incoming_password = settings.get("fichier_password") or ""
        fichier_credentials_changed = (
            incoming_email != (stored.get("fichier_email") or "").strip()
            or (
                incoming_password not in ("", "********")
                and incoming_password != (stored.get("fichier_password") or "")
            )
        )
        # An unchanged form echoes the placeholder back; keep the stored value
        # rather than overwriting the credential with asterisks.
        settings = restore_masked_secrets(settings, stored)
        print(f"[LOG] Updating settings: {list(settings)}")

        # Save the settings
        wanted = (settings.get("download_path") or "").strip()
        if wanted and wanted != stored.get("download_path") and not os.environ.get("DOWNLOAD_PATH"):
            refuse_unusable_folder(wanted)
        if not save_config(settings):
            raise HTTPException(status_code=500, detail="설정 파일에 쓸 수 없어 저장하지 못했습니다.")

        # Apply concurrency changes to new downloads without a restart.
        download_core.refresh_concurrency_settings()
        if fichier_credentials_changed:
            download_core.clear_fichier_cooldowns("계정 정보 변경")

        return {"success": True, "message": "설정이 저장되었습니다."}

    except HTTPException:
        raise
    except Exception as e:
        print(f"[ERROR] Update settings failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/default_download_path")
def get_default_download_path_endpoint(request: Request):
    """Get the default download path for the current environment"""
    try:
        default_path = get_default_download_path()
        return {
            "default_download_path": default_path,
            "is_standalone": IS_STANDALONE,
            "is_docker": bool(os.environ.get("CONFIG_PATH"))
        }
    except Exception as e:
        print(f"[ERROR] Get default download path failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/select_folder")
def select_folder(request: Request):
    """Folder selection dialog (supported only in standalone environments)"""
    # Disable the folder selection dialog in Docker environments
    if os.environ.get("CONFIG_PATH"):
        raise HTTPException(status_code=501, detail="폴더 선택은 도커 환경에서 지원되지 않습니다")

    if not GUI_AVAILABLE:
        raise HTTPException(status_code=501, detail="GUI not available")

    try:
        result_queue = queue.Queue()

        def open_dialog():
            try:
                root = tk.Tk()
                root.withdraw()  # Hide the main window
                root.attributes('-topmost', True)  # Keep on top

                folder_path = filedialog.askdirectory(
                    title="다운로드 폴더를 선택하세요",
                    mustexist=True
                )

                result_queue.put({"success": True, "path": folder_path})
                root.destroy()

            except Exception as e:
                result_queue.put({"success": False, "error": str(e)})

        # Run in the GUI thread
        thread = threading.Thread(target=open_dialog)
        thread.daemon = True
        thread.start()
        thread.join(timeout=30)  # 30-second timeout

        if result_queue.empty():
            raise HTTPException(status_code=408, detail="Dialog timeout")

        result = result_queue.get()

        if not result["success"]:
            raise HTTPException(status_code=500, detail=result["error"])

        if not result["path"]:  # user cancelled
            return {"path": None}

        return {"path": result["path"]}

    except Exception as e:
        print(f"[ERROR] Select folder failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/debug/parse-response")
def get_debug_parse_response(stage: str = "post"):
    """Download the body of the last 1fichier parse response.

    Parameter ``stage`` = ``get`` or ``post`` (default post). The body is
    served as-is, so a user hitting ``/api/debug/parse-response?stage=post``
    in a browser immediately downloads the HTML. Useful for diagnosing
    failures even in environments where docker logs are hard to access.
    """
    if stage not in ("get", "post"):
        raise HTTPException(status_code=400, detail="stage 는 get 또는 post 여야 합니다")

    path = CONFIG_DIR / f"parse_debug_{stage}.html"
    if not path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"디버그 파일 없음: {path.name} (한 번 다운로드를 시도해야 생성됨)",
        )

    try:
        body = path.read_text(encoding="utf-8")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"파일 읽기 실패: {exc}")

    return Response(
        content=body,
        media_type="text/html; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="parse_debug_{stage}.html"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/terabox/qr/start")
def terabox_qr_start():
    """Start a QR sign-in for accounts without a password (Google, Apple)."""
    try:
        return {"success": True, **terabox_login.qr_start()}
    except HosterParseError as exc:
        return {"success": False, "message": str(exc)}


@router.post("/terabox/qr/poll")
def terabox_qr_poll(body: dict):
    """Poll a QR sign-in; once approved the cookie is stored and never returned."""
    try:
        state = terabox_login.qr_poll(str(body.get("handle") or ""))
    except HosterParseError as exc:
        return {"success": False, "message": str(exc)}
    if state["status"] == "done":
        save_config({"terabox_ndus": state["ndus"]})
        return {"success": True, "status": "done"}
    return {"success": True, "status": state["status"]}


@router.post("/fichier/test-login")
async def test_fichier_login(request: Request):
    """Test login using the stored 1fichier credentials.

    If the body is empty, use ``config``'s ``fichier_email`` /
    ``fichier_password``; if the body has ``email`` / ``password``, test with
    those values on the spot (without saving).
    """
    try:
        body = await request.json()
    except Exception:
        body = {}

    email = (body.get("email") or "").strip()
    password = body.get("password") or ""

    if not email or not password:
        config = get_config()
        email = (config.get("fichier_email") or "").strip()
        password = config.get("fichier_password") or ""

    if not email or not password:
        return {
            "success": False,
            "message": "1fichier 이메일/비밀번호가 입력되지 않았습니다.",
        }

    try:
        # force_refresh=True ignores the cache and attempts a fresh login
        await asyncio.to_thread(
            fichier_auth.get_authenticated_scraper, email, password, force_refresh=True
        )
        return {"success": True, "message": "로그인 성공 — 다운로드 시 자동 사용됩니다."}
    except fichier_auth.FichierLoginError as exc:
        return {"success": False, "message": f"로그인 실패: {exc}"}
    except Exception as exc:
        return {"success": False, "message": f"테스트 중 오류: {exc}"}


@router.post("/telegram/test")
def test_telegram_notification(request: Request):
    """Test Telegram notifications"""
    try:
        print(f"[LOG] 텔레그램 테스트 알림 시작")

        # Check the configuration
        config = get_config()
        bot_token = config.get("telegram_bot_token", "").strip()
        chat_id = config.get("telegram_chat_id", "").strip()
        notify_success = config.get("telegram_notify_success", False)

        # Get the translated text
        user_language = config.get("language", "ko")
        translations = get_translations(user_language)

        if not bot_token:
            error_msg = "텔레그램 봇 토큰이 설정되지 않았습니다." if user_language == "ko" else "Telegram bot token is not configured."
            return {"success": False, "message": error_msg}

        if not chat_id:
            error_msg = "텔레그램 채팅 ID가 설정되지 않았습니다." if user_language == "ko" else "Telegram chat ID is not configured."
            return {"success": False, "message": error_msg}

        if not notify_success:
            error_msg = "텔레그램 성공 알림이 비활성화되어 있습니다. 설정에서 활성화해주세요." if user_language == "ko" else "Telegram success notifications are disabled. Please enable them in settings."
            return {"success": False, "message": error_msg}

        # Use the translated test message

        test_file_name = f"🧪 {translations.get('telegram_test', 'Telegram Test')}"
        test_size = translations.get('telegram_test_message', 'Test message from OC Proxy Downloader')
        test_path = translations.get('telegram_test', 'Test Path') if user_language == 'ko' else 'Test Path'

        # Send a simple test message
        send_telegram_notification(
            file_name=test_file_name,
            status="success",
            language=user_language,
            file_size_str=test_size,
            save_path=test_path,
            requested_time="00:00:01"
        )

        success_message = translations.get('telegram_test_success', 'Telegram test message sent successfully')
        return {"success": True, "message": success_message}

    except Exception as e:
        print(f"[ERROR] 텔레그램 테스트 실패: {e}")
        error_msg = f"텔레그램 테스트 실패: {str(e)}" if config.get("language", "ko") == "ko" else f"Telegram test failed: {str(e)}"
        return {"success": False, "message": error_msg}


@router.get("/version")
async def get_version_info(request: Request):
    """Get current and latest version info"""
    try:
        config = get_config()
        user_language = config.get("language", "ko")

        version_info = {
            "current_version": CURRENT_VERSION,
            "latest_version": None,
            "update_available": False,
            "error": None
        }

        try:
            # Fetch the latest release info from the GitHub API
            async with httpx.AsyncClient(timeout=10.0) as client:
                response = await client.get(
                    "https://api.github.com/repos/jshsakura/oc-proxy-downloader/releases/latest"
                )

                if response.status_code == 200:
                    release_data = response.json()
                    latest_version = release_data.get("tag_name", "")

                    version_info["latest_version"] = latest_version

                    # Version comparison (semantic versioning)
                    if latest_version and is_newer_version(latest_version, CURRENT_VERSION):
                        version_info["update_available"] = True
                else:
                    version_info["error"] = "Failed to check latest version"

        except asyncio.TimeoutError:
            version_info["error"] = "Timeout checking latest version"
        except Exception as e:
            version_info["error"] = f"Error checking latest version: {str(e)}"

        return version_info

    except Exception as e:
        print(f"[ERROR] Get version info failed: {e}")
        raise HTTPException(status_code=500, detail=str(e))
