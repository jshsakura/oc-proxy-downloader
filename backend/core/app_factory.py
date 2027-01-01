# -*- coding: utf-8 -*-
import asyncio
import os
import signal
import sys
import atexit

# resource 는 유닉스 전용이다. standalone(윈도우 EXE) 빌드에서도 이 모듈이
# 로드되므로 없으면 None 으로 두고 한도 조정을 건너뛴다. 규칙대로 임포트는
# 최상단에 두되, 플랫폼 차이만 여기서 흡수한다.
try:
    import resource
except ImportError:
    resource = None
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from fastapi import FastAPI, APIRouter, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError

from core.version import CURRENT_VERSION

from services.sse_manager import sse_manager
from services.download_service import download_service
from services.extract_service import extract_service
from api.middleware import log_requests, require_api_auth, _masked_url
from api.routes import downloads, settings, events, auth, locales
from api.routes.proxy import router as proxy_router
from api.routes.history import router as history_router
from api.routes.system import router as system_router
from api.routes.audit import router as audit_router
from core.db import engine, set_broken_database_aside
from core.background import watch_everything
from core.models import Base
from core.i18n import load_all_translations
from core.db import get_db
from core.config import get_config
from sqlalchemy import text

# Heavy hoster parses (cloudscraper / FlareSolverr) run via loop.run_in_executor
# on the asyncio DEFAULT thread pool (≈ cpu+4 workers). A bulk-add fired one parse
# per download all at once, thrashing a NAS CPU and stalling every request for
# 10-30s. Capping the default pool turns parsing into a queue: only this many run
# at a time, the rest wait. FastAPI's sync routes use anyio's SEPARATE pool, so
# the API/DB stay responsive regardless. Overridable via config "parse_concurrency".
DEFAULT_PARSE_CONCURRENCY = 3
# Spare workers on top of the parse budget so a handful of slow blocking calls
# cannot leave the API with nothing to run on.
EXECUTOR_HEADROOM_WORKERS = 4

# Authentication settings
AUTH_USERNAME = os.getenv('AUTH_USERNAME')
AUTH_PASSWORD = os.getenv('AUTH_PASSWORD')
AUTHENTICATION_ENABLED = bool(AUTH_USERNAME and AUTH_PASSWORD)


SHUTDOWN_TIMEOUT_SEC = 5.0
TASK_CANCEL_TIMEOUT_SEC = 3.0


async def _shutdown_step(label: str, coro_fn, timeout: float = SHUTDOWN_TIMEOUT_SEC):
    """Run one service-shutdown step safely.

    timeout/cancelled are treated as normal flow and other exceptions are only
    logged as WARNING — one step's failure must not block the next shutdown step.
    """
    try:
        await asyncio.wait_for(coro_fn(), timeout=timeout)
        print(f"[LOG] {label} stopped")
    except asyncio.TimeoutError:
        print(f"[WARNING] {label} stop timeout")
    except asyncio.CancelledError:
        print(f"[LOG] {label} stop cancelled - normal during shutdown")
    except Exception as e:
        print(f"[WARNING] {label} stop error: {e}")


def raise_open_file_limit() -> None:
    """열 수 있는 파일 수의 soft 한도를 hard 까지 올린다.

    동시 다운로드마다 소켓·SSL·임시파일이 붙고 FlareSolverr/Playwright 가
    거기에 더 얹는다. 기본 soft 1024 로는 큐가 조금만 커져도 바닥나서
    ``[Errno 24] Too many open files`` 로 파싱이 실패한다 — 다운로드 자체가
    아니라 파싱 단계에서 죽으므로 원인이 잘 안 보인다.

    도커의 ``ulimits`` 만으로는 부족하다. 컨테이너 진입점이 ``su`` 로 사용자를
    바꾸는데, PAM 이 그 시점에 soft 한도를 기본값으로 되돌린다. 그래서 앱이
    직접 올린다. soft 를 hard 까지 올리는 건 권한 없이도 항상 허용된다.
    """
    if resource is None:          # 윈도우 — 이런 한도가 없다
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    except (OSError, ValueError, AttributeError):
        return
    if soft >= hard:
        return
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (hard, hard))
    except (OSError, ValueError):
        print(f"[WARNING] 파일 핸들 한도를 올리지 못했습니다 (soft={soft}, hard={hard})")
        return
    print(f"[LOG] 파일 핸들 한도 {soft} → {hard}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Manage the application lifecycle"""
    print("[LOG] *** 애플리케이션 시작 ***")
    watch_everything(asyncio.get_running_loop())
    raise_open_file_limit()

    # Bound the asyncio default thread pool so concurrent hoster parses queue
    # instead of stampeding the CPU (see DEFAULT_PARSE_CONCURRENCY note above).
    try:
        parse_workers = int(get_config().get("parse_concurrency", DEFAULT_PARSE_CONCURRENCY))
    except (TypeError, ValueError):
        parse_workers = DEFAULT_PARSE_CONCURRENCY
    parse_workers = max(1, min(8, parse_workers))
    # Every run_in_executor caller in the app draws on this one pool, including the
    # status endpoints the UI polls, so a pool sized purely for parsing left the
    # backend unable to answer whenever the slow parses filled it. Captcha parses
    # now have their own pool (core.executors); the headroom here covers the other
    # calls that can block for minutes — ouo unwrapping and FlareSolverr solves.
    executor_workers = parse_workers + EXECUTOR_HEADROOM_WORKERS
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=executor_workers, thread_name_prefix="parse")
    )
    print(f"[LOG] 파싱 스레드풀 {parse_workers}개 + 여유 "
          f"{EXECUTOR_HEADROOM_WORKERS}개 = {executor_workers}개 "
          f"(캡차 파싱은 별도 풀)")

    # Initialize the translation cache
    load_all_translations()

    # Create DB tables
    set_broken_database_aside()
    Base.metadata.create_all(bind=engine)
    print("[LOG] Database tables created")

    # Create requested_at index for period queries (idempotent)
    with engine.connect() as conn:
        conn.execute(text("CREATE INDEX IF NOT EXISTS ix_download_requests_requested_at ON download_requests(requested_at)"))
        conn.commit()

    # Run database migrations
    await _run_migrations()

    # Start the services
    await sse_manager.start()
    await extract_service.start()
    await download_service.start()
    print("[LOG] Services started")

    yield

    # Cleanup work
    print("[LOG] *** 애플리케이션 종료 시작 ***")

    await _shutdown_step("Download service", download_service.stop)
    await _shutdown_step("Extract service", extract_service.stop)
    await _shutdown_step("SSE manager", sse_manager.stop)

    # Clean up running tasks (exclude the current task to avoid infinite recursion)
    try:
        current_task = asyncio.current_task()
        tasks = [t for t in asyncio.all_tasks()
                 if not t.done() and t != current_task]
        if tasks:
            print(f"[LOG] Cancelling {len(tasks)} remaining tasks...")
            for t in tasks:
                t.cancel()
            await _shutdown_step(
                "Task cancellation",
                lambda: asyncio.gather(*tasks, return_exceptions=True),
                timeout=TASK_CANCEL_TIMEOUT_SEC,
            )
    except Exception as e:
        print(f"[WARNING] Task cleanup error: {e}")

    print("[LOG] *** 애플리케이션 종료 완료 ***")


def create_app() -> FastAPI:
    """Create the FastAPI application"""

    # Create the FastAPI app
    app = FastAPI(
        title="OC Proxy Downloader",
        description="1fichier 다운로드 서비스 (웹소켓 제거, SSE + asyncio)",
        version=CURRENT_VERSION.lstrip("v"),
        lifespan=lifespan
    )

    # Robust ASGI error-handling middleware
    @app.middleware("http")
    async def catch_all_errors(request: Request, call_next):
        try:
            response = await call_next(request)
            return response
        except asyncio.CancelledError:
            # A normal cancellation is simply re-raised
            print("[LOG] Request cancelled - normal during shutdown")
            raise
        except Exception as e:
            error_type = type(e).__name__
            error_msg = str(e)

            print(f"[ERROR] ASGI 미들웨어에서 에러 포착: {error_type}")

            # Special handling for anyio.WouldBlock or stream errors
            if "wouldblock" in error_msg.lower() or "stream" in error_msg.lower():
                print("[ERROR] 스트림 에러 - 안전하게 처리됨")
                return JSONResponse(
                    status_code=499,
                    content={"error": "Stream error handled"}
                )

            return JSONResponse(
                status_code=500,
                content={"error": "Internal server error", "type": error_type}
            )

    # Add middleware. Registration order is reversed at request time, so listing
    # the auth guard after the logger puts it in front of every API handler.
    app.middleware("http")(log_requests)
    app.middleware("http")(require_api_auth)

    # Set up the API router
    api_router = APIRouter()

    # Register the routers
    api_router.include_router(auth.router)
    api_router.include_router(downloads.router)
    api_router.include_router(history_router)
    api_router.include_router(settings.router)
    api_router.include_router(proxy_router)
    api_router.include_router(events.router)
    api_router.include_router(locales.router)
    api_router.include_router(system_router)
    api_router.include_router(audit_router)

    app.include_router(api_router)

    # Add a global exception handler
    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        """Global exception handler - prevents the server from stopping"""
        error_msg = str(exc)
        error_type = type(exc).__name__

        # CancelledError is part of normal shutdown, so it is not treated as an error
        if isinstance(exc, asyncio.CancelledError):
            print(f"[LOG] Task cancelled (normal during shutdown): {_masked_url(str(request.url))}")
            return JSONResponse(
                status_code=499,  # Client Closed Request
                content={"message": "Request cancelled"}
            )

        print(f"[ERROR] 전역 예외 핸들러 활성화: {error_type}")
        print(f"[ERROR] 오류 세부: {error_msg}")
        print(f"[ERROR] 요청 URL: {_masked_url(str(request.url))}")

        # Detailed logging for decompression errors
        if "decompressing" in error_msg.lower():
            print(f"[ERROR] 압축 해제 오류 감지 - 서버 안정성 유지")
        elif "stream" in error_msg.lower() and "closed" in error_msg.lower():
            print(f"[ERROR] 스트림 연결 오류 감지 - 서버 안정성 유지")
        elif "wouldblock" in error_msg.lower():
            print(f"[ERROR] SSE 스트림 블록 오류 - 정상적인 shutdown 과정")

        print(f"[LOG] 예외를 처리하여 서버 계속 실행 중...")

        return JSONResponse(
            status_code=500,
            content={
                "error": "Internal Server Error",
                "message": "서버에서 오류가 발생했지만 서버는 정상 작동 중입니다",
                "type": error_type,
                "details": error_msg if len(error_msg) < 200 else f"{error_msg[:200]}..."
            }
        )
    
    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        """Request validation error handler"""
        print(f"[ERROR] 요청 검증 오류: {exc}")
        print(f"[ERROR] 요청 URL: {_masked_url(str(request.url))}")
        return JSONResponse(
            status_code=422,
            content={"error": "Validation Error", "details": exc.errors()}
        )

    # Static file serving (auto-detects PyInstaller, Docker, and local environments)
    # Configure the frontend static file path (EXE/Docker integration)
    if getattr(sys, 'frozen', False):
        # PyInstaller-bundled environment (EXE) - use the static folder
        bundle_dir = sys._MEIPASS
        frontend_path = os.path.join(bundle_dir, "static")
        print(f"[LOG] PyInstaller detected, serving from: {frontend_path}")
    elif os.environ.get("CONFIG_PATH"):
        # Docker environment - use the static folder
        frontend_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "static")
        print(f"[LOG] Docker environment, serving from: {frontend_path}")
    else:
        # Local development environment - use the dist folder (for integration testing)
        frontend_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "frontend", "dist")
        print(f"[LOG] Local development, serving from: {frontend_path}")

    # Check that the path exists
    if not frontend_path or not os.path.exists(frontend_path):
        print(f"[WARNING] Frontend path not found: {frontend_path}")
        frontend_path = None

    if frontend_path and os.path.exists(frontend_path):
        def index_response():
            # index.html contains the content-hashed bundle names. Browsers and
            # reverse proxies must revalidate it or an old grid bundle can stay
            # visible after deployment (including the old duplicate actions).
            return FileResponse(
                os.path.join(frontend_path, "index.html"),
                headers={
                    "Cache-Control": "no-cache, no-store, must-revalidate",
                    "Pragma": "no-cache",
                    "Expires": "0",
                },
            )

        # Check that the Vite build assets directory is named 'assets'
        assets_dir = os.path.join(frontend_path, "assets")
        if os.path.exists(assets_dir):
            app.mount(
                "/assets", StaticFiles(directory=assets_dir), name="assets")
        else:
            print(f"[WARNING] 'assets' directory not found in {frontend_path}")

        @app.get("/{full_path:path}")
        async def serve_frontend(full_path: str):
            """Serve frontend files"""
            # Exclude API requests
            if full_path.startswith("api/"):
                return JSONResponse(
                    status_code=404,
                    content={"error": "This is an API route, not a frontend asset."}
                )

            # The requested file path
            requested_file_path = os.path.join(frontend_path, full_path)

            # If the path has no file name, or the root is requested, return index.html
            if not os.path.basename(full_path) or not "." in os.path.basename(full_path):
                return index_response()

            # If the file exists, return that file
            if os.path.exists(requested_file_path) and os.path.isfile(requested_file_path):
                return FileResponse(requested_file_path)

            # If the file is missing, return index.html for SPA routing
            else:
                return index_response()
    else:
        # When the frontend was not found in either path
        print("[LOG] No bundled frontend: serving the API only")

        @app.get("/")
        async def root():
            return {"message": "OC Proxy Downloader API", "version": CURRENT_VERSION.lstrip("v")}

    print(f"[LOG] FastAPI app created - Auth: {AUTHENTICATION_ENABLED}")
    return app


async def _run_migrations():
    """Run database migrations.

    SQLite can only add columns via ALTER TABLE (no drop/type change). Every added
    column must be nullable or have a default value. The call is idempotent —
    already-existing columns are filtered out via PRAGMA table_info and SKIPped.
    """
    # (column_name, the DDL fragment appended after ALTER TABLE)
    required_columns = [
        ("started_at", "DATETIME"),
        # Failure classification / retry policy (added 2026-05)
        ("failure_kind", "VARCHAR"),
        ("attempt_count", "INTEGER DEFAULT 0"),
        ("next_retry_at", "DATETIME"),
        ("last_probed_at", "DATETIME"),
        ("attempts_json", "TEXT"),
        # 사용자가 직접 만진 프록시 스위치 (2026-08)
        ("proxy_pinned", "BOOLEAN DEFAULT 0"),
        # 같은 파일의 대체 링크 묶음 (2026-10)
        ("mirror_urls", "TEXT"),
        # 받은 압축 풀기 (2027-01)
        ("extract_state", "VARCHAR"),
        ("extract_note", "VARCHAR"),
        ("extract_path", "VARCHAR"),
    ]

    try:
        db = next(get_db())
        try:
            result = db.execute(text("PRAGMA table_info(download_requests)"))
            existing = {row[1] for row in result.fetchall()}

            for col_name, ddl in required_columns:
                if col_name in existing:
                    continue
                print(f"[LOG] Adding {col_name} column to download_requests")
                db.execute(text(
                    f"ALTER TABLE download_requests ADD COLUMN {col_name} {ddl}"
                ))
                db.commit()
                print(f"[LOG] Migration completed: {col_name} column added")

            # Index for the frequently used filter (failure + next retry time) — idempotent
            db.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_download_requests_failure_kind "
                "ON download_requests(failure_kind)"
            ))
            db.execute(text(
                "CREATE INDEX IF NOT EXISTS ix_download_requests_next_retry_at "
                "ON download_requests(next_retry_at)"
            ))

            # Older releases treated a missing form/link as proof of a host
            # block. It is only proof that extraction failed: re-label those
            # rows so the UI does not keep presenting an invented diagnosis.
            # Explicit 1fichier body-marker blocks are deliberately excluded.
            db.execute(text("""
                UPDATE download_requests
                   SET failure_kind = 'unknown',
                       next_retry_at = NULL,
                       error = CASE
                         WHEN error LIKE '%다운로드 폼을 찾을 수 없음%' THEN
                           '[파싱 실패] 호스터 응답에서 다운로드 폼을 찾지 못했습니다 (원인 미확인)'
                           || char(10) || '조치: 차단으로 확인된 것은 아닙니다. 반복되면 원문 응답과 함께 issue 를 등록해주세요.'
                         ELSE
                           '[파싱 실패] 호스터 응답에서 다운로드 링크를 추출하지 못했습니다 (원인 미확인)'
                           || char(10) || '조치: 차단으로 확인된 것은 아닙니다. 반복되면 원문 응답과 함께 issue 를 등록해주세요.'
                       END
                 WHERE failure_kind IN ('blocked', 'unknown')
                   AND (
                        error LIKE '%다운로드 폼을 찾을 수 없음%'
                        OR error LIKE '%다운로드 링크를 찾을 수 없음%'
                   )
                   AND error NOT LIKE '%1fichier 차단:%'
            """))
            db.commit()
        except Exception as e:
            print(f"[ERROR] Migration failed: {e}")
            db.rollback()
        finally:
            db.close()

    except Exception as e:
        print(f"[ERROR] Migration setup failed: {e}")
