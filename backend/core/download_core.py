# -*- coding: utf-8 -*-
"""
Async download core module
- Unified SSE messaging
- Async download logic
- Real-time status updates
"""

import asyncio
import aiofiles
import aiohttp
import os
import time
import datetime
import json
import re
import traceback
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Optional, Dict, Any, AsyncGenerator, List, Tuple
from sqlalchemy.orm import Session
from sqlalchemy import func
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .models import DownloadRequest, HostAdmissionState, StatusEnum
from .config import get_download_path, get_config
from .db import SessionLocal
from services.sse_manager import sse_manager
from services.notification_service import send_telegram_start_notification, send_telegram_notification
from services.ouo_unwrap_service import is_ouo_url, unwrap_if_ouo
from utils.file_helpers import (
    PART_SUFFIX, assert_room_for, download_file_content, ensure_own_part, finish_part, generate_file_path, release_parts,
)
from core import db_async
from core import live_progress
from core.slots import DownloadSlots, slot_without_session
from core.host_policy import (
    SITE_DOWNLOAD_LIMITS, canonical_host, host_key_for_url,
    http_failure_message, is_single_download_refusal, is_host_rate_limit,
)
from core.resume import (
    PROBE_RANGE,
    RANGE_NOT_SATISFIABLE,
    complete_length,
    effective_initial_size,
    probed_complete_length,
    total_size_from_content_length,
    ResumeMismatch,
    content_range_start,
    resume_offset,
)
from core.proxy_manager import proxy_manager
from urllib.parse import urlparse, unquote, urlunparse
from core.models import ProxyStatus, UserProxy
from core.simple_parser import (
    derive_display_name,
    parse_1fichier_simple_sync,
    preparse_1fichier_standalone,
    choose_1fichier_parse_url,
    is_1fichier_placeholder_name,
    PreparseDeadLinkError,
    PreparseBlockedError,
)
from core.hoster_parsers import (
    fetch_special_hoster_file_info_sync,
    get_flaresolverr_context_for_url,
    is_special_hoster_url,
    requires_direct_hoster_session,
    parse_special_hoster_sync,
)
from core.error_messages import (
    apply_failure_to_request,
    classify_error,
    KIND_BLOCKED,
    KIND_CLOUDFLARE,
    KIND_DAILY_QUOTA,
    KIND_SLOT_BUSY,
    KIND_BROWSER_PARSE,
    KIND_PROXY_BLOCKED,
    KIND_QUEUED,
    KIND_RATE_LIMITED,
    KIND_TRANSIENT,
    next_fichier_quota_check,
)
from core.executors import parse_executor_for, run_parser_with_start_notification
from core.mega_hoster import (
    MegaApiError,
    download_mega_file,
    fetch_mega_file_info,
    is_mega_url,
    mega_error_message,
    parse_mega_url,
)
from core import fichier_auth
from core import cancel_signal
from core.connectivity import is_online
from core.desktop_browser import is_desktop
from core.terabox_share import terabox_cookie_domain, terabox_download_error
from core.generic_links import google_drive_confirmation, read_confirmation_body
from core.link_containers import is_container_url, resolve_container_sync, admission_url
from core.hoster_common import HosterParseError
from core.i18n import get_translations
from core.throttle import throttle


DEFAULT_DOWNLOAD_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

# Retry caps — 한 번의 시도 안에서 도는 횟수다. 바깥 자동 재시도(종류별 3회)와
# 곱해지므로 여기가 크면 호스터가 보는 요청 수는 세 자리가 된다. 프록시 파싱이
# 100 이었을 때, 링크 하나가 최대 300번 같은 페이지를 요청했다. 프록시를 바꿔가며
# 두드려도 호스터 쪽에서는 그냥 계속 오는 요청이고, 안 되는 링크는 3번 안에 이미
# 안 된다. 세 곳 모두 3회로 맞춘다.
MAX_PROXY_PARSE_RETRIES_CAP = 1
MAX_DOWNLOAD_RETRIES_PROXY_CAP = 1
MAX_DOWNLOAD_RETRIES_LOCAL = 1


def _retry_special_parse_on_next_proxy(raw_error: str) -> bool:
    """Only a transport failure can justify another proxy during one parse.

    A host saying 404, rate limited, captcha, no file, or an unexpected page
    will say the same thing to the next proxy. Rotating for those errors makes
    one queued item contact the host several times before its first failure is
    even recorded.
    """
    if classify_error("파싱", raw_error).kind != KIND_TRANSIENT:
        return False
    lowered = raw_error.lower()
    return any(marker in lowered for marker in (
        "timeout", "timed out", "connection reset", "connection refused",
        "name or service not known", "temporary failure in name resolution",
        "proxyerror", "proxy error",
    ))

# 1fichier free-tier host backoff. When 1fichier rejects the download form or
# signals a quota block, the server IP is flagged — hammering it just cascades
# the same block to every queued download. Instead, pause ALL 1fichier-local
# downloads for an increasing cooldown (reset on the next success), so a flagged
# IP gets time to recover the way slow manual pacing used to.
FICHIER_HOST_BACKOFF_SECONDS = (1800, 3600, 7200, 7200)  # 30m → 1h → 2h (capped)

# SITE_DOWNLOAD_LIMITS is shared with browser host identity in host_policy.

# Smart-download concurrency defaults (overridable via config.json).
# - GLOBAL ceiling: hard cap on total simultaneous downloads (the "max download
#   count"). Held only AFTER a per-host slot is acquired, so it bounds the total
#   without ever letting one host's queue block another host.
# - PER-HOST default: hosts not in SITE_DOWNLOAD_LIMITS each get their own queue
#   of this size, instead of all sharing a single pool. This is what lets a
#   small file on host B start while big files saturate host A.
DEFAULT_MAX_CONCURRENT_DOWNLOADS = 8
DEFAULT_MAX_PER_HOST_DOWNLOADS = 3
# Sane bounds so a bad config value can't open unlimited sockets or stall everything.
CONCURRENCY_MIN = 1
CONCURRENCY_MAX = 32

# --- Egress -----------------------------------------------------------------
# 1fichier's free tier allows one download at a time from an address. So the
# slots are a property of (host, egress), not of the host alone. Adding a proxy
# egress therefore adds a second set of slots instead of splitting the first.
# `use_proxy` on the request is what selects the egress; these names key the
# semaphores and the 1fichier backoff state.
EGRESS_DIRECT = "direct"
EGRESS_VPN = "vpn"
# "manual" is the default and means the app does not choose: whatever the item's
# own proxy toggle says stands. It is separate from "direct" on purpose — a
# setting labelled "direct only" has to actually force direct, and if that were
# the default it would silently reset the per-item toggle every existing user
# already relies on.
ROUTE_MANUAL = "manual"
DOWNLOAD_ROUTES = (ROUTE_MANUAL, "direct", "vpn", "auto", "balance")
DEFAULT_DOWNLOAD_ROUTE = ROUTE_MANUAL
# How long a host is assumed to keep refusing an egress. Long enough not to waste
# the queue re-learning it, short enough that a new exit IP gets a chance.
EGRESS_BLOCK_TTL = datetime.timedelta(hours=6)

# See core.config DEFAULT_CONFIG["host_egress_deny"] for the shipped policy and
# the measurements behind it. Kept out of this module on purpose: a denial the
# user cannot lift without editing source and cutting a release is not a policy,
# it is a wall.


def egress_denied_for_host(host_key: str, egress: str) -> bool:
    """Whether `host_key` is configured never to serve `egress`.

    Read from config on every call so a user can lift or add a denial without a
    redeploy. The shipped default was measured against exactly one VPN exit
    (Surfshark JP); a different exit may well work, and a hoster can change its
    mind — MegaUp just changed its whole link scheme — so this must not be
    something only a source edit can undo.

    A hand-edited config.json can hold anything, so an entry that is not a list
    of egress names denies nothing rather than crashing the download path or
    silently blocking an egress the user never named.
    """
    policy = get_config().get("host_egress_deny")
    if not isinstance(policy, dict):
        return False
    denied = policy.get(host_key)
    if not isinstance(denied, (list, tuple, set, frozenset)):
        return False
    return egress in denied


def _read_download_route() -> str:
    """Read the configured route, falling back to direct on anything unknown."""
    route = str(get_config().get("download_route", DEFAULT_DOWNLOAD_ROUTE) or "").strip().lower()
    return route if route in DOWNLOAD_ROUTES else DEFAULT_DOWNLOAD_ROUTE


def egress_of(use_proxy) -> str:
    return EGRESS_VPN if use_proxy else EGRESS_DIRECT


def _read_concurrency_limits() -> tuple:
    """Read (global_ceiling, per_host_default) from config, clamped to sane bounds.

    External/user data, so validate at the boundary and fall back to defaults on
    anything non-numeric instead of letting a bad value break admission control.
    """
    cfg = get_config()

    def _clamp(value, fallback):
        try:
            n = int(value)
        except (TypeError, ValueError):
            return fallback
        return max(CONCURRENCY_MIN, min(CONCURRENCY_MAX, n))

    global_ceiling = _clamp(cfg.get("max_concurrent_downloads"), DEFAULT_MAX_CONCURRENT_DOWNLOADS)
    per_host_default = _clamp(cfg.get("max_per_host_downloads"), DEFAULT_MAX_PER_HOST_DOWNLOADS)
    # Per-host can never exceed the global ceiling — that would be meaningless.
    per_host_default = min(per_host_default, global_ceiling)
    return global_ceiling, per_host_default

# Wait limit for when the SSE callback pushes a message to the main loop's event queue.
# Too long blocks the sync executor thread; too short drops SSE under heavy load.
SSE_CALLBACK_TIMEOUT_SEC = 1.0

# Wait limit for a download task to respond to cancellation.
TASK_CANCEL_TIMEOUT_SEC = 1.0

# Hard cap on resolving a special-hoster page (MegaUp/DataNodes/etc.) to its
# final link. The underlying calls (cloudscraper + up to two FlareSolverr
# solves + a requests fetch) are each individually bounded, but if any of them
# stalls — e.g. FlareSolverr unreachable/co-located behind a hung socket, or a
# server that sends headers then trickles the body — the download can sit in
# the "parsing" state indefinitely and never release its per-site semaphore.
# Exceeding this cap fails the download with a clear message and frees the slot.
SPECIAL_HOSTER_PARSE_TIMEOUT_SEC = 300  # 5 minutes

# Special-hoster per-request download nodes (e.g. node42.datanodes.to) are
# assigned per file, and the file is pinned to its node — so re-resolving the
# page hands back the SAME node. When that node has a transient outage (connect
# timeout / reset / refused) the stable node URL itself recovers within seconds,
# and the existing .part resumes via a Range request. So on a node connection
# failure, retry the SAME url on this short backoff BEFORE falling through to a
# (futile, same-node) re-parse or a hard failure.
SPECIAL_NODE_RETRY_BACKOFF_SEC = ()  # no immediate reconnect/reparse loop
STREAM_INCOMPLETE_RETRY_BACKOFF_SEC = (3, 10, 20)
# Drops that still moved the file forward do not count against the backoff above.
MAX_PROGRESS_RESUMES = 100
# A silent connection is dropped and resumed after this long.
TRANSFER_TIMEOUT = aiohttp.ClientTimeout(total=None, connect=60, sock_read=120)
OFFLINE_POLL_SEC = 5
OFFLINE_MAX_WAIT_SEC = 2 * 3600


# 파일 대신 페이지를 받아놓고 완료 처리하면 안 된다.
#
# 호스터는 실패를 200 으로 돌려준다 — 캡차, Cloudflare 챌린지, 미러 선택
# 페이지, "링크 만료" 안내가 전부 정상 응답으로 온다. 그걸 그대로 저장하고
# done 으로 찍으면 사용자는 받은 줄 알고, 그 쓰레기가 압축 해제·라이브러리
# 등록까지 그대로 흘러간다. 실측: multiup 미러 목록 HTML 57KB 가
# "R-Type Tactics I-II Cosmos ....part2.rar" 이라는 이름으로 done 이 됐다.
#
# 예전에는 Content-Type 검사가 is_special_hoster_url() 로 게이팅돼 있어서
# 등록되지 않은 호스터는 통째로 빠져나갔다. HTML 은 어느 호스터에서 오든
# 파일이 아니므로 게이트 없이 본다.
_HTML_SNIFF_MARKERS = (b"<!doctype", b"<html", b"<?xml", b"<head", b"<script")

# 그 HTML 이 호스터가 준 게 아닐 수도 있다.
#
# 공유기의 웹필터(ASUS AiProtection 등)나 ISP 차단은 요청을 가로채 차단 안내
# 페이지를 200 으로 돌려준다. 겉모습은 캡차 페이지와 똑같지만 원인도 조치도
# 완전히 다르다 — 아무리 재시도해도 내 공유기가 막고 있는 건 안 열린다.
# 실측: megaup 의 최종 노드(e7.megaupdownup.org)가 blocking.asus.hns.tm 로
# 리다이렉트하는 179 바이트짜리 페이지로 돌아왔고, 사용자에게는
# "Cloudflare 챌린지가 걸렸다" 라고 표시됐다.
_NETWORK_BLOCK_MARKERS = (
    "blocking.asus.hns.tm",  # ASUS AiProtection / Trend Micro HNS
    "warning.or.kr",         # 방송통신심의위원회 (국내 ISP) 차단 안내
)
_BLOCK_PAGE_SNIFF_BYTES = 2048
# A filter that intercepts :443 answers the TLS handshake in plaintext HTTP, and
# that is precisely what OpenSSL reports as WRONG_VERSION_NUMBER: bytes arrived,
# they just were not TLS. Measured on e7.megaupdownup.org — :443 gave this error
# while :80 served the AiProtection block page. The block page never reaches the
# failing request, so the failure has to go and fetch it.
_PLAINTEXT_ON_TLS_PORT_MARKER = "wrong_version_number"
_BLOCK_PROBE_TIMEOUT_SEC = 10


def looks_like_plaintext_on_tls_port(error_text: str) -> bool:
    """Whether a connection error means something answered :443 without TLS."""
    return _PLAINTEXT_ON_TLS_PORT_MARKER in (error_text or "").lower()


def _network_block_notice(preview: bytes) -> str:
    """차단 안내 페이지면 그렇게 말하는 메시지, 아니면 빈 문자열."""
    text = preview.decode("utf-8", "ignore").lower()
    for marker in _NETWORK_BLOCK_MARKERS:
        if marker in text:
            return (
                f"네트워크차단페이지: 공유기/ISP 필터가 이 주소를 가로채 "
                f"차단 안내 페이지를 돌려줬습니다 ({marker})"
            )
    return ""


def _sni_block_notice(hostname: str) -> str:
    """:80 은 살아 있는데 :443 TLS 만 깨진 조합의 안내 메시지.

    차단 안내 페이지를 내놓는 필터(네트워크차단페이지)와 달리 SNI 차단은
    :80 에 흔적을 남기지 않는다 — ClientHello 의 SNI 를 보고 TLS 연결만
    깬다. 그래서 "TLS 핸드셰이크 실패 + :80 정상 HTTP 응답" 이면 회선이
    이 도메인의 TLS 를 차단 중이라는 뜻이고, 같은 회선에서 직접 받을
    방법은 없다. 프록시/VPN 경유가 유일한 출구다.
    """
    return (
        f"회선SNI차단의심: 이 회선에서 {hostname or '대상 호스트'} 의 TLS(443) 연결만 "
        f"실패합니다 (평문 :80 은 정상 응답). 공유기/ISP 의 SNI 차단으로 보이므로 "
        f"프록시/VPN 경유로 다시 받으세요."
    )


def _read_head(path: str, size: int = _BLOCK_PAGE_SNIFF_BYTES) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(size)
    except OSError:
        return b""


def _looks_like_html(head: bytes) -> bool:
    stripped = head.removeprefix(b"\xef\xbb\xbf").lstrip()[:256].lower()
    return any(stripped.startswith(m) for m in _HTML_SNIFF_MARKERS)


def assert_downloaded_a_real_file(req, downloaded_size: int, content_type: str = "") -> None:
    """완료 처리 직전에 실제 파일을 받았는지 확인한다. 아니면 예외를 던져
    실패 경로로 보낸다 — 실패는 실패로 남아야 재시도·미러 교체가 가능하다."""
    assert_resolved_file_url(getattr(req, "url", ""))
    mime = (content_type or "").lower()
    if "text/html" in mime or "application/xhtml+xml" in mime:
        raise Exception("호스팅 최종 링크가 파일 대신 HTML/보안 확인 페이지를 반환함")
    if "application/json" in mime and not (getattr(req, "file_name", None) or "").lower().endswith(".json"):
        raise Exception("호스팅 최종 링크가 파일 대신 JSON 오류 페이지를 반환함")

    path = getattr(req, "save_path", None)
    if not path or not os.path.isfile(path):
        raise Exception("완료 확인 실패: 실제 다운로드 파일이 없습니다")
    actual_size = os.path.getsize(path)
    if actual_size <= 0 or downloaded_size != actual_size:
        raise Exception(f"완료 확인 실패: 파일 크기가 전송 기록과 다릅니다 ({actual_size}/{downloaded_size} bytes)")
    head = _read_head(path)
    if _looks_like_html(head):
        if is_single_download_refusal(head.decode("utf-8", "ignore")):
            raise Exception("호스팅 파일 서버: only one file at a time")
        raise Exception(
            _network_block_notice(head)
            or "받은 내용이 파일이 아니라 HTML 페이지입니다 (캡차/미러 목록/차단 페이지)"
        )

    # Content-Length 를 받았는데 그보다 적게 받았으면 끊긴 것이다.
    total = getattr(req, "total_size", 0) or 0
    if total > 0 and downloaded_size < total:
        raise Exception(
            f"전송이 중간에 끊겼습니다 ({downloaded_size}/{total} bytes)"
        )


def assert_resolved_file_url(url: str) -> None:
    """A container must never reach file I/O, even with saved metadata."""
    if is_container_url(url):
        raise HosterParseError("링크 컨테이너에서 실제 파일 주소를 추출하지 못했습니다. 컨테이너 HTML은 파일로 저장하지 않습니다.")


def _clear_failure_metadata(req) -> None:
    """On a successful completion, wipe leftover failure flags so the row no
    longer carries a stale ``error`` / ``failure_kind`` / ``next_retry_at`` /
    ``attempt_count`` into the 완료됨 tab. Retries that succeed shouldn't keep
    dragging the old failure label, tooltip text, or cooldown countdown.
    ``hasattr`` guards keep this safe on older schema versions.
    """
    req.error = None
    if hasattr(req, "failure_kind"):
        req.failure_kind = None
    if hasattr(req, "next_retry_at"):
        req.next_retry_at = None
    if hasattr(req, "attempt_count"):
        req.attempt_count = 0


def _build_proxy_dict(proxy_addr: Optional[str]) -> Optional[Dict[str, str]]:
    """Convert ``proxy_addr`` (e.g. ``1.2.3.4:8080``) into the proxies dict that
    requests/aiohttp accept. Returns None if given None.

    HTTPS traffic is also CONNECT-tunneled through the HTTP proxy, so the https
    key keeps the ``http://`` scheme.
    """
    if not proxy_addr:
        return None
    url = f"http://{proxy_addr}"
    return {"http": url, "https": url}


def get_fichier_account_cookies() -> Dict[str, str]:
    """Log in with the 1fichier credentials saved in the config and return the session cookies dict.

    Returns an empty dict if there are no credentials or login fails (the caller proceeds as a guest).
    """
    try:
        cfg = get_config()
        email = (cfg.get("fichier_email") or "").strip()
        password = cfg.get("fichier_password") or ""
        if not email or not password:
            return {}
        return fichier_auth.get_session_cookies(email, password)
    except fichier_auth.FichierLoginError as exc:
        print(f"[WARNING] 1fichier 로그인 실패 (게스트로 진행): {exc}")
        return {}
    except Exception as exc:
        print(f"[WARNING] 1fichier 자격증명 처리 중 예외 (게스트로 진행): {exc}")
        return {}


def build_download_cookie_options(cookies: Dict[str, str], url: str) -> dict:
    if not cookies.get("ndus"):
        return {"cookies": cookies}
    options = {"cookies": {key: value for key, value in cookies.items() if key != "ndus"}}
    domain = terabox_cookie_domain(url)
    if domain:
        jar = aiohttp.CookieJar()
        scoped = SimpleCookie({"ndus": cookies["ndus"]})
        scoped["ndus"]["domain"] = domain
        scoped["ndus"]["path"] = "/"
        scoped["ndus"]["secure"] = True
        jar.update_cookies(scoped)
        options["cookie_jar"] = jar
    return options


def build_download_headers(user_agent: Optional[str] = None, referer: Optional[str] = None) -> Dict[str, str]:
    """Build headers to send the download request in the same context as the parsing session.

    1fichier download servers like a-X.1fichier.com often return a 404 when the
    User-Agent / Referer are missing. The caller should pass the same values it
    used during the parsing stage.
    """
    headers = {
        "User-Agent": user_agent or DEFAULT_DOWNLOAD_USER_AGENT,
        "Accept": "*/*",
        "Accept-Encoding": "identity",
        "Connection": "keep-alive",
    }
    if referer:
        headers["Referer"] = referer
    return headers


def _should_replace_file_name(current_name: Optional[str], new_name: Optional[str]) -> bool:
    """Replace the name when the current one is missing, a placeholder, or a bare
    code without an extension (e.g. a DataNodes file code) and a real name exists."""
    return bool(new_name) and _name_needs_resolution(current_name)


def _apply_hoster_file_info(req: DownloadRequest, file_info) -> bool:
    """Keep observed metadata on both successful and refused parser attempts."""
    if not isinstance(file_info, dict):
        return False
    changed = False
    name = file_info.get("name")
    if isinstance(name, str) and _should_replace_file_name(req.file_name, name):
        req.file_name = name
        changed = True
    size = file_info.get("size")
    if isinstance(size, str) and size and not req.file_size:
        req.file_size = size
        changed = True
    exact_size = file_info.get("size_bytes")
    if isinstance(exact_size, int) and not isinstance(exact_size, bool) and exact_size >= 0:
        total_size = exact_size
    else:
        total_size = _size_text_to_bytes(size) if isinstance(size, str) else 0
    if total_size > 0 and not req.total_size:
        req.total_size = total_size
        changed = True
    return changed


_CD_FILENAME_STAR = re.compile(r"filename\*\s*=\s*[^']*''([^;]+)", re.IGNORECASE)
_CD_FILENAME = re.compile(r'filename\s*=\s*"?([^";\r\n]+)"?', re.IGNORECASE)


def _filename_from_disposition(disposition: Optional[str]) -> str:
    """Extract the filename from a Content-Disposition header (RFC 5987 aware)."""
    if not disposition:
        return ""
    match = _CD_FILENAME_STAR.search(disposition)
    if match:
        return unquote(match.group(1)).strip().strip('"')
    match = _CD_FILENAME.search(disposition)
    if match:
        return match.group(1).strip()
    return ""


# A failed MultiUp mirror goes back through MultiUp almost at once: the next
# mirror is another host, so nothing here is waiting out a refusal.
MIRROR_FALLBACK_DELAY_SEC = 5


# MultiUp answered, but every mirror it lists for this one file is gone. That
# says nothing about MultiUp itself; holding the host for it stopped every other
# MultiUp link for an hour on 2026-10-13.
_DEAD_MIRROR_SET_MESSAGES = (
    "MultiUp 모든 지원 미러 실패",
    "MultiUp에 자동 다운로드 가능한 미러가 없음",
)


def _is_dead_mirror_set(error: str) -> bool:
    return any(message in error for message in _DEAD_MIRROR_SET_MESSAGES)


def _resolve_container(source: str, skip_hosts) -> str:
    """The file address behind a container link.

    ouo answers its own form chain over plain HTTP in seconds; that is the
    resolver oc-scraper runs. The browser click is only the fallback: on
    2026-10-13 a popunder ad took the press on both ouo links sent, and they
    failed although the HTTP chain resolved each one.
    """
    if is_ouo_url(source):
        resolved = unwrap_if_ouo(source)
        if resolved and resolved != source:
            return resolved
    return resolve_container_sync(source, skip_hosts)


def _is_multiup_url(url: str) -> bool:
    return canonical_host(urlparse(url or "").hostname) == "multiup.io"


def _filename_from_url(url) -> str:
    """The file name a storage address carries in its last path segment.

    Send.now and send.cm hand out ``/d/<token>/<file name>`` with no
    Content-Disposition. A segment without a real extension (a token, a code) is
    not a name.
    """
    segment = unquote(urlparse(str(url or "")).path.rstrip("/").rsplit("/", 1)[-1])
    return "" if _name_needs_resolution(segment) else segment


def _name_needs_resolution(name: Optional[str]) -> bool:
    """True when the stored name is missing, a placeholder, or a bare code
    without an extension — i.e. we should prefer the server-provided filename."""
    if not name:
        return True
    if is_1fichier_placeholder_name(name):
        return True
    # A site hostname or a version in the collector's display label is not a
    # filename extension. Prefer the authoritative parser/GET filename there.
    if canonical_host(name.strip()) in SITE_DOWNLOAD_LIMITS:
        return True
    suffix = os.path.splitext(name)[1]
    return not bool(re.fullmatch(r"\.[A-Za-z0-9]{1,10}", suffix))


def _size_text_to_bytes(size_text: Optional[str]) -> int:
    """Convert a displayed size like ``2.19 GB`` into bytes. Returns 0 on failure."""
    if not size_text:
        return 0
    match = re.search(r'(\d+(?:\.\d+)?)\s*(KB|MB|GB|TB)', size_text, re.IGNORECASE)
    if not match:
        return 0
    value = float(match.group(1))
    unit = match.group(2).upper()
    multipliers = {'KB': 1024, 'MB': 1024**2, 'GB': 1024**3, 'TB': 1024**4}
    return int(value * multipliers.get(unit, 1))


def _format_bytes(num: int) -> str:
    """Render a byte count as a display string (e.g. ``70.40 MB``).

    Used for hosts that report raw byte sizes (MEGA), so the UI's file_size
    column matches the page-string sizes other hosters provide.
    """
    size = float(max(0, num))
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{int(size)} B" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} TB"


def _status_after_failure(verdict) -> StatusEnum:
    """The status a classified failure leaves behind.

    A KIND_QUEUED verdict is not a failure — the link is waiting its turn on our
    own per-site slot and was never sent. Marking it `failed` made the grid count
    45 waiting items as failures in one run, which is the difference between "the
    queue is working through a backlog" and "everything is broken".

    It still carries next_retry_at, which is what the sweeper keys on to tell a
    scheduled wait from a download parked behind a semaphore by a live task.
    """
    return StatusEnum.pending if verdict.kind == KIND_QUEUED else StatusEnum.failed


def assert_range_answered(response, offset: int) -> None:
    """A 206 that starts somewhere else would leave a hole or a repeat in the file."""
    start = content_range_start(response.headers.get("Content-Range")) if offset > 0 else None
    if start is not None and start != offset:
        raise Exception(f"이어받기 위치가 다릅니다 ({start}/{offset} bytes): 전송이 중간에 끊겼습니다")


def _is_line_error(error: BaseException) -> bool:
    """Failures of the connection itself, as opposed to an answer we disliked."""
    return isinstance(error, (
        aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, asyncio.TimeoutError, ConnectionError,
    ))


class DownloadCore:
    """Async download core"""

    def __init__(self):
        self.shutting_down = False
        self.download_tasks: Dict[int, asyncio.Task] = {}
        # Concurrency limit for 1fichier local downloads (to work around the free-tier limit).
        # One slot PER EGRESS: the free-tier cap is per IP, so a proxy egress gets
        # its own slot rather than queueing behind the direct one.
        self.MAX_FICHIER_LOCAL_DOWNLOADS = 1
        self._fichier_semaphores: Dict[str, asyncio.Semaphore] = {}
        # Smart-download admission control. Every non-1fichier-local download
        # acquires its per-host semaphore first (host isolation), then the global
        # ceiling (total cap). Limits come from config so the user can tune them.
        self.MAX_CONCURRENT_DOWNLOADS, self.MAX_PER_HOST_DOWNLOADS = _read_concurrency_limits()
        self.total_download_semaphore = DownloadSlots(self.MAX_CONCURRENT_DOWNLOADS)
        throttle.set_limit_mb(get_config().get("speed_limit_mb"))
        # Existing host queues survive configuration updates.
        self._site_semaphores: Dict[str, DownloadSlots] = {}
        # Mirror hosts already failed per row, so a MultiUp link moves on.
        self._mirrors_tried: Dict[int, frozenset] = {}
        self._learned_host_limits: Dict[str, int] = {}
        self._host_cooldown_until: Dict[str, datetime.datetime] = {}
        self._parse_semaphores: Dict[str, asyncio.Semaphore] = {}
        # Metadata shares host admission with link generation and transfers.
        # Bound metadata work across sites as well as within each site's parser.
        self.MAX_SPECIAL_PREPARSE = 4
        self.special_preparse_semaphore = asyncio.Semaphore(self.MAX_SPECIAL_PREPARSE)
        # For throttling SSE message frequency
        self.last_sse_time: Dict[int, float] = {}  # Last SSE send time per download
        self.SSE_THROTTLE_INTERVAL = 10.0  # Send SSE only every 10 seconds
        self.SSE_THROTTLE_COUNT = 50  # Send SSE only every 50 failures
        # 1fichier-local host backoff state (see FICHIER_HOST_BACKOFF_SECONDS).
        # A consecutive block streak lengthens the cooldown; a success resets it.
        # Some hosts refuse an egress outright — 1fichier answers a datacentre IP
        # with "Accès restreint / professional infrastructure detected". Retrying
        # that egress can only fail, so the verdict is remembered per (host,
        # egress) and routing stops choosing it. Time-boxed because the reason is
        # the IP, and the proxy's exit address can change.
        self._egress_blocked: Dict[str, datetime.datetime] = {}

        # Backoff state is per egress too — a flagged IP must not pause the other
        # egress, which is the whole point of having a second one.
        self._fichier_cooldown_until: Dict[str, Optional[datetime.datetime]] = {}
        self._fichier_block_streak: Dict[str, int] = {}
        # Deadline of the last quota wait, to notice a reset that did not free it.

    def refresh_concurrency_settings(self) -> None:
        """Update existing queues; holders drain before admitting more work."""
        throttle.set_limit_mb(get_config().get("speed_limit_mb"))
        self.MAX_CONCURRENT_DOWNLOADS, self.MAX_PER_HOST_DOWNLOADS = _read_concurrency_limits()
        self.total_download_semaphore.set_limit(self.MAX_CONCURRENT_DOWNLOADS)
        for slot_key, slots in tuple(self._site_semaphores.items()):
            host_key = slot_key.partition("@")[0]
            slots.set_limit(self._host_limit(host_key))
        print(
            f"[LOG] 동시 다운로드 설정 갱신 → 전체 {self.MAX_CONCURRENT_DOWNLOADS}개 / "
            f"호스트당 {self.MAX_PER_HOST_DOWNLOADS}개"
        )

    def _resolve_host_limit(self, url: Optional[str]) -> tuple:
        """Resolve the source host; the operator setting is always a ceiling."""
        host_key = host_key_for_url(url)
        return host_key, self._host_limit(host_key)

    def _host_limit(self, host_key: str) -> int:
        return min(
            self.MAX_PER_HOST_DOWNLOADS,
            SITE_DOWNLOAD_LIMITS.get(host_key, 1),
            self._learned_host_limits.get(host_key, self.MAX_PER_HOST_DOWNLOADS),
        )

    async def _run_special_parser(self, url: str, parse_call):
        timeout = 960 if host_key_for_url(url) == "filecrypt.cc" else SPECIAL_HOSTER_PARSE_TIMEOUT_SEC
        return await self._run_parser(url, parse_call, timeout)

    async def _run_parser(self, url: str, parse_call, timeout=None):
        """Serialize resolution per site while allowing parallel file transfers.

        Executor work cannot be cancelled once running. Keep its site slot
        until the actual thread finishes, even if our download times out/stops.
        Queue waiting does not spend the parser's network timeout.
        """
        key = host_key_for_url(url)
        slots = self._parse_semaphores.setdefault(key, asyncio.Semaphore(1))
        await slots.acquire()
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        def notify_started():
            if not loop.is_closed():
                loop.call_soon_threadsafe(started.set)
        try:
            future = loop.run_in_executor(
                parse_executor_for(url),
                lambda: run_parser_with_start_notification(
                    parse_call, notify_started,
                    defer_until_browser_slot=(key == "filecrypt.cc"),
                ),
            )
        except BaseException:
            slots.release()
            raise

        def finished(result):
            slots.release()
            if not result.cancelled():
                result.exception()  # consume failures after the caller timed out

        future.add_done_callback(finished)
        start_waiter = asyncio.create_task(started.wait())
        try:
            # Executor and browser queue waits are scheduling, not execution.
            # A refusal before admission completes is surfaced by the future.
            await asyncio.wait({future, start_waiter}, return_when=asyncio.FIRST_COMPLETED)
            return await asyncio.wait_for(asyncio.shield(future), timeout=timeout)
        finally:
            start_waiter.cancel()

    def _register_host_refusal(self, req, host_key: str, slot_key: str):
        """Respect a host's wait across queued files, not just this one file."""
        try:
            attempts = json.loads(getattr(req, "attempts_json", None) or "[]")
            raw = attempts[-1].get("raw", "") if attempts else ""
        except (ValueError, TypeError, KeyError, AttributeError):
            raw = ""
        if _is_dead_mirror_set(raw) or _is_dead_mirror_set(getattr(req, "error", None) or ""):
            # Checked here, not at one call site: the same failure is recorded
            # again by the task's outer handler, which held MultiUp anyway.
            return False
        kind = getattr(req, "failure_kind", None)
        # auth_required is about this one file (too large for free, password,
        # permission); waiting never clears it and other files are unaffected.
        refusal_kinds = {KIND_RATE_LIMITED, KIND_CLOUDFLARE, KIND_BLOCKED,
                         KIND_BROWSER_PARSE, KIND_PROXY_BLOCKED, KIND_SLOT_BUSY}
        if kind not in refusal_kinds and not is_host_rate_limit(raw):
            return False
        # A host wait applies to *other* queued files even when this file has
        # no automatic retry scheduled. Never discard a long Retry-After.
        explicit_wait = classify_error("", raw).retry_after_seconds or 0
        until = datetime.datetime.now() + datetime.timedelta(
            seconds=max(1800 if kind == KIND_RATE_LIMITED else 3600, explicit_wait + 60)
        )
        scheduled = getattr(req, "next_retry_at", None)
        if scheduled:
            until = max(until, scheduled)
        self._host_cooldown_until[slot_key] = max(
            until, self._host_cooldown_until.get(slot_key, until)
        )
        if is_single_download_refusal(raw):
            self._learned_host_limits[host_key] = 1
            for key, slots in self._site_semaphores.items():
                if key.partition("@")[0] == host_key:
                    slots.set_limit(1)
        return True

    async def _record_host_refusal(self, req, db, host_key: str, slot_key: str):
        if not self._register_host_refusal(req, host_key, slot_key):
            return
        statement = sqlite_insert(HostAdmissionState).values(
            slot_key=slot_key,
            max_downloads=self._learned_host_limits.get(host_key),
            cooldown_until=self._host_cooldown_until[slot_key],
        )
        # Concurrent failures must neither insert duplicate keys nor shorten
        # the already recorded wait. A generic 429 cannot erase a learned cap.
        statement = statement.on_conflict_do_update(
            index_elements=[HostAdmissionState.slot_key],
            set_={
                "max_downloads": func.coalesce(
                    statement.excluded.max_downloads, HostAdmissionState.max_downloads
                ),
                "cooldown_until": func.coalesce(func.max(
                    HostAdmissionState.cooldown_until, statement.excluded.cooldown_until
                ), statement.excluded.cooldown_until),
            },
        )
        await asyncio.to_thread(db.execute, statement)
        await db_async.commit(db)

    async def restore_host_admission(self, db):
        """Restore safety state before starting the pending/retry queues."""
        rows = await db_async.all_rows(db.query(HostAdmissionState))
        now = datetime.datetime.now()
        for row in rows:
            host, separator, egress = row.slot_key.partition("@")
            if not separator or egress not in (EGRESS_DIRECT, EGRESS_VPN):
                continue
            host = canonical_host(host)
            if row.max_downloads == 1:
                self._learned_host_limits[host] = 1
            if row.cooldown_until and row.cooldown_until > now:
                key = f"{host}@{egress}"
                self._host_cooldown_until[key] = max(
                    row.cooldown_until, self._host_cooldown_until.get(key, row.cooldown_until)
                )
        for key, slots in tuple(self._site_semaphores.items()):
            slots.set_limit(self._host_limit(key.partition("@")[0]))

    async def _await_host_cooldown(self, req, db, slot_key: str):
        target = self._host_cooldown_until.get(slot_key)
        if not target or target <= datetime.datetime.now():
            return
        req.status = StatusEnum.pending
        req.next_retry_at = target
        await db_async.commit(db)
        await self.send_download_update(req.id, {
            "status": "pending", "message": "호스트 요청 제한이 풀리기를 기다리는 중...",
            "next_retry_at": target.isoformat(),
        })
        while target > datetime.datetime.now():
            await db_async.refresh(db, req)
            if req.status == StatusEnum.stopped or cancel_signal.is_cancelled(req.id):
                return
            await asyncio.sleep(min(2, (target - datetime.datetime.now()).total_seconds()))
            target = self._host_cooldown_until.get(slot_key, target)
        req.next_retry_at = None
        await db_async.commit(db)

    def _fichier_sem(self, egress: str) -> asyncio.Semaphore:
        """The 1fichier-local slot for one egress (created on first use)."""
        sem = self._fichier_semaphores.get(egress)
        if sem is None:
            sem = asyncio.Semaphore(self.MAX_FICHIER_LOCAL_DOWNLOADS)
            self._fichier_semaphores[egress] = sem
        return sem

    def _proxy_egress_available(self, db: Session) -> bool:
        """Is there at least one active proxy to send the VPN egress through?

        Without one, every route degrades to direct — better a slower download
        than a request that leaves through nothing.
        """
        try:
            return db.query(UserProxy).filter(UserProxy.is_active == True).count() > 0
        except Exception:
            return False

    @staticmethod
    def _last_attempt_kind(req: DownloadRequest) -> Optional[str]:
        """The classification of the most recent attempt, or None.

        Survives the retry sweep's `failure_kind = None`, so routing can still see
        why the previous try failed.
        """
        raw = getattr(req, "attempts_json", None)
        if not raw:
            return None
        try:
            attempts = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(attempts, list) or not attempts:
            return None
        last = attempts[-1]
        return last.get("kind") if isinstance(last, dict) else None

    def _register_egress_block(self, host_key: str, egress: str) -> None:
        """Remember that `host_key` refuses `egress`, so routing stops picking it."""
        key = f"{host_key}@{egress}"
        if key not in self._egress_blocked:
            print(f"[LOG] 출구 차단 확인: {host_key} 는 {egress} 를 거부 → "
                  f"{int(EGRESS_BLOCK_TTL.total_seconds() // 3600)}시간 동안 사용 안 함")
        self._egress_blocked[key] = datetime.datetime.now() + EGRESS_BLOCK_TTL

    def _egress_blocked_for(self, host_key: str, egress: str) -> bool:
        # A standing denial outranks the learned table and never expires — the
        # reason is hoster policy, not an exit IP that might rotate.
        if egress_denied_for_host(host_key, egress):
            return True
        until = self._egress_blocked.get(f"{host_key}@{egress}")
        if until is None:
            return False
        if until <= datetime.datetime.now():
            # Expired — let it be tried again; the exit IP may have changed.
            self._egress_blocked.pop(f"{host_key}@{egress}", None)
            return False
        return True

    @staticmethod
    def _force_direct(req: DownloadRequest, db: Session, reason: str) -> Tuple[bool, str]:
        """프록시를 끄고, 끈 이유를 호출자에게 돌려준다.

        예전에는 조용히 껐다. DB 의 use_proxy 는 False 인데 화면의 스위치는 켜진
        채로 남아서, 사용자가 보기에는 VPN 으로 받는 중인데 실제로는 직접
        연결이었다 — 스위치가 거짓말을 하고 있었다. 알리는 일은 이 함수가 하지
        않는다: 여기는 워커 스레드(``asyncio.to_thread``)라 SSE 를 직접 보낼 수
        없다. 이유를 반환하면 루프 위에 있는 호출자가 보낸다.
        """
        req.use_proxy = False
        db.commit()
        print(f"[LOG] 직접 연결로 전환: id={req.id} — {reason}")
        return (False, reason)

    def _apply_download_route(self, req: DownloadRequest, db: Session) -> Optional[Tuple[bool, str]]:
        """Set req.use_proxy from the configured route, before any slot is taken.

        경로가 이 행의 출구를 바꿨으면 (새 use_proxy, 이유) 를 돌려준다. 호출자가
        그걸 SSE 로 내보내야 화면의 스위치가 실제 상태와 같아진다.

        Doing it here (once, at admission) rather than at each failure site keeps
        one place deciding which egress a download leaves through.

        - direct  : never proxy
        - vpn     : always proxy
        - auto    : alternate on every retry, so a path that failed is not the one
                    retried. attempt_count is the retry counter the failure
                    handler already maintains, so no extra state is needed.
        - balance : take the egress with a free slot, preferring direct.
        """
        # These resolvers must issue their token on the same direct egress used
        # by _download_file_directly. Do not display a VPN toggle while binding
        # browser/forms to one IP and streaming the file from another.
        if requires_direct_hoster_session(admission_url(req)):
            if req.use_proxy:
                return self._force_direct(req, db, f"{host_key_for_url(admission_url(req))}: 파싱과 파일 전송에 같은 직접 연결 세션을 사용합니다")
            return None
        # A standing denial is not a preference between working paths — it is one
        # path that cannot work for this host at all, so it outranks every route.
        # `manual` is the shipped default and its whole job is to leave the
        # per-item toggle alone, which without this check meant honouring a
        # toggle straight into a guaranteed failure (and a burnt captcha).
        # Deliberately narrower than the learned _egress_blocked table: that one
        # is a heuristic read off live failures and it expires, so letting it
        # override the user's own toggle would be guessing on their behalf.
        host_key, _ = self._resolve_host_limit(admission_url(req))
        if req.use_proxy and egress_denied_for_host(host_key, EGRESS_VPN):
            return self._force_direct(req, db, f"{host_key} 는 VPN 출구를 거부합니다 — 직접 연결로 받습니다")

        # 사람이 직접 만진 스위치는 자동 선택보다 세다. 이게 없으면 route 가
        # auto/balance 인 동안 방금 끈 VPN 이 시작할 때 되켜져서, 스위치를 눌러도
        # 아무 일도 일어나지 않는 것처럼 보인다.
        if req.proxy_pinned:
            if req.use_proxy and not self._proxy_egress_available(db):
                return self._force_direct(req, db, "활성화된 프록시가 없어 직접 연결로 받습니다")
            return None

        route = _read_download_route()
        if route == ROUTE_MANUAL:
            return None

        if route == "direct":
            # "Direct only" means only. Anything left over from a previous route
            # (or a per-item toggle) is cleared, or the label is a lie.
            if req.use_proxy:
                return self._force_direct(req, db, "설정된 경로가 '직접 연결 전용' 입니다")
            return None

        if not self._proxy_egress_available(db):
            if req.use_proxy:
                return self._force_direct(req, db, "활성화된 프록시가 없어 직접 연결로 받습니다")
            return None

        # Learn from the attempt that just failed: a proxy_blocked verdict means
        # the host rejected the IP itself, not the request. Record it before
        # choosing, so this download is already routed around it.
        #
        # Read the verdict from attempts_json, not failure_kind: the auto-retry
        # sweep clears failure_kind before it calls this, so the live field is
        # always None by the time routing runs. The attempt log survives, which is
        # the whole reason it is kept.
        if self._last_attempt_kind(req) == KIND_PROXY_BLOCKED:
            self._register_egress_block(host_key, egress_of(req.use_proxy))

        if self._egress_blocked_for(host_key, EGRESS_VPN):
            # Nothing to decide: the only alternative egress is refused here.
            if req.use_proxy:
                return self._force_direct(req, db, f"{host_key} 가 VPN 출구를 막고 있어 직접 연결로 받습니다")
            return None

        if route == "vpn":
            want = True
        elif route == "auto":
            want = bool((req.attempt_count or 0) % 2)
        else:  # balance
            is_fichier = "1fichier.com" in (req.url or "")

            def free(egress: str) -> bool:
                if is_fichier:
                    return self._fichier_sem(egress)._value > 0
                sem = self._site_semaphores.get(f"{host_key}@{egress}")
                return sem is None or sem._value > 0

            direct_free, vpn_free = free(EGRESS_DIRECT), free(EGRESS_VPN)
            if direct_free == vpn_free:
                # Both idle (or both saturated) — the common case, because a bulk
                # add starts every task at once and they all read "direct is free"
                # before any of them has taken it. Splitting on the id keeps that
                # burst off a single egress; a live check cannot, since none of
                # the slots are held yet at admission time.
                want = bool(req.id % 2)
            else:
                want = vpn_free

        if bool(req.use_proxy) != want:
            req.use_proxy = want
            db.commit()
            print(f"[LOG] 경로 '{route}' 적용: id={req.id} → {egress_of(want)}")
            return (want, f"경로 '{route}' 가 이 항목을 {egress_of(want)} 로 보냅니다")
        return None

    def should_send_sse(self, req_id: int, retry_count: int) -> bool:
        """Decide whether to send SSE (time + count based throttling)"""
        current_time = time.time()
        last_time = self.last_sse_time.get(req_id, 0)

        # Send only on the first attempt, every 50, or once 10 seconds have passed
        if (retry_count == 1 or
            retry_count % self.SSE_THROTTLE_COUNT == 0 or
            current_time - last_time >= self.SSE_THROTTLE_INTERVAL):
            self.last_sse_time[req_id] = current_time
            return True
        return False

    def _register_fichier_block(self, egress: str = EGRESS_DIRECT,
                                error: Optional[str] = None):
        """A 1fichier-local attempt hit a host block/quota — extend the cooldown.

        Scoped to the egress that was blocked; the other one keeps working.
        """
        if "일일 무료 다운로드 한도" in (error or ""):
            # Do not feed every queued file into a quota page that explicitly
            # says this egress has used its allowance. Hold the one-per-IP
            # queue and look again once an old download may have aged out.
            check_at = next_fichier_quota_check()
            self._fichier_cooldown_until[egress] = check_at
            self._fichier_block_streak[egress] = max(
                1, self._fichier_block_streak.get(egress, 0)
            )
            print(
                f"[LOG] 1fichier 일일 한도 감지 [{egress}] → "
                f"{check_at.isoformat()}에 다시 확인, 그때까지 전체 큐 대기"
            )
            return

        if "무료 다운로드 슬롯" in (error or ""):
            streak = self._fichier_block_streak.get(egress, 0) + 1
            self._fichier_block_streak[egress] = streak
            secs = min(1800 * (2 ** (streak - 1)), 7200)
            self._fichier_cooldown_until[egress] = datetime.datetime.now() + datetime.timedelta(seconds=secs)
            print(f"[LOG] 1fichier 무료 슬롯 혼잡 [{egress}] → {secs}s 대기")
            return

        streak = self._fichier_block_streak.get(egress, 0) + 1
        self._fichier_block_streak[egress] = streak
        idx = min(streak - 1, len(FICHIER_HOST_BACKOFF_SECONDS) - 1)
        secs = FICHIER_HOST_BACKOFF_SECONDS[idx]
        self._fichier_cooldown_until[egress] = datetime.datetime.now() + datetime.timedelta(seconds=secs)
        print(f"[LOG] 1fichier 호스트 차단 감지 [{egress}] → {secs}s 백오프 (연속 {streak}회)")

    def _register_fichier_success(self, egress: str = EGRESS_DIRECT):
        """A 1fichier-local download succeeded — clear that egress's backoff."""
        if self._fichier_block_streak.get(egress) or self._fichier_cooldown_until.get(egress):
            print(f"[LOG] 1fichier 성공 [{egress}] → 호스트 백오프 해제")
        self._fichier_block_streak[egress] = 0
        self._fichier_cooldown_until[egress] = None

    def clear_fichier_cooldowns(self, reason: str = "설정 변경") -> None:
        """Wake every 1fichier queue after the operator changes authentication.

        A daily-limit cooldown is intentionally kept in memory so dozens of
        queued rows do not hammer the same blocked guest session.  A successful
        account login materially changes that session, however: leaving the old
        deadline in place keeps the live task asleep until midnight even though
        the user has just supplied a working authenticated session.  Waiters
        poll this mapping, so clearing it wakes the holder without cancelling or
        duplicating any download task.
        """
        active = [
            egress for egress, until in self._fichier_cooldown_until.items()
            if until and until > datetime.datetime.now()
        ]
        for egress in tuple(self._fichier_cooldown_until):
            self._fichier_cooldown_until[egress] = None
            self._fichier_block_streak[egress] = 0
        if active:
            print(
                f"[LOG] 1fichier 대기열 재개 ({reason}) — "
                f"해제된 출구: {', '.join(sorted(active))}"
            )

    async def _publish_fichier_cooldown(self, db: Session, egress: str) -> None:
        """Persist one egress deadline on every row waiting behind its slot.

        Only the semaphore holder executes ``_await_fichier_cooldown``.  Without
        this fan-out the holder shows a countdown while every row behind it just
        says ``pending``, which makes the whole grid look abandoned.  The rows
        already have live tasks; ``next_retry_at`` also keeps slot-cleanup from
        launching duplicate owners while they wait.
        """
        target = self._fichier_cooldown_until.get(egress)
        if not target or target <= datetime.datetime.now():
            return
        use_proxy = egress == EGRESS_VPN
        queued = await db_async.all_rows(
            db.query(DownloadRequest).filter(
                DownloadRequest.status == StatusEnum.pending,
                DownloadRequest.url.contains("1fichier.com"),
                DownloadRequest.use_proxy == use_proxy,
            )
        )
        for item in queued:
            item.next_retry_at = target
        await db_async.commit(db)
        for item in queued:
            await self.send_download_update(item.id, {
                "status": "pending",
                "message": "1fichier 차단 회피 대기 중...",
                "next_retry_at": target.isoformat(),
            })

    async def _hold_fichier_queue_for_busy_slots(self, db: Session, egress: str) -> None:
        """Make the rest of a batch wait out busy free slots instead of stopping.

        1fichier's busy page says a slot frees up with time. The host cooldown
        recorded for this egress already gates the next request; align the
        1fichier wait with it so every queued row shows the real deadline and
        resumes by itself.
        """
        target = self._host_cooldown_until.get(f"1fichier.com@{egress}")
        current = self._fichier_cooldown_until.get(egress)
        if target and (not current or current < target):
            self._fichier_cooldown_until[egress] = target
        await self._publish_fichier_cooldown(db, egress)

    async def _stop_fichier_queue_after_browser_failure(self, db: Session, egress: str) -> None:
        """Stop the rest of a batch after a browser parse failure on the same egress.

        A per-file no-retry verdict is ineffective if the next queued file
        immediately repeats the same browser flow from the same account and IP.
        Explicitly stopped rows can be resumed by the user once the cause is fixed.
        """
        queued = await db_async.all_rows(
            db.query(DownloadRequest).filter(
                DownloadRequest.status == StatusEnum.pending,
                DownloadRequest.url.contains("1fichier.com"),
                DownloadRequest.use_proxy == (egress == EGRESS_VPN),
            )
        )
        if not queued:
            return
        for item in queued:
            item.status = StatusEnum.stopped
            item.next_retry_at = None
            cancel_signal.signal_cancel(item.id)
        await db_async.commit(db)
        language = (get_config().get("language") or "ko")
        message = (
            "1fichier browser parsing failed. The remaining queue is paused; resume it manually."
            if language == "en" else
            "1fichier 브라우저 파싱 실패로 나머지 대기열을 중지했습니다. 원인 해결 후 수동으로 재개하세요."
        )
        for item in queued:
            await self.send_download_update(item.id, {
                "status": "stopped", "message": message, "next_retry_at": None,
            })
        print(f"[LOG] 1fichier 브라우저 파싱 실패로 대기열 {len(queued)}건 중지 [{egress}]")

    async def _stop_datanodes_queue_after_browser_failure(self, db: Session,
                                                           use_proxy: bool) -> None:
        """Do not feed the next DataNodes link into the same failed captcha flow."""
        queued = await db_async.all_rows(
            db.query(DownloadRequest).filter(
                DownloadRequest.status == StatusEnum.pending,
                DownloadRequest.url.contains("datanodes.to"),
                DownloadRequest.use_proxy == use_proxy,
            )
        )
        if not queued:
            return
        for item in queued:
            item.status = StatusEnum.stopped
            item.next_retry_at = None
            cancel_signal.signal_cancel(item.id)
        await db_async.commit(db)
        language = get_config().get("language") or "ko"
        message = (
            "DataNodes browser parsing failed. The remaining queue is paused; resume it manually."
            if language == "en" else
            "DataNodes 브라우저 파싱 실패로 나머지 대기열을 중지했습니다. 원인 해결 후 수동으로 재개하세요."
        )
        for item in queued:
            await self.send_download_update(item.id, {
                "status": "stopped", "message": message, "next_retry_at": None,
            })
        print(f"[LOG] DataNodes 브라우저 파싱 실패로 대기열 {len(queued)}건 중지")

    async def _await_fichier_cooldown(self, req: DownloadRequest, db: Session,
                                      egress: str = EGRESS_DIRECT):
        """If a 1fichier-local host backoff is active, wait it out before
        attempting, so a flagged IP isn't hammered by the queue. Cancellable via
        the stopped status. Holding the (max-1) semaphore here serializes the
        backoff across all queued 1fichier-local downloads."""
        cooldown_until = self._fichier_cooldown_until.get(egress)
        if not cooldown_until or cooldown_until <= datetime.datetime.now():
            return
        remaining = int((cooldown_until - datetime.datetime.now()).total_seconds())
        print(f"[LOG] 1fichier 호스트 백오프 대기 [{egress}] {remaining}s (id={req.id})")
        req.status = StatusEnum.pending
        # Persist the same deadline sent over SSE.  Without this, reconnecting
        # the UI turns every parked row into a generic idle-looking "pending"
        # item with no explanation of when it will resume.
        req.next_retry_at = cooldown_until
        await db_async.commit(db)
        await self.send_download_update(req.id, {
            "status": "pending",
            "message": "1fichier 차단 회피 대기 중...",
            "next_retry_at": cooldown_until.isoformat(),
        })
        while True:
            now = datetime.datetime.now()
            target = self._fichier_cooldown_until.get(egress)
            if not target or target <= now:
                req.next_retry_at = None
                await db_async.commit(db)
                return
            await db_async.refresh(db, req)
            if req.status == StatusEnum.stopped or cancel_signal.is_cancelled(req.id):
                print(f"[LOG] 1fichier 백오프 대기 중 정지/취소: {req.id}")
                return
            await asyncio.sleep(min(2.0, (target - now).total_seconds()))

    async def send_download_update(self, req_id: int, update_data: Dict[str, Any]):
        """Send a unified download-status-update SSE"""
        try:
            await sse_manager.broadcast_message("status_update", {
                "id": req_id,
                **update_data
            })
        except Exception as e:
            print(f"[ERROR] SSE 업데이트 전송 실패: {e}")

    @staticmethod
    def _make_thread_safe_sse_callback(main_loop):
        """Create an SSE callback that can be called from the sync executor thread.

        Since ``parse_1fichier_simple_sync`` runs in a separate thread, that
        thread cannot directly access the main asyncio loop. This helper
        delegates events to the main loop via ``run_coroutine_threadsafe``.

        Consolidates into a single helper what used to be the same inner
        function duplicated in two places (local/proxy parsing).
        """
        def sse_callback(msg_type, data):
            try:
                future = asyncio.run_coroutine_threadsafe(
                    sse_manager.broadcast_message(msg_type, data),
                    main_loop,
                )
                future.result(timeout=SSE_CALLBACK_TIMEOUT_SEC)
            except Exception as e:
                print(f"[WARNING] SSE 전송 실패: {e}")
        return sse_callback

    async def _perform_preparse(self, req: DownloadRequest, db: Session):
        """Run preparsing after admission to the host's transfer slot."""
        # Skip preparsing if file info is already present
        if (
            req.file_name
            and not _name_needs_resolution(req.file_name)
            and req.file_size
            and req.total_size
            and req.total_size > 0
        ):
            print(f"[LOG] 파일 정보가 이미 있음, 사전파싱 건너뜀: {req.id} - {req.file_name} ({req.file_size})")
            return

        if "1fichier.com" in req.url:

            parse_url = choose_1fichier_parse_url(req.url, req.original_url)
            if not parse_url:
                print(f"[WARNING] 사전파싱 건너뜀: 원본 1fichier 파일 페이지 URL 없음 (id={req.id})")
                return
            # Clean the 1fichier URL: strip affiliate, etc. from the file page (1fichier.com/?id).
            # The download server host is preserved.
            print(f"[LOG] 사전파싱 시작: {req.id}")

            try:
                preparse_info = await self._run_parser(
                    parse_url, lambda: preparse_1fichier_standalone(parse_url)
                )

                if preparse_info:
                    if _should_replace_file_name(req.file_name, preparse_info.get('name')):
                        req.file_name = preparse_info['name']
                        print(f"[LOG] 사전파싱 파일명: {req.file_name}")

                    if preparse_info.get('size') and not req.file_size:
                        req.file_size = preparse_info['size']
                        print(f"[LOG] 사전파싱 파일크기: {req.file_size}")

                        # Convert the file_size string into a total_size integer
                        try:
                            size_match = re.search(r'(\d+(?:\.\d+)?)\s*(KB|MB|GB|TB)', req.file_size, re.IGNORECASE)
                            if size_match:
                                size_value = float(size_match.group(1))
                                size_unit = size_match.group(2).upper()
                                multipliers = {'KB': 1024, 'MB': 1024**2, 'GB': 1024**3, 'TB': 1024**4}
                                total_bytes = int(size_value * multipliers.get(size_unit, 1))
                                print(f"[DEBUG] 크기 변환: {req.file_size} -> {total_bytes} bytes, 현재 total_size={req.total_size}")
                                if not req.total_size or req.total_size == 0:
                                    req.total_size = total_bytes
                                    print(f"[LOG] 사전파싱에서 total_size 설정: {total_bytes} bytes")
                                else:
                                    print(f"[DEBUG] total_size가 이미 설정됨: {req.total_size}, 변환된 값: {total_bytes}")
                        except Exception as size_convert_error:
                            print(f"[WARNING] 파일 크기 변환 실패: {size_convert_error}")

                    await db_async.commit(db)

                    # Check the state after the DB commit
                    print(f"[DEBUG] DB 커밋 후 상태: req.id={req.id}, file_name='{req.file_name}', file_size='{req.file_size}', total_size={req.total_size}")

                    # Send the file info over SSE immediately
                    sse_data = {
                        "id": req.id,
                        "filename": req.file_name,
                        "file_size": req.file_size
                    }
                    print(f"[LOG] SSE filename_update 전송 시작: {sse_data}")
                    await sse_manager.broadcast_message("filename_update", sse_data)
                    print(f"[LOG] 사전파싱 완료 - SSE 전송 완료")
            except PreparseBlockedError as preparse_error:
                # Set the egress cooldown before releasing the metadata slot;
                # otherwise the next queued item can race into another GET.
                self._register_fichier_block(egress_of(req.use_proxy), str(preparse_error))
                raise
            except PreparseDeadLinkError:
                raise
            except Exception as preparse_error:
                if classify_error("파싱", str(preparse_error)).kind == KIND_RATE_LIMITED:
                    apply_failure_to_request(req, "파싱", str(preparse_error))
                    await self._record_host_refusal(
                        req, db, "1fichier.com", f"1fichier.com@{egress_of(req.use_proxy)}"
                    )
                    raise
                print(f"[WARNING] 사전파싱 실패: {preparse_error}")

    async def _perform_special_preparse(self, req: DownloadRequest, db: Session):
        """Read missing metadata after host admission; respect explicit refusals."""
        if req.file_name and not _name_needs_resolution(req.file_name) and req.file_size:
            return
        source_url = admission_url(req)
        if not is_special_hoster_url(source_url):
            return

        if host_key_for_url(source_url) in {"vikingfile.com", "akirabox.com", "rootz.so", "datavaults.co", "buzzheavier.com"}:
            return  # their full resolver already captures metadata in one visit

        async with self.special_preparse_semaphore:
            await db_async.refresh(db, req)
            if req.status not in (StatusEnum.pending, StatusEnum.parsing):
                return  # cancelled / already advanced while queued

            try:
                info = await self._run_special_parser(
                    source_url, lambda: fetch_special_hoster_file_info_sync(source_url)
                )
            except Exception as error:
                if classify_error("파싱", str(error)).kind == KIND_RATE_LIMITED:
                    apply_failure_to_request(req, "파싱", str(error))
                    key = host_key_for_url(source_url)
                    await self._record_host_refusal(req, db, key, f"{key}@{EGRESS_DIRECT}")
                raise
            if not info:
                return

            changed = False
            if _should_replace_file_name(req.file_name, info.get("name")):
                req.file_name = info["name"]
                changed = True
            if info.get("size") and not req.file_size:
                req.file_size = info["size"]
                total_bytes = _size_text_to_bytes(info["size"])
                if total_bytes and (not req.total_size or req.total_size == 0):
                    req.total_size = total_bytes
                changed = True
            if not changed:
                return

            await db_async.commit(db)
            print(f"[LOG] 특수 호스터 사전조회: id={req.id}, name='{req.file_name}', size='{req.file_size}'")
            await sse_manager.broadcast_message("filename_update", {
                "id": req.id,
                "filename": req.file_name,
                "file_size": req.file_size,
            })

    async def send_download_log(self, req_id: int, message: str, level: str = "info"):
        """Send a download-log SSE"""
        try:
            await sse_manager.broadcast_message("download_log", {
                "id": req_id,
                "message": message,
                "level": level,
                "timestamp": datetime.datetime.now().isoformat()
            })
        except Exception as e:
            print(f"[ERROR] SSE 로그 전송 실패: {e}")

    async def start_download_async(self, req: DownloadRequest, db: Session) -> bool:
        """Start an async download"""
        try:
            # Guard against duplicate tasks for the same download. Retry presses,
            # auto-start-next, and restart-after-reboot can all re-enter here for an
            # id that is already running — e.g. a download parked in the pending
            # state while it waits on a per-site semaphore still holds a live task.
            # Creating a second task would orphan the first (download_tasks only
            # tracks one per id), letting both write the same .part file and even
            # resurrect a deleted row. If a live task exists, this call is a no-op.
            existing = self.download_tasks.get(req.id)
            if existing is not None and not existing.done():
                print(f"[LOG] 이미 실행 중인 다운로드 태스크 존재, 중복 시작 방지: {req.id}")
                return True

            # Stop-then-restart case — if a previous cancel signal is left set,
            # it becomes a bug where the new download's countdown wakes up immediately.
            cancel_signal.clear(req.id)

            # Pick the egress before anything queues on a slot.
            # Sync helper doing three commits and a query. Called straight from
            # here it blocked the loop exactly like an inline commit would —
            # being in a def rather than an async def changes nothing.
            routed = await asyncio.to_thread(self._apply_download_route, req, db)
            if routed:
                # 스위치가 실제 출구와 다르게 보이지 않도록 바로 알린다.
                use_proxy, reason = routed
                await self.send_download_update(req.id, {
                    "use_proxy": use_proxy,
                    "message": reason,
                })

            # If file info is already present, skip parsing and start downloading right away.
            # 1fichier still needs a fresh download link, but saved metadata
            # must not trigger another info-only page request on every restart.
            is_1fichier = host_key_for_url(admission_url(req)) == "1fichier.com"
            is_special_hoster = is_special_hoster_url(req.url)
            is_mega = is_mega_url(req.url)
            has_file_info = req.file_name and req.file_size and req.total_size and req.total_size > 0

            # On first add (no file name) → preparsing is required.
            # On restart (file name present) → skip only for plain direct links.
            # Hosting pages like 1fichier/MegaUp/DataNodes/MEGA need their expiring
            # final link re-fetched, so a resolve step is required even when file
            # info is present.
            skip_parsing = (
                has_file_info and not is_1fichier and not is_special_hoster and not is_mega
                and not is_container_url(req.url)
            )

            if skip_parsing:
                print(f"[LOG] 파일 정보가 이미 있음, 파싱 건너뛰고 바로 다운로드 시작: {req.id} - {req.file_name} ({req.file_size})")
                req.status = StatusEnum.downloading
                await self.send_download_update(req.id, {
                    "status": "downloading",
                    "progress": 0,
                    "message": "다운로드 시작 중..."
                })
            else:
                # Queued 1fichier items have not contacted the host. Only the
                # slot holder changes to parsing when it resolves its link.
                req.status = StatusEnum.pending if is_1fichier else StatusEnum.parsing
                await self.send_download_update(req.id, {
                    "status": req.status.value,
                    "progress": 0,
                    "message": "다운로드 순서를 기다리는 중..." if is_1fichier else "파싱 시작 중..."
                })

            # Reset downloaded_size only when this is not a resume
            # Preserve existing total_size or downloaded_size if present
            if (not req.total_size or req.total_size == 0) and (not req.downloaded_size or req.downloaded_size == 0):
                req.downloaded_size = 0
                print(f"[LOG] 새 다운로드: downloaded_size를 0으로 초기화")
            else:
                print(f"[LOG] 기존 다운로드 정보 보존: total_size={req.total_size}, downloaded_size={req.downloaded_size}")
            await db_async.commit(db)

            # Create the async download task
            task = asyncio.create_task(self._download_task(req.id, skip_parsing))
            self.download_tasks[req.id] = task

            # Register the task completion callback
            task.add_done_callback(lambda t, req_id=req.id: self._task_cleanup(req_id))

            return True

        except Exception as e:
            print(f"[ERROR] 다운로드 시작 실패: {e}")
            await self.send_download_update(req.id, {
                "status": "failed",
                "message": f"다운로드 시작 실패: {str(e)}"
            })
            return False

    async def _download_task(self, req_id: int, skip_parsing: bool = False):
        """Task that performs the actual download"""
        db = SessionLocal()
        is_1fichier = False
        try:
            req = await db_async.first(db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
            if not req:
                await self.send_download_log(req_id, "다운로드 요청을 찾을 수 없음", "error")
                return

            print(f"[DEBUG] 다운로드 태스크 시작: ID={req_id}, URL={req.url}, USE_PROXY={req.use_proxy}")

            visited_containers = set()
            while is_container_url(req.url):
                if req.url in visited_containers or len(visited_containers) >= 3:
                    raise HosterParseError("링크 컨테이너 순환 또는 중첩 한도 초과; 자동 반복하지 않습니다")
                visited_containers.add(req.url)
                source = req.url
                container_host, limit = self._resolve_host_limit(source)
                container_key = f"{container_host}@{EGRESS_DIRECT}"
                container_slots = self._site_semaphores.setdefault(container_key, DownloadSlots(limit))
                async with slot_without_session(db, container_slots):
                    req = await db_async.first(db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
                    if not req or req.status == StatusEnum.stopped:
                        return
                    await self._await_host_cooldown(req, db, container_key)
                    if req.status == StatusEnum.stopped or cancel_signal.is_cancelled(req.id):
                        return
                    try:
                        resolved = await self._run_special_parser(
                            source, lambda: _resolve_container(
                                source, self._mirrors_tried.get(req_id, frozenset())
                            )
                        )
                    except Exception as error:
                        apply_failure_to_request(req, "파싱", str(error))
                        await self._record_host_refusal(req, db, container_host, container_key)
                        raise
                await db_async.refresh(db, req)
                if req.status == StatusEnum.stopped or cancel_signal.is_cancelled(req.id):
                    return
                req.original_url = req.original_url or source
                req.url = resolved
                if requires_direct_hoster_session(resolved) and req.use_proxy:
                    routed = await asyncio.to_thread(self._apply_download_route, req, db)
                    if routed:
                        await self.send_download_update(req.id, {"use_proxy": False, "message": routed[1]})
                skip_parsing = False
                await db_async.commit(db)

            # Proceed with the download - branch based on URL and proxy settings
            is_1fichier = host_key_for_url(admission_url(req)) == "1fichier.com"

            if is_1fichier:
                # Both direct and proxy free flows own one slot through metadata,
                # link issuance, and the entire transfer.
                download_type = "1fichier 프록시" if req.use_proxy else "1fichier 로컬"
                print(f"[DEBUG] {download_type} 다운로드 시작: {req_id}")

                # Apply the 1fichier local download concurrency limit
                # Check whether to wait on the semaphore
                fichier_egress = egress_of(req.use_proxy)
                fichier_semaphore = self._fichier_sem(fichier_egress)
                if fichier_semaphore._value == 0 or self.total_download_semaphore._value == 0:
                    print(f"[DEBUG] 1fichier 로컬 다운로드 제한 도달, 순서 대기 중: {req_id}")
                    await self.send_download_update(req_id, {
                        "status": "pending",
                        "message": f"다운로드 순서를 기다리는 중... (최대 {self.MAX_FICHIER_LOCAL_DOWNLOADS}개 동시 실행)"
                    })
                    # Update the status in the DB
                    req.status = StatusEnum.pending
                    await db_async.commit(db)

                # 1fichier shares the same total ceiling as every other host.
                # Its dedicated slot alone let a DataNodes parse run alongside
                # one 1fichier job even when the user set the total limit to 1.
                async with slot_without_session(db, fichier_semaphore):
                    print(f"[DEBUG] 1fichier 로컬 다운로드 세마포어 획득: {req_id}")

                    # The wait detached everything the session held, so the row
                    # has to be read again before it can be used or written.
                    req = await db_async.first(
                        db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
                    if not req:
                        return

                    # Honor an active host backoff before touching 1fichier again
                    # (avoids cascading the same form-rejection across the queue).
                    await self._await_host_cooldown(req, db, f"1fichier.com@{fichier_egress}")
                    await self._await_fichier_cooldown(req, db, fichier_egress)
                    await db_async.refresh(db, req)
                    if req.status == StatusEnum.stopped:
                        print(f"[LOG] 1fichier 백오프 후 정지 상태, 시작 안 함: {req_id}")
                        return

                    # A host cooldown owns only the 1fichier slot, so it cannot
                    # hold the global slot idle for thirty minutes.
                    async with slot_without_session(db, self.total_download_semaphore):
                        req = await db_async.first(
                            db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
                        if not req or req.status == StatusEnum.stopped:
                            return
                        if skip_parsing:
                            # File info is present, so skip parsing and start downloading immediately
                            await self.send_download_update(req_id, {
                                "status": "downloading",
                                "message": "다운로드 시작 중..."
                            })
                            req.status = StatusEnum.downloading
                        else:
                            # When parsing is required
                            await self.send_download_update(req_id, {
                                "status": "parsing",
                                "message": "대기 완료, 1fichier 로컬 다운로드 시작 중..."
                            })
                            req.status = StatusEnum.parsing
                        await db_async.commit(db)

                        if _name_needs_resolution(req.file_name) or not req.file_size:
                            await self._perform_preparse(req, db)
                        await self._download_with_proxy_async(req, db, skip_preparse=skip_parsing,
                                                              metadata_checked=True)

                        # Feed the result into the host backoff: a block/quota signal
                        # extends the cooldown for the whole queue; a success resets it.
                        await db_async.refresh(db, req)
                        await self._record_host_refusal(
                            req, db, "1fichier.com", f"1fichier.com@{fichier_egress}"
                        )
                        if req.status == StatusEnum.done:
                            self._register_fichier_success(fichier_egress)
                        elif getattr(req, "failure_kind", None) == KIND_SLOT_BUSY:
                            await self._hold_fichier_queue_for_busy_slots(db, fichier_egress)
                        elif getattr(req, "failure_kind", None) == KIND_BROWSER_PARSE:
                            await self._stop_fichier_queue_after_browser_failure(db, fichier_egress)
                        elif getattr(req, "failure_kind", None) in (KIND_BLOCKED, KIND_RATE_LIMITED, KIND_DAILY_QUOTA):
                            self._register_fichier_block(fichier_egress, req.error)
                            await self._publish_fichier_cooldown(db, fichier_egress)
                    print(f"[DEBUG] 1fichier 로컬 다운로드 세마포어 해제: {req_id}")
            else:
                download_type = "일반"
                host_key, per_host_max = self._resolve_host_limit(admission_url(req))
                # These hosters proxy the resolver only; their file transfer is
                # direct, so the proxy toggle cannot grant extra transfer slots.
                transfer_egress = (
                    EGRESS_DIRECT if is_special_hoster_url(admission_url(req))
                    else egress_of(req.use_proxy)
                )
                slot_key = f"{host_key}@{transfer_egress}"
                host_semaphore = self._site_semaphores.get(slot_key)
                if host_semaphore is None:
                    host_semaphore = DownloadSlots(per_host_max)
                    self._site_semaphores[slot_key] = host_semaphore

                # Metadata also waits for admission and any host cooldown.

                # If either the host queue or the global ceiling is full, mark the
                # download pending so the UI shows it is waiting its turn.
                if host_semaphore._value == 0 or self.total_download_semaphore._value == 0:
                    print(f"[DEBUG] {download_type} 다운로드 제한 도달, 순서 대기 중: {req_id}")
                    await self.send_download_update(req_id, {
                        "status": "pending",
                        "message": (
                            f"다운로드 순서를 기다리는 중... "
                            f"(호스트당 {per_host_max}개 / 전체 {self.MAX_CONCURRENT_DOWNLOADS}개 동시 실행)"
                        )
                    })
                    # Update the status in the DB
                    req.status = StatusEnum.pending
                    await db_async.commit(db)

                # Cooldown holds only this host's slot, never a global slot.
                async with slot_without_session(db, host_semaphore):
                    req = await db_async.first(
                        db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
                    if not req or req.status == StatusEnum.stopped:
                        return
                    await self._await_host_cooldown(req, db, slot_key)
                    if req.status == StatusEnum.stopped or cancel_signal.is_cancelled(req.id):
                        return
                    async with slot_without_session(db, self.total_download_semaphore):
                        req = await db_async.first(
                            db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
                        if not req or req.status == StatusEnum.stopped:
                            return
                        if not skip_parsing and not is_special_hoster_url(req.url):
                            await self._perform_special_preparse(req, db)

                        if skip_parsing:
                            # File info is present, so skip parsing and start downloading immediately
                            await self.send_download_update(req_id, {
                                "status": "downloading",
                                "message": f"{download_type} 다운로드 시작 중..."
                            })
                            req.status = StatusEnum.downloading
                        else:
                            # When parsing is required
                            await self.send_download_update(req_id, {
                                "status": "parsing",
                                "message": f"대기 완료, {download_type} 다운로드 시작 중..."
                            })
                            req.status = StatusEnum.parsing
                        await db_async.commit(db)

                        try:
                            await self._download_local_async(req, db)
                        finally:
                            await db_async.refresh(db, req)
                            await self._record_host_refusal(req, db, host_key, slot_key)
                        if host_key == "datanodes.to":
                            await db_async.refresh(db, req)
                            if req.status == StatusEnum.failed and req.failure_kind == KIND_BROWSER_PARSE:
                                await self._stop_datanodes_queue_after_browser_failure(
                                    db, bool(req.use_proxy)
                                )
                        print(f"[DEBUG] {download_type} 다운로드 세마포어 해제: {req_id}")

        except asyncio.CancelledError:
            # Download cancelled
            req = await db_async.first(db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
            if req and self.shutting_down and is_desktop() and not cancel_signal.is_cancelled(req_id):
                # Closing the app is not a stop: the next start picks this up.
                req.status = StatusEnum.pending
                await db_async.commit(db)
            elif req:
                req.status = StatusEnum.stopped
                await db_async.commit(db)
                await self.send_download_update(req_id, {
                    "status": "stopped",
                    "message": "다운로드가 중지되었습니다."
                })
        except Exception as e:
            print(f"[ERROR] 다운로드 태스크 오류: {e}")
            req = await db_async.first(db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
            if req:
                if cancel_signal.is_cancelled(req.id) or req.status == StatusEnum.stopped:
                    req.status = StatusEnum.stopped
                    req.next_retry_at = None
                    await db_async.commit(db)
                    return
                if await self._fall_back_to_next_mirror(req, db, e):
                    return
                failure_stage = "파싱" if isinstance(e, (PreparseDeadLinkError, PreparseBlockedError, HosterParseError)) else "다운로드"
                if not getattr(e, "_failure_already_recorded", False):
                    verdict = apply_failure_to_request(
                        req, failure_stage, str(e)
                    )
                    req.status = _status_after_failure(verdict)
                    if req.status == StatusEnum.failed:
                        req.finished_at = datetime.datetime.now()
                    await db_async.commit(db)
                    await self.send_download_update(req_id, {
                        "status": "failed",
                        "message": verdict.user_message,
                        "stage": failure_stage,
                        "raw_error": str(e),
                        "failure_kind": verdict.kind,
                        "next_retry_at": verdict.next_retry_at.isoformat() if verdict.next_retry_at else None,
                        "attempt_count": verdict.attempt_count,
                    })
                host = host_key_for_url(admission_url(req))
                egress = EGRESS_DIRECT if is_special_hoster_url(admission_url(req)) or is_container_url(req.url) else egress_of(req.use_proxy)
                await self._record_host_refusal(req, db, host, f"{host}@{egress}")
                if is_1fichier and isinstance(e, PreparseBlockedError):
                    fichier_egress = egress_of(req.use_proxy)
                    if req.failure_kind == KIND_SLOT_BUSY:
                        await self._hold_fichier_queue_for_busy_slots(db, fichier_egress)
                    else:
                        await self._publish_fichier_cooldown(db, fichier_egress)
        finally:
            db.close()

    async def _download_with_proxy_async(self, req: DownloadRequest, db: Session,
                                         skip_preparse: bool = False,
                                         metadata_checked: bool = False):
        """1fichier proxy download (original function name)"""
        print(f"[DEBUG] _download_with_proxy_async 시작: {req.id}")
        await self.send_download_log(req.id, "1fichier 다운로드 시작")

        # Flag for stage tracking — used to distinguish, in labeling, a failure
        # after entering the download stage from a failure during the parsing stage.
        download_started = False

        # Set the initial status
        print(f"[DEBUG] 초기 상태 설정: {req.id}")
        if req.use_proxy:
            # Proxy mode: proxying -> parsing -> waiting -> downloading
            await self.send_download_update(req.id, {
                "status": "proxying",
                "progress": 0
            })
        else:
            # Local mode: parsing -> waiting -> downloading
            await self.send_download_update(req.id, {
                "status": "parsing",
                "progress": 0
            })

        # Run the actual 1fichier parsing logic
        try:
            # Proxy setup - exclude failed proxies and pick the next one
            proxies = None
            proxy_addr = None
            if req.use_proxy:
                try:
                    # Get proxies from the proxy manager
                    proxy_list = await proxy_manager.get_user_proxy_list(db)
                    if proxy_list:
                        # Pick an available proxy (excluding failed ones)
                        proxy_addr = await proxy_manager.get_next_available_proxy(db, req.id)
                        if proxy_addr:
                            proxies = _build_proxy_dict(proxy_addr)
                            print(f"[LOG] 프록시 사용: {proxy_addr}")
                        else:
                            print(f"[WARNING] 사용 가능한 프록시가 없음")
                    else:
                        print(f"[WARNING] 프록시 모드 설정되었지만 프록시 목록이 비어있음")
                except Exception as e:
                    print(f"[ERROR] 프록시 설정 실패: {e}")

            # Run 1fichier parsing (already an async function)
            # Use original_url only for 1fichier; plain downloads use the current url
            # For local 1fichier, parsing is needed even on restart to check the wait time
            is_1fichier = host_key_for_url(admission_url(req)) == "1fichier.com"
            is_local_1fichier = is_1fichier and not req.use_proxy

            # Local 1fichier needs one fresh link resolve for each download.
            # Metadata is independent and is fetched only when missing.
            should_skip_preparse = skip_preparse

            if should_skip_preparse and is_1fichier:
                print(f"[LOG] 파일 정보가 이미 있음, 전체 파싱 건너뛰고 바로 다운로드: {req.id} - {req.file_name} ({req.file_size})")

                # Skip parsing and start downloading immediately
                await self.send_download_update(req.id, {
                    "status": "downloading",
                    "progress": 0,
                    "message": "downloading_in_progress"
                })
                req.status = StatusEnum.downloading
                await db_async.commit(db)

                # Use the existing download URL if present, otherwise the original URL
                download_url = req.original_url if req.original_url else req.url
                await self._perform_file_download_async(req, db, download_url, proxy_addr)
                return

            elif is_1fichier and not should_skip_preparse:
                parse_url = choose_1fichier_parse_url(req.url, req.original_url)
                if not parse_url:
                    raise Exception("원본 1fichier 파일 페이지 URL을 찾을 수 없음")
                print(f"[DEBUG] 1fichier 파싱 URL: {parse_url}")

                # The add flow may already have saved name and size. Repeating
                # an info-only GET here wastes a 1fichier request and can trip
                # its free-account block, especially after a batch restart.
                needs_metadata = (
                    not req.file_name
                    or _name_needs_resolution(req.file_name)
                    or not req.file_size
                )
                if needs_metadata and not metadata_checked:
                    await self._perform_preparse(req, db)
                else:
                    print(f"[LOG] 저장된 파일 정보 사용, 사전파싱 생략: {req.id}")
            else:
                parse_url = req.url
                print(f"[DEBUG] 일반 다운로드 URL: {parse_url}")

                # For plain downloads, also try to extract the file name from the URL
                print(f"[LOG] 일반 다운로드 파일명 추출 시작: {parse_url}")
                try:
                    parsed_url = urlparse(parse_url)
                    path = unquote(parsed_url.path)
                    filename = path.split('/')[-1] if '/' in path else path
                    print(f"[LOG] URL 파싱 결과 - path: {path}, filename: {filename}")

                    if filename and '.' in filename and not req.file_name:
                        req.file_name = filename
                        await db_async.commit(db)
                        print(f"[LOG] 일반 다운로드 파일명 추출: {filename}")

                        # Send the file info over SSE
                        await sse_manager.broadcast_message("filename_update", {
                            "id": req.id,
                            "filename": req.file_name,
                            "file_size": req.file_size
                        })
                except Exception as url_parse_error:
                    print(f"[WARNING] URL 파일명 추출 실패: {url_parse_error}")

            # Run the parsing logic for 1fichier only - retry while available proxies remain
            if "1fichier.com" in parse_url:
                parse_result = None
                retry_count = 0
                last_proxy_error = None  # 마지막 실제 실패 원인(분류에 쓴다)

                # If not in proxy mode, try only once over the regular network
                if not req.use_proxy:
                    print(f"[LOG] 일반 망으로 파싱 시도")

                    main_loop = asyncio.get_event_loop()
                    sse_callback = self._make_thread_safe_sse_callback(main_loop)
                    loop = main_loop

                    # If 1fichier account credentials exist, obtain logged-in session cookies
                    # (to work around insufficient guest slots / CGNAT / ad verification)
                    account_cookies = await loop.run_in_executor(
                        None, get_fichier_account_cookies
                    )
                    if account_cookies:
                        print(f"[LOG] 1fichier 계정 세션 사용 (cookies={len(account_cookies)})")

                    parse_result = await self._run_parser(
                        parse_url,
                        lambda: parse_1fichier_simple_sync(
                            parse_url,
                            req.password,
                            None,  # No proxy
                            None,  # No proxy address
                            req.id,
                            sse_callback,
                            account_cookies=account_cookies,
                        )
                    )
                else:
                    # In proxy mode, only attempt if a proxy is available
                    if not proxy_addr:
                        raise Exception("프록시 모드이지만 사용 가능한 프록시가 없음")

                    # Proxy connection done, transition to the parsing stage
                    await self.send_download_update(req.id, {
                        "status": "parsing",
                        "progress": 0
                    })

                    # Track the total proxy count and failure count
                    total_proxy_list = await proxy_manager.get_user_proxy_list(db)
                    total_proxies = len(total_proxy_list) if total_proxy_list else 0
                    failed_count = 0
                    MAX_PROXY_PARSE_RETRIES = min(MAX_PROXY_PARSE_RETRIES_CAP, total_proxies)

                    while parse_result is None and proxy_addr and retry_count < MAX_PROXY_PARSE_RETRIES:
                        # Check the download-stopped state
                        await db_async.refresh(db, req)
                        if req.status == StatusEnum.stopped:
                            print(f"[LOG] 다운로드 정지됨, 프록시 파싱 중단: {req.id}")
                            return

                        try:
                            print(f"[LOG] 프록시 파싱 시도 {retry_count + 1}: {proxy_addr}")

                            # Starting a proxy attempt - change to the proxying state
                            await self.send_download_update(req.id, {
                                "status": "proxying",
                                "progress": 0
                            })

                            # Query the total failure count
                            total_failed_count = await proxy_manager.get_total_failed_count(db)

                            # Use the existing proxy_trying message system
                            await sse_manager.broadcast_message("proxy_trying", {
                                "id": req.id,
                                "proxy": proxy_addr,
                                "step": "파싱",
                                "current": retry_count + 1,
                                "total": total_proxies,
                                "failed": total_failed_count
                            })

                            main_loop = asyncio.get_event_loop()
                            sse_callback = self._make_thread_safe_sse_callback(main_loop)

                            loop = main_loop
                            account_cookies_proxy = await loop.run_in_executor(
                                None, get_fichier_account_cookies
                            )
                            parse_result = await self._run_parser(
                                parse_url,
                                lambda: parse_1fichier_simple_sync(
                                    parse_url,
                                    req.password,
                                    proxies,
                                    proxy_addr,
                                    req.id,
                                    sse_callback,
                                    account_cookies=account_cookies_proxy,
                                )
                            )

                            # On success, exit the loop immediately (stop trying other proxies)
                            if parse_result:
                                print(f"[LOG] 프록시 파싱 성공: {proxy_addr} - 다른 프록시 시도 중단")

                                # On proxy parsing success, update the proxy status panel (change to waiting)
                                try:
                                    config = get_config()
                                    user_language = config.get("language", "ko")
                                    translations = get_translations(user_language)

                                    success_msg = translations.get("proxy_parsing_success", "파싱 성공, 대기 중")

                                    await sse_manager.broadcast_message("proxy_success", {
                                        "id": req.id,
                                        "proxy": proxy_addr,
                                        "message": success_msg
                                    })
                                except Exception as sse_error:
                                    print(f"[WARNING] 프록시 성공 SSE 전송 실패: {sse_error}")

                                break

                        except Exception as proxy_parse_error:
                            print(f"[ERROR] 프록시 파싱 실패 ({retry_count + 1}): {proxy_parse_error}")
                            # Keep the last real reason. The loop below raises a
                            # generic "retries exceeded", and the classifier reads
                            # that text — so a precise verdict like 1fichier's
                            # VPS/VPN block was being thrown away, and routing
                            # never learned the host refuses that egress.
                            last_proxy_error = proxy_parse_error

                            # A refusal is not a broken proxy. Do not ask another
                            # proxy for the same blocked/quota-limited free flow.
                            if classify_error("파싱", str(proxy_parse_error)).kind != KIND_TRANSIENT:
                                raise

                            if req.use_proxy and proxy_addr:
                                # Record the failed proxy and increment the failure count
                                await proxy_manager.mark_proxy_failed(db, proxy_addr)
                                failed_count += 1

                                # Throttle SSE frequency (every 50, or every 10 seconds)
                                if self.should_send_sse(req.id, retry_count + 1):
                                    # Query the total failure count
                                    total_failed_count = await proxy_manager.get_total_failed_count(db)

                                    await sse_manager.broadcast_message("proxy_trying", {
                                        "id": req.id,
                                        "proxy": proxy_addr,
                                        "step": "파싱 실패",
                                        "current": retry_count + 1,
                                        "total": total_proxies,
                                        "failed": total_failed_count
                                    })
                                    print(f"[LOG] SSE 파싱실패 전송: {retry_count + 1}/{total_proxies} (실패: {total_failed_count})")
                                else:
                                    print(f"[LOG] SSE 파싱실패 스킵: {retry_count + 1}/{total_proxies} (실패: {total_failed_count})")

                                # Get the next proxy
                                proxy_addr = await proxy_manager.get_next_available_proxy(db, req.id)
                                if proxy_addr:
                                    proxies = _build_proxy_dict(proxy_addr)
                                    print(f"[LOG] 다음 프록시로 재시도: {proxy_addr}")
                                    # MUST increment before continue: get_next_available_proxy
                                    # now always returns a proxy (cooldown fallback), so this
                                    # counter is the loop's only bound — skipping it here would
                                    # spin forever once every proxy is on cooldown.
                                    retry_count += 1
                                    continue
                                else:
                                    print(f"[ERROR] 더 이상 사용 가능한 프록시가 없음")
                                    raise Exception("모든 프록시 시도 실패")
                            else:
                                raise proxy_parse_error

                        retry_count += 1

                        # Check the max retry count
                        if retry_count >= MAX_PROXY_PARSE_RETRIES:
                            print(f"[ERROR] 최대 프록시 파싱 재시도 횟수({MAX_PROXY_PARSE_RETRIES}) 초과")
                            break

                if not parse_result:
                    # On proxy parsing failure, reset the proxy status
                    if req.use_proxy:
                        try:
                            config = get_config()
                            user_language = config.get("language", "ko")
                            translations = get_translations(user_language)

                            failed_msg = translations.get("proxy_all_failed", "모든 프록시 시도 실패")

                            await sse_manager.broadcast_message("proxy_failed", {
                                "id": req.id,
                                "message": failed_msg
                            })
                        except Exception as sse_error:
                            print(f"[WARNING] 프록시 실패 SSE 전송 실패: {sse_error}")

                        if retry_count >= MAX_PROXY_PARSE_RETRIES:
                            # Re-raise the last real error rather than a bare
                            # retry count: the classifier works off this text, and
                            # "1fichier 차단: VPS/VPN IP 차단" is what tells routing
                            # to stop sending this host through the proxy.
                            if last_proxy_error is not None:
                                raise last_proxy_error
                            raise Exception(f"프록시 파싱 실패 - 최대 재시도 횟수({MAX_PROXY_PARSE_RETRIES}) 초과")
                        else:
                            raise Exception("프록시 파싱 실패 - 사용 가능한 프록시가 없음")
                    else:
                        raise Exception("파싱 실패")
            else:
                # Plain downloads go straight to downloading without parsing
                parse_result = {
                    'download_link': parse_url,  # Use the original URL as the download link
                    'file_info': None,
                    'wait_time': None
                }

            # If 1fichier file info is present, save it immediately (preparsing)
            if parse_result and parse_result.get('file_info'):
                file_info = parse_result['file_info']
                if _should_replace_file_name(req.file_name, file_info.get('name')):
                    req.file_name = file_info['name']
                    print(f"[LOG] 파일명 저장: {req.file_name}")

                if file_info.get('size') and not req.file_size:
                    req.file_size = file_info['size']
                    print(f"[LOG] 파일크기 저장: {req.file_size}")

                await db_async.commit(db)

                # Send the file info over SSE immediately
                print(f"[LOG] SSE로 파일 정보 전송 중: ID={req.id}, 파일명={req.file_name}, 크기={req.file_size}")
                await sse_manager.broadcast_message("filename_update", {
                    "id": req.id,
                    "filename": req.file_name,
                    "file_size": req.file_size
                })
                print(f"[LOG] SSE 파일 정보 전송 완료")

            if parse_result and parse_result.get('wait_time'):
                # The wait time was already handled in simple_parser
                wait_seconds = parse_result['wait_time']
                print(f"[LOG] 대기시간은 이미 파싱 중에 처리됨: {wait_seconds}초")

            # Check the download link
            print(f"[DEBUG] parse_result 전체: {parse_result}")
            if parse_result and parse_result.get('download_link'):
                download_url = parse_result['download_link']
                # Use the parsing session's cookies/headers for the download too (to keep the 1fichier session)
                # Merge the parser session cookies (Cloudflare bypass tokens, etc.) + the 1fichier account cookies.
                # This makes the aiohttp session use exactly the same auth/session context.
                session_cookies = dict(parse_result.get('cookies') or {})
                try:
                    fichier_cookies = await asyncio.get_event_loop().run_in_executor(
                        None, get_fichier_account_cookies
                    )
                    if fichier_cookies:
                        session_cookies.update(fichier_cookies)
                except Exception as cookie_merge_error:
                    print(f"[WARNING] 1fichier 계정 쿠키 병합 실패: {cookie_merge_error}")
                session_user_agent = parse_result.get('user_agent')
                session_referer = parse_result.get('referer') or parse_url
                print(f"[LOG] 다운로드 링크 획득: {download_url} (cookies={len(session_cookies)})")

                # For 1fichier, preserve the original file page. The download server link
                # expires quickly, so saving it as original_url would cause a 404 on retry.
                if "1fichier.com" in parse_url and req.original_url != parse_url and not is_container_url(req.original_url):
                    req.original_url = parse_url
                    await db_async.commit(db)

                # Don't change the URL; only the download proceeds with the new link

                print(f"[DEBUG] 다운로드 상태를 downloading으로 변경: {req.id}")
            else:
                print(f"[ERROR] parse_result에서 다운로드 링크를 찾을 수 없음!")
                print(f"[ERROR] parse_result: {parse_result}")
                if parse_result:
                    print(f"[ERROR] parse_result keys: {list(parse_result.keys())}")
                raise Exception("파싱 결과에서 다운로드 링크를 찾을 수 없음")

            await self.send_download_update(req.id, {
                "status": "downloading",
                "progress": 0,
                "message": "downloading_in_progress"
            })

            # Start the file download immediately
            req.status = StatusEnum.downloading
            await db_async.commit(db)
            download_started = True  # Label subsequent failures as download-stage failures

            print(f"[DEBUG] 로컬 방식으로 직접 다운로드 시작: {req.id}")

            # Set the file save path
            if not req.save_path:
                filename_to_use = req.file_name or f"download_{req.id}"
                req.save_path = generate_file_path(filename_to_use, is_temporary=True, owner=req.id)
                await db_async.commit(db)

            # Set the download start time
            if not req.started_at:
                req.started_at = datetime.datetime.now()
                await db_async.commit(db)

            # Download directly using the local method (passing the parser session's cookies/headers)
            await self._download_file_directly(
                req, db, download_url,
                cookies=session_cookies,
                user_agent=session_user_agent,
                referer=session_referer,
                parse_url=parse_url,  # Used for re-parsing on a 404/410 during download
            )
            print(f"[DEBUG] 직접 다운로드 완료: {req.id}")
            return True

        except Exception as e:
            print(f"[ERROR] 1fichier 처리 실패: {e}")
            print(f"[ERROR] 오류 상세:\n{traceback.format_exc()}")

            # Check the current status - keep the status if it is stopped
            await db_async.refresh(db, req)
            if req.status == StatusEnum.stopped:
                print(f"[LOG] 다운로드 {req.id}가 이미 정지됨, 상태 유지")
                return False
            # A queue pause or a user stop writes ``stopped`` and signals the task,
            # but a task that was already parsing can write its own status over
            # it. The signal is the reliable record that the stop was deliberate;
            # without this the row shows up as an unclassified failure.
            if cancel_signal.is_cancelled(req.id):
                print(f"[LOG] 다운로드 {req.id} 정지 신호 확인, 실패가 아니라 정지로 기록")
                req.status = StatusEnum.stopped
                req.next_retry_at = None
                await db_async.commit(db)
                return False

            if await self._fall_back_to_next_mirror(req, db, e):
                return False

            if getattr(e, "_failure_already_recorded", False):
                return False

            # Decide the stage label based on whether the download stage was entered
            # (an inner function may set status to failed and then re-raise, so we
            # must judge by our own flag rather than req.status)
            stage = "다운로드" if download_started else "파싱"
            verdict = apply_failure_to_request(req, stage, str(e))

            req.status = _status_after_failure(verdict)
            req.finished_at = datetime.datetime.now()
            await db_async.commit(db)

            await self.send_download_update(req.id, {
                "status": "failed",
                "message": verdict.user_message,
                "stage": stage,
                "raw_error": str(e),
                "failure_kind": verdict.kind,
                "next_retry_at": verdict.next_retry_at.isoformat() if verdict.next_retry_at else None,
                "attempt_count": verdict.attempt_count,
            })
            return False

    async def _apply_response_filename(self, req, db, response, initial_size):
        # Prefer the server-provided filename (Content-Disposition) when ours is
        # missing, a placeholder, or a bare file code without an extension. Only
        # when nothing has been written yet (initial_size == 0) so resume isn't broken.
        if initial_size == 0:
            disp_name = (
                _filename_from_disposition(response.headers.get("Content-Disposition"))
                or _filename_from_url(response.url)
            )
            if disp_name and _name_needs_resolution(req.file_name):
                req.file_name = disp_name
                req.save_path = generate_file_path(disp_name, is_temporary=True, owner=req.id)
                await db_async.commit(db)
                print(f"[LOG] 응답 파일명 적용: {disp_name}")
                await sse_manager.broadcast_message("filename_update", {
                    "id": req.id,
                    "filename": req.file_name,
                })


    async def _consume_response_and_finish(
        self,
        req: DownloadRequest,
        db: Session,
        response,
        initial_size: int,
        download_mode: str,
    ):
        """After receiving a 200/206 response, read the body and run completion handling."""
        await self._apply_response_filename(req, db, response, initial_size)

        # If we still can't determine a real filename (no extension) after the
        # parser and Content-Disposition, the source gave us nothing usable — fail
        # rather than saving a file under a placeholder/code name.
        if initial_size == 0 and _name_needs_resolution(req.file_name):
            raise Exception("파일명(확장자)을 확인할 수 없어 다운로드를 중단했습니다")

        # Update Content-Length / Content-Range. Both a 200 (starting at byte zero)
        # and a 206 (initial_size + remaining Content-Length, or Content-Range
        # complete-length) state the resource's exact byte length and supersede
        # rounded HTML display estimates (e.g., "2.19 GB").
        content_length = response.headers.get('Content-Length')
        total_size = (
            complete_length(response.headers.get('Content-Range'))
            or total_size_from_content_length(content_length, initial_size)
        )
        if total_size is not None and total_size > 0:
            req.total_size = total_size
            await db_async.commit(db)
            print(f"[LOG] Content-Length로 total_size 설정: {req.total_size}")

        # Telegram download-start notification
        try:
            file_name = req.file_name or "Unknown File"
            file_size = req.file_size
            send_telegram_start_notification(file_name, download_mode, "ko", file_size, file_size_bytes=req.total_size)
            print(f"[LOG] 텔레그램 다운로드 시작 알림 전송: {file_name}")
        except Exception as telegram_error:
            print(f"[WARNING] 텔레그램 다운로드 시작 알림 실패: {telegram_error}")

        # Actual file download
        print(f"[DEBUG] 파일 다운로드 시작 - 초기크기: {initial_size}, 총크기: {req.total_size}")
        downloaded_size = await download_file_content(
            response, req.save_path, initial_size, req.total_size, req, db
        )
        print(f"[DEBUG] 파일 다운로드 완료 - 최종크기: {downloaded_size}")

        await db_async.refresh(db, req)
        if cancel_signal.is_cancelled(req.id) or req.status == StatusEnum.stopped:
            print(f"[LOG] 다운로드 {req.id} 정지 확인, 완료 처리 건너뜀")
            req.status = StatusEnum.stopped
            req.next_retry_at = None
            await db_async.commit(db)
            return

        # 완료로 찍기 전에 실제 파일인지 확인한다. .part 를 최종 이름으로
        # 바꾸기 전에 봐야 쓰레기가 최종 이름을 차지하지 않는다.
        assert_downloaded_a_real_file(
            req, downloaded_size, response.headers.get("Content-Type") or ""
        )

        await self._finalize_completed_file(req, db, downloaded_size, download_mode)

    async def _probe_line_block(self, url: str) -> str:
        """Ask :80 what intercepted :443, or return "" if nothing did.

        Only called once the TLS error already said something answered without
        TLS, so this costs one small request on a download that has already
        failed — and it is the only way to see the page, which the filter serves
        on :80 alone. Returning "" leaves the caller's original message intact.
        """
        parts = urlparse(url)
        plain = urlunparse(("http", parts.hostname or "", parts.path, "", "", ""))
        timeout = aiohttp.ClientTimeout(total=_BLOCK_PROBE_TIMEOUT_SEC)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(plain, allow_redirects=False) as response:
                    preview = await response.content.read(_BLOCK_PAGE_SNIFF_BYTES)
        except Exception as probe_error:
            print(f"[LOG] 차단 페이지 확인 실패(무시): {probe_error}")
            return ""

        notice = _network_block_notice(preview)
        if notice:
            print(f"[LOG] 회선 차단 확인: {parts.hostname}")
            return f"{notice} — 대상 도메인: {parts.hostname}"
        # :80 answered real HTTP (any status, no block markers) while the TLS
        # handshake on :443 broke. No filter page exists for this shape of block
        # — an SNI filter leaves :80 completely untouched — so say so instead of
        # falling back to the misleading "node outage" message.
        print(f"[LOG] 회선 SNI 차단 의심: {parts.hostname} (:80 정상, :443 TLS 실패)")
        return _sni_block_notice(parts.hostname or "")

    async def _probe_complete_length(self, session, url, headers, proxy=None):
        """Learn the resource's full length, or ``None`` if it cannot be had.

        Two asks, cheapest first. ``Range: bytes=0-0`` costs one byte and most
        servers answer it with the total in ``Content-Range``. A server that
        refuses ranges outright teaches nothing that way, so the fallback drops
        the header entirely: a plain response states the whole length in
        ``Content-Length``, and the body is never read.

        Giving up after the first ask left a row with no way forward — same
        ``.part``, same Range, same 416, on every retry, forever.
        """
        probe_headers = {**headers, "Range": PROBE_RANGE}
        async with session.get(url, headers=probe_headers, proxy=proxy) as probe:
            length = probed_complete_length(
                probe.status,
                probe.headers.get("Content-Range"),
                probe.headers.get("Content-Length"),
            )
            print(f"[LOG] 길이 확인 프로브: HTTP {probe.status} → {length}")
            if length is not None:
                return length

        plain_headers = {k: v for k, v in headers.items() if k.lower() != "range"}
        async with session.get(url, headers=plain_headers, proxy=proxy) as plain:
            length = probed_complete_length(
                plain.status,
                plain.headers.get("Content-Range"),
                plain.headers.get("Content-Length"),
            )
            print(f"[LOG] 길이 확인 재시도(Range 없음): HTTP {plain.status} → {length}")
            return length

    async def _resolve_range_overrun(
        self,
        req: DownloadRequest,
        db: Session,
        response,
        part_size: int,
        download_mode: str,
        session,
        url: str,
        headers: dict,
        proxy=None,
    ) -> bool:
        """Recover from a ``416``: the ``.part`` sits at or past the end.

        Returns ``True`` when the file turned out to be complete and has been
        finalized, ``False`` when the caller should drop the ``.part`` and
        re-request the whole file.

        Four rows sat permanently failed on this: their ``.part`` was the
        finished file byte-for-byte, but ``total_size`` had been inflated by an
        earlier resume, so the completeness check refused to finalize and every
        retry asked for a range past the end.

        The ``.part`` is only discarded once we *know* the length disagrees.
        RFC 7233 merely recommends ``Content-Range`` on a 416, so when the
        server omits it we spend one byte to find out rather than guess — the
        guess would throw away gigabytes we already hold.
        """
        total = complete_length(response.headers.get("Content-Range"))
        if total is None:
            total = await self._probe_complete_length(session, url, headers, proxy)

        if total is not None and total == part_size:
            print(f"[LOG] 416: .part 이 이미 완본 — 마무리만 수행 ({part_size} bytes)")
            req.total_size = part_size
            await self._finalize_completed_file(req, db, part_size, download_mode)
            return True

        if total is None:
            print(
                f"[WARNING] 416: 리소스 길이를 확인하지 못해 .part({part_size} bytes)을 "
                f"보존한 채 실패로 남긴다"
            )
            raise Exception(
                "HTTP 416: 이어받기 지점이 파일 끝을 넘었으나 실제 길이를 확인할 수 없습니다"
            )

        if not req.save_path.endswith(PART_SUFFIX):
            # Discarding only ever means "throw away a partial". Without the
            # suffix this is a file the user already has, and no length
            # mismatch justifies deleting it out from under them.
            print(
                f"[WARNING] 416: {req.save_path} 은 {PART_SUFFIX} 파일이 아니라 "
                f"지우지 않는다"
            )
            raise Exception(
                "HTTP 416: 이어받기 지점이 파일 끝을 넘었으나 대상이 완성 파일이라 "
                "삭제하지 않았습니다"
            )

        print(
            f"[LOG] 416: .part({part_size} bytes)이 실제 길이({total} bytes)와 "
            f"어긋남 — 처음부터 다시 받는다"
        )
        os.remove(req.save_path)
        return False

    async def _finalize_completed_file(
        self,
        req: DownloadRequest,
        db: Session,
        downloaded_size: int,
        download_mode: str,
    ):
        """Turn a fully-written ``.part`` into a completed download.

        Split out of ``_consume_response_and_finish`` because the 416 path
        reaches the same end state without a response body to read: the file was
        already on disk in full, only the bookkeeping was missing.
        """
        # Rename .part → final file name
        req.save_path = await finish_part(req.save_path)
        await db_async.commit(db)

        # Completion handling
        print(f"[LOG] 다운로드 완료 처리 시작: {req.id}")
        req.status = StatusEnum.done
        req.downloaded_size = downloaded_size
        req.finished_at = datetime.datetime.now()
        _clear_failure_metadata(req)
        await db_async.commit(db)

        await self.send_download_update(req.id, {
            "status": "done",
            "progress": 100,
            "message": "다운로드 완료"
        })

        # Telegram success notification
        try:
            processing_time = None
            if req.started_at and req.finished_at:
                time_diff = req.finished_at - req.started_at
                hours, remainder = divmod(int(time_diff.total_seconds()), 3600)
                minutes, seconds = divmod(remainder, 60)
                processing_time = f"{hours:02d}:{minutes:02d}:{seconds:02d}"
            send_telegram_notification(
                req.file_name, "success", language="ko",
                file_size_str=req.file_size, save_path=req.save_path,
                requested_time=processing_time, download_mode=download_mode,
            )
        except Exception as telegram_error:
            print(f"[WARNING] 텔레그램 성공 알림 실패: {telegram_error}")

        # Cooldown to avoid back-to-back 1fichier requests
        if "1fichier" in req.url.lower():
            print(f"[LOG] 1fichier 다운로드 완료 - 5초 쿨다운 시작")
            await asyncio.sleep(5)
            print(f"[LOG] 1fichier 쿨다운 완료")

    async def _reparse_for_retry(
        self,
        req: DownloadRequest,
        parse_url: str,
        proxy_addr: Optional[str] = None,
        proxies: Optional[Dict[str, str]] = None,
    ):
        """Re-parse when link expiry is detected during download (e.g. via 404/410).

        The return value has the same format as the result dict of
        ``parse_1fichier_simple_sync``. Returns ``None`` on failure.
        """
        parse_url = choose_1fichier_parse_url(parse_url)
        if not parse_url:
            return None
        try:
            return await self._run_parser(
                parse_url,
                lambda: parse_1fichier_simple_sync(
                    parse_url,
                    req.password,
                    proxies,
                    proxy_addr,
                    req.id,
                ),
            )
        except Exception as reparse_error:
            print(f"[ERROR] 재파싱 오류: {reparse_error}")
            raise

    async def _reparse_special_for_retry(
        self,
        req: DownloadRequest,
        proxies: Optional[Dict[str, str]] = None,
    ):
        """Re-resolve a special-hoster page (datanodes/MegaUp/...) to a fresh link.

        Special hosters spread files across per-request download nodes (e.g.
        node42.datanodes.to). When the assigned node is dead/unreachable, the
        stored node URL keeps failing — re-parsing the original page makes the
        host hand out a new node. Same result format as
        ``parse_special_hoster_sync``; returns ``None`` on failure.
        """
        source_url = req.original_url or req.url
        try:
            return await self._run_special_parser(
                source_url,
                lambda: parse_special_hoster_sync(source_url, req.password, proxies=proxies),
            )
        except Exception as reparse_error:
            print(f"[ERROR] 특수 호스터 재파싱 오류: {reparse_error}")
            raise

    async def _sleep_unless_cancelled(self, req: DownloadRequest, seconds: float) -> bool:
        """Sleep up to ``seconds``, returning True if the download was cancelled
        meanwhile so the caller can abort the wait. Polls once a second so a stop
        press doesn't have to sit out the whole backoff."""
        waited = 0.0
        while waited < seconds:
            if cancel_signal.is_cancelled(req.id):
                return True
            step = min(1.0, seconds - waited)
            await asyncio.sleep(step)
            waited += step
        return cancel_signal.is_cancelled(req.id)

    async def _wait_until_online(self, req: DownloadRequest, url: str) -> bool:
        """Sit out a lost internet connection. True when it was down and came back."""
        target = urlparse(url)
        port = target.port or (80 if target.scheme == "http" else 443)
        if await is_online(target.hostname or "", port):
            return False
        print(f"[WARNING] 인터넷 연결 끊김 - 대기: {req.id}")
        await self.send_download_update(req.id, {
            "status": "downloading",
            "download_speed": 0,
            "stall": "offline",
            "message": "인터넷 연결이 끊겼습니다. 다시 연결되면 이어받습니다.",
        })
        waited = 0
        while waited < OFFLINE_MAX_WAIT_SEC:
            if await self._sleep_unless_cancelled(req, OFFLINE_POLL_SEC):
                return False
            waited += OFFLINE_POLL_SEC
            if await is_online(target.hostname or "", port):
                print(f"[LOG] 인터넷 연결 복구 - 이어받기: {req.id}")
                return True
        return False

    async def _download_file_directly(
        self,
        req: DownloadRequest,
        db: Session,
        download_url: str,
        cookies: Optional[Dict[str, str]] = None,
        user_agent: Optional[str] = None,
        referer: Optional[str] = None,
        parse_url: Optional[str] = None,
        max_reparse: int = 0,
    ):
        """Direct download (same as the local method).

        cookies, user_agent, referer are arguments for passing through the
        session info that cloudscraper used during the parsing stage. The
        1fichier download server returns a 404 without the same cookies/UA as
        the parsing session, so they must be passed along.

        If ``parse_url`` is given, on receiving a 404/410 during download it
        automatically re-parses up to ``max_reparse`` times to obtain a new
        download_url/session and retry. (1fichier download links often expire
        soon after issuance or 404 due to session loss.)
        """
        assert_resolved_file_url(download_url)
        try:
            print(f"[LOG] 직접 다운로드 시작: {urlparse(download_url).hostname}")

            # Set the download start time (avoid duplicates)
            if not req.started_at:
                req.started_at = datetime.datetime.now()
                await db_async.commit(db)

            if not req.save_path:
                filename_to_use = req.file_name or f"download_{req.id}"
                req.save_path = generate_file_path(filename_to_use, is_temporary=True, owner=req.id)
                await db_async.commit(db)

            if ensure_own_part(req):
                await db_async.commit(db)
            timeout = TRANSFER_TIMEOUT

            reparse_attempted = 0
            same_url_retries = 0
            progress_resumes = 0
            current_url = download_url
            current_cookies = cookies or {}
            current_ua = user_agent
            current_referer = referer
            reparse_url = choose_1fichier_parse_url(parse_url)
            is_special = is_special_hoster_url(admission_url(req))
            flaresolverr_cookie_attempted = False
            drive_confirmation_attempted = False

            part_size = 0
            resume_mismatches = 0

            while True:
                try:
                    async with aiohttp.ClientSession(
                        timeout=timeout,
                        **build_download_cookie_options(current_cookies, current_url),
                    ) as session:
                        headers = build_download_headers(user_agent=current_ua, referer=current_referer)
                        initial_size = 0

                        # Check for an existing file (resume support)
                        part_size = os.path.getsize(req.save_path) if os.path.exists(req.save_path) else 0
                        if part_size > 0:
                            initial_size = resume_offset(part_size)
                            headers['Range'] = f'bytes={initial_size}-'
                            print(f"[DEBUG] 이어받기: {part_size} bytes")

                        async with session.get(current_url, headers=headers) as response:
                            # AkiraBox may issue a signed URL whose storage
                            # server refuses the GET. This observed plain-text
                            # 403 is not proof of deletion or a missing file.
                            # It also is not a Cloudflare challenge: do not
                            # repeat it through a cookie-solving fallback.
                            refusal_preview = b""
                            if response.status == 403:
                                refusal_preview = await response.content.read(2048)
                            if terabox_cookie_domain(current_url):
                                auth_error = terabox_download_error(response.status, refusal_preview)
                                if auth_error:
                                    raise Exception(auth_error)
                            if response.status == 403 and canonical_host(urlparse(admission_url(req)).hostname) == "akirabox.com":
                                if b"the link is not available at this time" in refusal_preview.lower():
                                    raise Exception("akirabox storage unavailable")
                            if (
                                response.status == 403
                                and is_special
                                and any(marker in refusal_preview.lower() for marker in (
                                    b"challenge-platform", b"cf_chl", b"cf-chl-", b"checking your browser",
                                ))
                                and not flaresolverr_cookie_attempted
                            ):
                                flaresolverr_cookie_attempted = True
                                cf_context = await self._run_parser(
                                    admission_url(req),
                                    lambda: get_flaresolverr_context_for_url(
                                        current_url,
                                        referer=current_referer or req.url,
                                    ),
                                )
                                cf_cookies = cf_context.get("cookies") or {}
                                if cf_cookies.get("cf_clearance") and cf_cookies.get("cf_clearance") != current_cookies.get("cf_clearance"):
                                    current_cookies = {**current_cookies, **cf_cookies}
                                    current_ua = cf_context.get("user_agent") or current_ua
                                    print(f"[LOG] FlareSolverr 쿠키 확보, 호스팅 최종 링크 재시도: {list(cf_cookies.keys())}")
                                    continue
                            if response.status == RANGE_NOT_SATISFIABLE and initial_size > 0:
                                if await self._resolve_range_overrun(
                                    req, db, response, part_size,
                                    download_mode="proxy" if req.use_proxy else "local",
                                    session=session, url=current_url, headers=headers,
                                ):
                                    return
                                continue
                            if response.status not in [200, 206]:
                                message = http_failure_message(response.status, response.reason, response.headers)
                                if response.status == 429:
                                    preview = await response.content.read(_BLOCK_PAGE_SNIFF_BYTES)
                                    notice = preview.decode("utf-8", "ignore")
                                    if is_single_download_refusal(notice):
                                        message += "; only one file at a time"
                                raise Exception(message)
                            # A 200 answering our Range means the range was
                            # ignored and the body restarts at byte zero, so the
                            # bytes on disk must be overwritten, not appended to.
                            initial_size = effective_initial_size(response.status, initial_size)
                            assert_range_answered(response, initial_size)
                            content_type = (response.headers.get("Content-Type") or "").lower()
                            # 호스터 등록 여부와 무관하게 본다. 예전에는
                            # is_special_hoster_url() 로 게이팅돼 있어서 등록되지
                            # 않은 호스터(multiup 등)의 HTML 이 파일로 저장됐다.
                            if "text/html" in content_type:
                                if canonical_host(urlparse(admission_url(req)).hostname) == "drive.google.com":
                                    if drive_confirmation_attempted:
                                        raise Exception("Google Drive 공개 파일 확인 후에도 파일 대신 HTML을 반환했습니다; 자동 반복 없음")
                                    body = await read_confirmation_body(response.content)
                                    next_url = google_drive_confirmation(body, str(response.url), parse_url or req.url)
                                    if not next_url:
                                        raise Exception("Google Drive 공개 파일 확인 단계 미확인")
                                    drive_confirmation_attempted = True
                                    current_cookies.update({c.key: c.value for c in session.cookie_jar})
                                    current_referer, current_url = str(response.url), next_url
                                    continue
                                # 본문 앞부분을 봐야 이게 호스터의 캡차인지, 내
                                # 회선의 차단 안내 페이지인지 구분할 수 있다.
                                preview = await response.content.read(_BLOCK_PAGE_SNIFF_BYTES)
                                if is_single_download_refusal(preview.decode("utf-8", "ignore")):
                                    raise Exception("호스팅 파일 서버: only one file at a time")
                                raise Exception(
                                    _network_block_notice(preview)
                                    or "호스팅 최종 링크가 파일 대신 HTML/보안 확인 페이지를 반환함"
                                )
                            # Continue handling the response at the same indentation level so we
                            # can reuse the code that lives outside the with-block below.
                            await self._consume_response_and_finish(
                                req, db, response, initial_size,
                                download_mode="proxy" if req.use_proxy else "local",
                            )
                            return  # Exit immediately on success
                except Exception as e:
                    if isinstance(e, ResumeMismatch) and resume_mismatches < 2:
                        # The bad tail is already gone; ask again from there.
                        resume_mismatches += 1
                        continue
                    if _is_line_error(e) and await self._wait_until_online(req, current_url):
                        continue
                    err_text = str(e) or type(e).__name__
                    lowered = err_text.lower()
                    expired = ("HTTP 404" in err_text or "HTTP 410" in err_text
                               or "Not Found" in err_text or "Gone" in err_text)
                    # Special hosters assign a per-request download node; a connect
                    # timeout / refused / reset means that node is unreachable, so
                    # re-resolving the page yields a fresh node instead of hammering
                    # the dead one. (1fichier links don't rotate this way, so this
                    # extra trigger is scoped to special hosters.)
                    conn_failed = is_special and any(k in lowered for k in (
                        "timeout", "timed out", "connection reset",
                        "connection refused", "cannot connect",
                        "server disconnected", "connection closed",
                    ))
                    # Mid-transfer drop: the connection WAS established and bytes
                    # were flowing, but it was cut before Content-Length was met
                    # (flaky node / CDN reset / TLS record drop). Unlike conn_failed
                    # this is NOT a node-reachability problem — the node is fine — so
                    # any host (1fichier, mediafire, datanodes, megaup, etc.) can
                    # retry the SAME url and RESUME from the .part via Range.
                    stream_incomplete = any(k in lowered for k in (
                        "payload is not completed",
                        "not enough data to satisfy content length",
                        "contentlengtherror",
                        "response payload is not completed",
                        "incompleteread", "incomplete read",
                        "record layer failure",
                        "sslerror",
                        "전송이 중간에 끊겼습니다",
                    ))

                    current_disk_size = (
                        os.path.getsize(req.save_path)
                        if getattr(req, "save_path", None) and os.path.exists(req.save_path)
                        else 0
                    )
                    moved = current_disk_size > part_size
                    # A reset or a silent line after bytes flowed is a drop too,
                    # whatever words the error uses.
                    stream_incomplete = stream_incomplete or (moved and _is_line_error(e))
                    if (
                        stream_incomplete
                        and moved
                        and progress_resumes < MAX_PROGRESS_RESUMES
                    ):
                        progress_resumes += 1
                        same_url_retries = 0

                    retry_backoff_schedule = (
                        STREAM_INCOMPLETE_RETRY_BACKOFF_SEC
                        if stream_incomplete
                        else SPECIAL_NODE_RETRY_BACKOFF_SEC
                    )

                    # Transient node outage / mid-stream drop: retry the SAME url on
                    # a short backoff first — the node usually recovers within
                    # seconds and the .part resumes via Range. (Re-resolving is
                    # futile for a connect failure since datanodes pins a file to
                    # its node; for a stream drop the same url just resumes.) Only
                    # when these are exhausted do we fall through.
                    if (
                        (conn_failed or stream_incomplete)
                        and not expired
                        and same_url_retries < len(retry_backoff_schedule)
                    ):
                        backoff = retry_backoff_schedule[same_url_retries]
                        same_url_retries += 1
                        total_tries = len(retry_backoff_schedule)
                        reason = "전송 중 연결 끊김" if stream_incomplete else "노드 연결 실패"
                        print(f"[WARNING] {reason}({err_text}) - "
                              f"동일 URL 이어받기 재시도 {same_url_retries}/{total_tries} "
                              f"({backoff}s 대기)")
                        await self.send_download_update(req.id, {
                            "status": "downloading",
                            "download_speed": 0,
                            "stall": "reconnect",
                            "message": f"{reason} — {backoff}초 후 이어받기 재시도 "
                                       f"({same_url_retries}/{total_tries})",
                        })
                        if await self._sleep_unless_cancelled(req, backoff):
                            raise
                        continue  # retry the same current_url

                    # Same-URL retries exhausted on a special-hoster node
                    # connection failure. Re-resolving is futile — datanodes pins a
                    # file to its node, so it hands back the SAME unreachable node.
                    # Fail now with a clear, node-specific message (which host:port,
                    # and the likely non-standard-port block cause) instead of
                    # looping on a guaranteed-dead reparse. (Expiry/404 still
                    # re-parses below; that's a genuinely fresh-link case.)
                    if conn_failed and not expired:
                        node = urlparse(current_url).netloc or current_url
                        notice = ""
                        if looks_like_plaintext_on_tls_port(err_text):
                            notice = await self._probe_line_block(current_url)
                        if notice:
                            raise Exception(notice)
                        raise Exception(
                            f"다운로드노드연결실패: {node} 에 연결할 수 없습니다 "
                            f"(노드 일시 장애 또는 비표준 포트 차단 가능)"
                        )

                    should_reparse = expired or conn_failed
                    can_reparse = (
                        should_reparse
                        and reparse_attempted < max_reparse
                        and (reparse_url or is_special)
                    )
                    if not can_reparse:
                        raise

                    reparse_attempted += 1
                    reason = "노드 연결 실패" if conn_failed and not expired else "링크 만료/세션손실"
                    print(f"[WARNING] 다운로드 실패({reason}: {err_text}) - "
                          f"재해석 시도 {reparse_attempted}/{max_reparse}")

                    if is_special:
                        new_result = await self._reparse_special_for_retry(req, proxies=None)
                    else:
                        new_result = await self._reparse_for_retry(
                            req, reparse_url, proxy_addr=None, proxies=None,
                        )
                    if not new_result or not new_result.get('download_link'):
                        raise Exception("재파싱 실패: 새 다운로드 링크를 얻지 못함")

                    new_url = new_result['download_link']
                    print(f"[LOG] 재해석 새 링크 획득: {new_url} (이전: {current_url})")
                    current_url = new_url
                    current_cookies = new_result.get('cookies') or current_cookies
                    current_ua = new_result.get('user_agent') or current_ua
                    current_referer = new_result.get('referer') or current_referer
                    # Retry on the next loop iteration

        except Exception as e:
            print(f"[ERROR] 직접 다운로드 실패: {e}")
            await db_async.refresh(db, req)
            if cancel_signal.is_cancelled(getattr(req, "id", None)) or getattr(req, "status", None) == StatusEnum.stopped:
                req.status = StatusEnum.stopped
                req.next_retry_at = None
                await db_async.commit(db)
                return
            if await self._fall_back_to_next_mirror(req, db, e):
                return
            verdict = apply_failure_to_request(req, "다운로드", str(e) or type(e).__name__)
            user_message = verdict.user_message
            req.status = _status_after_failure(verdict)
            req.finished_at = datetime.datetime.now()
            await db_async.commit(db)

            await self.send_download_update(req.id, {
                "status": "failed",
                "message": user_message,
                "stage": "다운로드",
                "raw_error": str(e),
                "failure_kind": verdict.kind,
                "next_retry_at": verdict.next_retry_at.isoformat() if verdict.next_retry_at else None,
                "attempt_count": verdict.attempt_count,
            })

            # Telegram failure notification
            try:
                # Compute the processing time (even on failure)
                processing_time = None
                if req.started_at and req.finished_at:
                    time_diff = req.finished_at - req.started_at
                    hours, remainder = divmod(int(time_diff.total_seconds()), 3600)
                    minutes, seconds = divmod(remainder, 60)
                    processing_time = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

                print(f"[DEBUG] 텔레그램 실패 알림 전송 시작: {req.file_name}")
                send_telegram_notification(
                    req.file_name, "failed", error=user_message, language="ko",
                    file_size_str=req.file_size, requested_time=processing_time,
                    download_mode="proxy" if req.use_proxy else "local",
                    attempted_url=current_url, attempt_count=verdict.attempt_count,
                    failure_kind=verdict.kind,
                )
            except Exception as telegram_error:
                print(f"[WARNING] 텔레그램 실패 알림 실패: {telegram_error}")

            try:
                setattr(e, "_failure_already_recorded", True)
            except Exception:
                pass
            raise e

    async def _download_local_async(self, req: DownloadRequest, db: Session):
        """Pure local download async implementation (excluding 1fichier)"""
        assert_resolved_file_url(req.url)
        print(f"[DEBUG] _download_local_async 시작: {req.id}")
        await self.send_download_log(req.id, "로컬 다운로드 시작")

        if is_mega_url(req.url):
            await self._download_mega_async(req, db)
            return

        if is_special_hoster_url(req.url):
            await self._download_special_hoster_async(req, db)
            return

        # Local download logic
        req.status = StatusEnum.downloading
        await db_async.commit(db)

        await self.send_download_update(req.id, {
            "status": "downloading",
            "progress": 0,
            "message": "로컬 다운로드 중..."
        })

        # Actual local download implementation
        await self._perform_local_download_async(req, db)

    async def _perform_file_download_async(
        self,
        req: DownloadRequest,
        db: Session,
        download_url: str = None,
        success_proxy: str = None,
        cookies: Optional[Dict[str, str]] = None,
        user_agent: Optional[str] = None,
        referer: Optional[str] = None,
    ):
        """Perform the actual file download (including the parsing session context)."""
        assert_resolved_file_url(download_url or req.url)
        try:
            print(f"[DEBUG] 파일 다운로드 시작: {req.id}")

            # Build the file save path (including the .part extension)
            print(f"[LOG] 다운로드 파일명 확인: req.file_name={req.file_name}, save_path={req.save_path}")
            if not req.save_path:
                filename_to_use = req.file_name or f"download_{req.id}"
                print(f"[LOG] 파일명 결정: '{filename_to_use}'")
                req.save_path = generate_file_path(filename_to_use, is_temporary=True, owner=req.id)
                print(f"[LOG] 생성된 저장 경로: '{req.save_path}'")
                await db_async.commit(db)

            # Proxy download retry logic - retry while available proxies remain
            if ensure_own_part(req):
                await db_async.commit(db)
            timeout = TRANSFER_TIMEOUT
            download_success = False
            retry_count = 0
            proxy_addr = None

            # In proxy mode, track the total count and failure count
            total_proxies = 0
            failed_count = 0
            if req.use_proxy:
                total_proxy_list = await proxy_manager.get_user_proxy_list(db)
                total_proxies = len(total_proxy_list) if total_proxy_list else 0

            # Proxy download: as many as the proxy count; general download: 3 retries
            MAX_DOWNLOAD_RETRIES = (
                min(MAX_DOWNLOAD_RETRIES_PROXY_CAP, total_proxies)
                if req.use_proxy else MAX_DOWNLOAD_RETRIES_LOCAL
            )
            while not download_success and retry_count < MAX_DOWNLOAD_RETRIES:
                # Check the download-stopped state
                await db_async.refresh(db, req)
                if req.status == StatusEnum.stopped:
                    print(f"[LOG] 다운로드 정지됨, 다운로드 중단: {req.id}")
                    return

                if req.use_proxy:
                    # On the first attempt, use the proxy that succeeded at parsing
                    if retry_count == 0 and success_proxy:
                        proxy_addr = success_proxy
                        print(f"[LOG] 파싱 성공 프록시 재사용: {proxy_addr}")
                    else:
                        proxy_addr = await proxy_manager.get_next_available_proxy(db, req.id)
                        if not proxy_addr:
                            print(f"[ERROR] 더 이상 사용 가능한 프록시가 없음")
                            raise Exception("모든 프록시 시도 실패")

                try:
                    # Proxy setup
                    connector = None
                    if req.use_proxy and proxy_addr:
                        print(f"[LOG] 다운로드 프록시 시도 {retry_count + 1}: {proxy_addr}")

                        # Throttle SSE frequency (every 50, or every 10 seconds)
                        if self.should_send_sse(req.id, retry_count + 1):
                            total_failed_count = await proxy_manager.get_total_failed_count(db)
                            await sse_manager.broadcast_message("proxy_trying", {
                                "id": req.id,
                                "proxy": proxy_addr,
                                "step": "다운로드",
                                "current": retry_count + 1,
                                "total": total_proxies,
                                "failed": total_failed_count
                            })
                            print(f"[LOG] SSE 다운로드시도 전송: {retry_count + 1}/{total_proxies} (실패: {total_failed_count})")
                        else:
                            total_failed_count = await proxy_manager.get_total_failed_count(db)
                            print(f"[LOG] SSE 다운로드시도 스킵: {retry_count + 1}/{total_proxies} (실패: {total_failed_count})")

                        connector = aiohttp.TCPConnector()

                    proxy_url = f"http://{proxy_addr}" if req.use_proxy and proxy_addr else None
                    session_cookies = cookies or {}
                    async with aiohttp.ClientSession(
                        timeout=timeout,
                        connector=connector,
                        **build_download_cookie_options(session_cookies, download_url or req.url),
                    ) as session:
                            headers = build_download_headers(user_agent=user_agent, referer=referer)
                            initial_size = 0

                            # Check for an existing file (resume support)
                            part_size = os.path.getsize(req.save_path) if os.path.exists(req.save_path) else 0
                            if part_size > 0:
                                initial_size = resume_offset(part_size)
                                headers['Range'] = f'bytes={initial_size}-'
                                print(f"[DEBUG] 이어받기: {part_size} bytes")

                            actual_url = download_url if download_url else req.url
                            async with session.get(actual_url, headers=headers, proxy=proxy_url) as response:
                                if response.status == RANGE_NOT_SATISFIABLE and initial_size > 0:
                                    if await self._resolve_range_overrun(
                                        req, db, response, part_size,
                                        download_mode="proxy" if proxy_url else "local",
                                        session=session, url=actual_url,
                                        headers=headers, proxy=proxy_url,
                                    ):
                                        download_success = True
                                        break
                                    # The .part is gone; let the bounded retry
                                    # loop re-request the whole file from zero.
                                    raise Exception("HTTP 416: 이어받기 지점이 파일 끝을 넘어 처음부터 다시 받습니다")
                                if response.status not in [200, 206]:
                                    raise Exception(http_failure_message(
                                        response.status, response.reason, response.headers
                                    ))

                                # A 200 answering our Range means the range was
                                # ignored and the body restarts at byte zero, so
                                # what is on disk must be overwritten.
                                initial_size = effective_initial_size(response.status, initial_size)
                                assert_range_answered(response, initial_size)

                                content_type = (response.headers.get("Content-Type") or "").lower()
                                if "text/html" in content_type or "application/json" in content_type:
                                    preview = await response.content.read(_BLOCK_PAGE_SNIFF_BYTES)
                                    raise Exception(_network_block_notice(preview) or "파일 대신 HTML/API 페이지를 반환했습니다")
                                await self._apply_response_filename(req, db, response, initial_size)

                                # Content-Length / Content-Range. Both 200 and 206
                                # state the true byte length and supersede any
                                # approximate size parsed from HTML metadata.
                                content_length = response.headers.get('Content-Length')
                                total_size = (
                                    complete_length(response.headers.get('Content-Range'))
                                    or total_size_from_content_length(content_length, initial_size)
                                )
                                if total_size is not None and total_size > 0:
                                    req.total_size = total_size
                                    await db_async.commit(db)
                                    print(f"[LOG] Content-Length로 total_size 설정: {req.total_size}")

                                # Telegram download-start notification (after the HTTP connection succeeds)
                                try:
                                    file_name = req.file_name or "Unknown File"
                                    file_size = req.file_size
                                    download_mode = "proxy" if proxy_url else "local"
                                    send_telegram_start_notification(file_name, download_mode, "ko", file_size, file_size_bytes=req.total_size)
                                    print(f"[LOG] 텔레그램 다운로드 시작 알림 전송: {file_name}")
                                except Exception as telegram_error:
                                    print(f"[WARNING] 텔레그램 다운로드 시작 알림 실패: {telegram_error}")

                                # Actual file download
                                print(f"[DEBUG] 파일 다운로드 시작 - 초기크기: {initial_size}, 총크기: {req.total_size}")
                                downloaded_size = await download_file_content(
                                    response, req.save_path, initial_size, req.total_size, req, db
                                )
                                print(f"[DEBUG] 파일 다운로드 완료 - 최종크기: {downloaded_size}")

                                await db_async.refresh(db, req)
                                if cancel_signal.is_cancelled(getattr(req, "id", None)) or getattr(req, "status", None) == StatusEnum.stopped:
                                    print(f"[LOG] 다운로드 {req.id} 정지 확인, 완료 처리 건너뜀")
                                    req.status = StatusEnum.stopped
                                    req.next_retry_at = None
                                    await db_async.commit(db)
                                    return

                                # 완료로 찍기 전에 실제 파일인지 확인한다.
                                assert_downloaded_a_real_file(
                                    req, downloaded_size,
                                    response.headers.get("Content-Type") or "",
                                )

                                # Rename the .part file to the final file name
                                req.save_path = await finish_part(req.save_path)
                                await db_async.commit(db)  # Commit the file path change immediately

                                # Completion handling
                                print(f"[LOG] 다운로드 완료 처리 시작: {req.id}")
                                req.status = StatusEnum.done
                                req.downloaded_size = downloaded_size
                                req.finished_at = datetime.datetime.now()
                                _clear_failure_metadata(req)
                                print(f"[LOG] 상태를 done으로 변경 완료")

                                await db_async.commit(db)
                                download_success = True
                                break  # Exit the retry loop on success

                except Exception as download_error:
                    print(f"[ERROR] 다운로드 실패 ({retry_count + 1}): {download_error}")

                    if classify_error("다운로드", str(download_error)).kind != KIND_TRANSIENT:
                        raise

                    # Both 404/410 signal link expiry or session loss - attempt re-parsing
                    err_text = str(download_error)
                    expired = (
                        "404" in err_text or "410" in err_text
                        or "Gone" in err_text or "Not Found" in err_text
                    )
                    if expired:
                        # A missing file response is not authority to re-issue
                        # another download session immediately.
                        raise download_error

                    if req.use_proxy and proxy_addr:
                        # Record the failed proxy and increment the failure count
                        await proxy_manager.mark_proxy_failed(db, proxy_addr)
                        failed_count += 1
                        retry_count += 1
                        print(f"[LOG] 다음 프록시로 재시도... ({retry_count}/{MAX_DOWNLOAD_RETRIES})")

                        # Throttle SSE frequency (every 50, or every 10 seconds)
                        if self.should_send_sse(req.id, retry_count):
                            total_failed_count = await proxy_manager.get_total_failed_count(db)
                            await sse_manager.broadcast_message("proxy_trying", {
                                "id": req.id,
                                "proxy": proxy_addr,
                                "step": "다운로드 실패",
                                "current": retry_count,
                                "total": total_proxies,
                                "failed": total_failed_count
                            })
                            print(f"[LOG] SSE 다운로드실패 전송: {retry_count}/{total_proxies} (실패: {total_failed_count})")
                        else:
                            total_failed_count = await proxy_manager.get_total_failed_count(db)
                            print(f"[LOG] SSE 다운로드실패 스킵: {retry_count}/{total_proxies} (실패: {total_failed_count})")

                        # Check the max retry count
                        if retry_count >= MAX_DOWNLOAD_RETRIES:
                            print(f"[ERROR] 최대 다운로드 재시도 횟수({MAX_DOWNLOAD_RETRIES}) 초과")
                            break

                        continue
                    else:
                        # Non-proxy (local) download: retry in-place for transient
                        # blips up to MAX_DOWNLOAD_RETRIES_LOCAL instead of failing
                        # on the first error (the loop is already bounded for this).
                        retry_count += 1
                        if retry_count >= MAX_DOWNLOAD_RETRIES:
                            raise download_error
                        print(f"[LOG] 로컬 다운로드 재시도... ({retry_count}/{MAX_DOWNLOAD_RETRIES})")
                        continue

            if not download_success:
                if req.use_proxy:
                    if retry_count >= MAX_DOWNLOAD_RETRIES:
                        raise Exception(f"다운로드 실패 - 최대 재시도 횟수({MAX_DOWNLOAD_RETRIES}) 초과")
                    else:
                        raise Exception("다운로드 실패 - 사용 가능한 프록시가 없음")
                else:
                    raise Exception("다운로드 실패")

            await self.send_download_update(req.id, {
                "status": "done",
                "progress": 100,
                "message": f"다운로드 완료! 저장 위치: {req.save_path}"
            })
            print(f"[LOG] SSE 완료 메시지 전송 완료")

            # Telegram success notification
            print(f"[DEBUG] 텔레그램 성공 알림 전송 시작 (경로2): {req.file_name}")
            try:
                # Compute the processing time
                processing_time = None
                if req.started_at and req.finished_at:
                    time_diff = req.finished_at - req.started_at
                    hours, remainder = divmod(int(time_diff.total_seconds()), 3600)
                    minutes, seconds = divmod(remainder, 60)
                    processing_time = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

                download_mode = "proxy" if req.use_proxy else "local"
                send_telegram_notification(req.file_name, "success", language="ko",
                                         file_size_str=req.file_size, save_path=req.save_path,
                                         requested_time=processing_time, download_mode=download_mode)
            except Exception as telegram_error:
                print(f"[WARNING] 텔레그램 성공 알림 실패: {telegram_error}")

            print(f"[LOG] 다운로드 완료 처리 전체 완료: {req.save_path}")

            # Cooldown to avoid back-to-back 1fichier requests
            if "1fichier" in req.url.lower():
                print(f"[LOG] 1fichier 다운로드 완료 - 5초 쿨다운 시작")
                await asyncio.sleep(5)
                print(f"[LOG] 1fichier 쿨다운 완료")

        except Exception as e:
            print(f"[ERROR] 파일 다운로드 실패: {e}")
            await db_async.refresh(db, req)
            if cancel_signal.is_cancelled(getattr(req, "id", None)) or getattr(req, "status", None) == StatusEnum.stopped:
                req.status = StatusEnum.stopped
                req.next_retry_at = None
                await db_async.commit(db)
                return
            if await self._fall_back_to_next_mirror(req, db, e):
                return
            verdict = apply_failure_to_request(req, "다운로드", str(e))
            user_message = verdict.user_message
            req.status = _status_after_failure(verdict)
            req.finished_at = datetime.datetime.now()
            await db_async.commit(db)

            await self.send_download_update(req.id, {
                "status": "failed",
                "message": user_message,
                "stage": "다운로드",
                "raw_error": str(e),
                "failure_kind": verdict.kind,
                "next_retry_at": verdict.next_retry_at.isoformat() if verdict.next_retry_at else None,
                "attempt_count": verdict.attempt_count,
            })

            # Telegram failure notification
            try:
                # Compute the processing time (even on failure)
                processing_time = None
                if req.started_at and req.finished_at:
                    time_diff = req.finished_at - req.started_at
                    hours, remainder = divmod(int(time_diff.total_seconds()), 3600)
                    minutes, seconds = divmod(remainder, 60)
                    processing_time = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

                print(f"[DEBUG] 텔레그램 실패 알림 전송 시작: {req.file_name}")
                send_telegram_notification(
                    req.file_name, "failed", error=user_message, language="ko",
                    file_size_str=req.file_size, requested_time=processing_time,
                    download_mode="proxy" if req.use_proxy else "local",
                    attempted_url=download_url or req.url,
                    attempt_count=verdict.attempt_count, failure_kind=verdict.kind,
                )
            except Exception as telegram_error:
                print(f"[WARNING] 텔레그램 실패 알림 실패: {telegram_error}")

        finally:
            # Force a status check and log
            try:
                await db_async.refresh(db, req)
                print(f"[LOG] 최종 상태 확인: ID={req.id}, 상태={req.status}, 완료시간={req.finished_at}")
            except Exception as final_error:
                print(f"[ERROR] 최종 상태 확인 실패: {final_error}")

    async def _perform_local_download_async(self, req: DownloadRequest, db: Session):
        """Perform a local download"""
        try:
            print(f"[DEBUG] 로컬 다운로드 시작: {req.id}")

            # Extract the file name (if not yet extracted)
            if not req.file_name:
                await self._extract_filename_from_url(req, db)

            # Perform the actual file download. The direct path resumes a dropped
            # transfer in place; only a proxied one needs the proxy loop.
            if req.use_proxy:
                await self._perform_file_download_async(req, db)
            else:
                await self._download_file_directly(req, db, req.url)

        except Exception as e:
            print(f"[ERROR] 로컬 다운로드 실패: {e}")
            await db_async.refresh(db, req)
            if cancel_signal.is_cancelled(getattr(req, "id", None)) or getattr(req, "status", None) == StatusEnum.stopped:
                req.status = StatusEnum.stopped
                req.next_retry_at = None
                await db_async.commit(db)
                return
            if await self._fall_back_to_next_mirror(req, db, e):
                return
            if not getattr(e, "_failure_already_recorded", False):
                verdict = apply_failure_to_request(req, "다운로드", str(e))
                req.status = _status_after_failure(verdict)
                req.finished_at = datetime.datetime.now()
                await db_async.commit(db)

                await self.send_download_update(req.id, {
                    "status": "failed",
                    "message": verdict.user_message,
                    "stage": "다운로드",
                    "raw_error": str(e),
                    "failure_kind": verdict.kind,
                    "next_retry_at": verdict.next_retry_at.isoformat() if verdict.next_retry_at else None,
                    "attempt_count": verdict.attempt_count,
                })
                try:
                    setattr(e, "_failure_already_recorded", True)
                except Exception:
                    pass
            raise e

    async def _split_into_rows(self, req: DownloadRequest, db: Session, files: List[Dict[str, str]]) -> None:
        """One row per file of a multi-file link: ``req`` takes the first file without a row.

        Adding the same link again therefore registers only what is missing.
        """
        urls = [item["url"] for item in files]
        existing = await db_async.all_rows(db.query(DownloadRequest).filter(
            DownloadRequest.url.in_(urls), DownloadRequest.id != req.id,
        ))
        known = {row.url for row in existing}
        fresh = [item for item in files if item["url"] not in known]
        if not fresh:
            raise HosterParseError("TeraBox 공유의 파일은 이미 모두 목록에 있습니다")
        first, *others = fresh
        req.url = req.original_url = first["url"]
        req.file_name = first.get("name") or derive_display_name(first["url"])
        req.file_size = first.get("size")
        req.total_size = _size_text_to_bytes(first.get("size"))
        # A mirror stood for the whole link, not for this one file.
        req.mirror_urls = None
        for item in others:
            db.add(DownloadRequest(
                url=item["url"],
                original_url=item["url"],
                password=req.password,
                use_proxy=req.use_proxy,
                proxy_pinned=req.proxy_pinned,
                status=StatusEnum.pending,
                file_name=item.get("name") or derive_display_name(item["url"]),
                file_size=item.get("size"),
                total_size=_size_text_to_bytes(item.get("size")),
            ))
        await db_async.commit(db)
        print(f"[LOG] 공유 링크를 파일별로 나눕니다: id={req.id}, 전체 {len(files)}개, 새 줄 {len(others)}개")
        await sse_manager.broadcast_message("force_refresh", {})
        asyncio.create_task(self._delayed_start_next_pending())

    async def _download_special_hoster_async(self, req: DownloadRequest, db: Session):
        """Resolve a file hosting page (MegaUp/DataNodes, etc.) to a final link, then download."""
        print(f"[DEBUG] 특수 호스팅 파싱 시작: {req.id} - {req.url}")
        download_started = False
        await self.send_download_update(req.id, {
            "status": "parsing",
            "progress": 0,
            "message": "호스팅 페이지 파싱 중..."
        })
        req.status = StatusEnum.parsing
        await db_async.commit(db)

        try:
            if not req.use_proxy:
                try:
                    parse_result = await self._run_special_parser(
                        req.url, lambda: parse_special_hoster_sync(req.url, req.password),
                    )
                except asyncio.TimeoutError:
                    # The row fails promptly; the resolver slot stays held until
                    # the actual executor work finishes.
                    minutes = SPECIAL_HOSTER_PARSE_TIMEOUT_SEC // 60
                    raise Exception(
                        f"호스팅 페이지 파싱 시간 초과 ({minutes}분). "
                        "FlareSolverr 미응답 또는 호스트 차단 가능."
                    )
            else:
                # Proxy mode: route the parse request through user proxies and
                # retry across proxies on failure (download step stays direct).
                total_proxy_list = await proxy_manager.get_user_proxy_list(db)
                total_proxies = len(total_proxy_list) if total_proxy_list else 0
                MAX_RETRIES = min(total_proxies, 1)

                retry_count = 0
                parse_result = None
                while parse_result is None and retry_count < MAX_RETRIES:
                    # Check the download-stopped state
                    await db_async.refresh(db, req)
                    if req.status == StatusEnum.stopped:
                        print(f"[LOG] 다운로드 정지됨, 파싱 중단: {req.id}")
                        return

                    proxy_addr = await proxy_manager.get_next_available_proxy(db, req.id)
                    if not proxy_addr:
                        raise Exception("모든 프록시 시도 실패")
                    proxies = _build_proxy_dict(proxy_addr)

                    # Throttle SSE frequency (every 50, or every 10 seconds)
                    if self.should_send_sse(req.id, retry_count + 1):
                        total_failed_count = await proxy_manager.get_total_failed_count(db)
                        await sse_manager.broadcast_message("proxy_trying", {
                            "id": req.id,
                            "proxy": proxy_addr,
                            "step": "파싱",
                            "current": retry_count + 1,
                            "total": total_proxies,
                            "failed": total_failed_count,
                        })
                        print(f"[LOG] SSE 파싱시도 전송: {retry_count + 1}/{total_proxies}")

                    try:
                        parse_result = await self._run_special_parser(
                            req.url,
                            lambda p=proxies: parse_special_hoster_sync(
                                req.url, req.password, proxies=p
                            ),
                        )
                        if parse_result:
                            break
                    except asyncio.TimeoutError:
                        # asyncio.wait_for cannot stop the running executor
                        # thread. A second proxy here would start another parse
                        # while the first browser/request may still be active.
                        raise Exception("호스팅 페이지 파싱 시간 초과 (기존 파서 종료 대기)")
                    except Exception as e:
                        print(f"[LOG] 프록시 파싱 실패 {proxy_addr}: {e}")
                        if not _retry_special_parse_on_next_proxy(str(e)):
                            raise
                        await proxy_manager.mark_proxy_failed(db, proxy_addr)
                        retry_count += 1
                        if retry_count >= MAX_RETRIES:
                            raise
                        continue

                if not parse_result:
                    raise Exception(
                        f"프록시 파싱 실패 - 최대 재시도({MAX_RETRIES}) 초과"
                    )

            if parse_result.get("split_into"):
                await self._split_into_rows(req, db, parse_result["split_into"])
                # Now one file's row: its failures and its link are its own.
                await self._download_special_hoster_async(req, db)
                return

            file_info = parse_result.get("file_info") or {}
            _apply_hoster_file_info(req, file_info)

            if not req.original_url:
                req.original_url = req.url
            await db_async.commit(db)

            await sse_manager.broadcast_message("filename_update", {
                "id": req.id,
                "filename": req.file_name,
                "file_size": req.file_size
            })

            download_url = parse_result.get("download_link")
            if not download_url:
                raise Exception("호스팅 파싱 결과에서 다운로드 링크를 찾을 수 없음")

            req.status = StatusEnum.downloading
            await self.send_download_update(req.id, {
                "status": "downloading",
                "progress": 0,
                "message": "다운로드 중..."
            })
            await db_async.commit(db)

            if not req.save_path:
                filename_to_use = req.file_name or f"download_{req.id}"
                req.save_path = generate_file_path(filename_to_use, is_temporary=True, owner=req.id)
                await db_async.commit(db)

            download_started = True
            await self._download_file_directly(
                req,
                db,
                download_url,
                cookies=parse_result.get("cookies") or {},
                user_agent=parse_result.get("user_agent"),
                referer=parse_result.get("referer") or req.url,
                parse_url=req.url,
                # A failed file request must not immediately issue another
                # host token or reconnect to a refusing storage node.
                max_reparse=0,
            )
        except Exception as e:
            print(f"[ERROR] 특수 호스팅 처리 실패: {e}")
            await db_async.refresh(db, req)
            if cancel_signal.is_cancelled(getattr(req, "id", None)) or getattr(req, "status", None) == StatusEnum.stopped:
                req.status = StatusEnum.stopped
                req.next_retry_at = None
                await db_async.commit(db)
                return
            if await self._fall_back_to_next_mirror(req, db, e):
                return
            if getattr(e, "_failure_already_recorded", False):
                return
            metadata_changed = _apply_hoster_file_info(req, getattr(e, "file_info", None))
            stage = "다운로드" if download_started else "파싱"
            verdict = apply_failure_to_request(req, stage, str(e))
            req.status = _status_after_failure(verdict)
            req.finished_at = datetime.datetime.now()
            await db_async.commit(db)
            if metadata_changed:
                await sse_manager.broadcast_message("filename_update", {
                    "id": req.id, "filename": req.file_name, "file_size": req.file_size,
                })
            await self.send_download_update(req.id, {
                "status": "failed",
                "filename": req.file_name,
                "file_size": req.file_size,
                "total_size": req.total_size or 0,
                "message": verdict.user_message,
                "stage": stage,
                "raw_error": str(e),
                "failure_kind": verdict.kind,
                "next_retry_at": verdict.next_retry_at.isoformat() if verdict.next_retry_at else None,
                "attempt_count": verdict.attempt_count,
            })

    async def _fall_back_to_next_mirror(self, req: DownloadRequest, db: Session, error) -> bool:
        """Send a failed MultiUp mirror back to MultiUp for the next mirror.

        MultiUp lists the same file on several hosts, but the row kept only the
        mirror it picked first. On 2026-10-13 thirteen files failed as "not
        found" on Gofile, which had expired them, while MultiUp still listed
        each one on other hosts. True when the row was queued again.
        """
        source = getattr(req, "original_url", None) or ""
        if not _is_multiup_url(source) or req.url == source:
            return False
        tried = self._mirrors_tried.get(req.id, frozenset()) | {
            canonical_host(urlparse(req.url).hostname)
        }
        self._mirrors_tried[req.id] = tried
        print(f"[LOG] MultiUp 미러 실패, 다음 미러로: id={req.id} 시도함={sorted(tried)} ({error})")
        req.url = source
        req.status = StatusEnum.pending
        req.error = f"MultiUp 미러({', '.join(sorted(tried))}) 실패, 다른 미러로 다시 시도합니다"
        req.failure_kind = None
        req.finished_at = None
        req.next_retry_at = datetime.datetime.now() + datetime.timedelta(seconds=MIRROR_FALLBACK_DELAY_SEC)
        await db_async.commit(db)
        await self.send_download_update(req.id, {"status": "pending", "message": req.error})
        return True

    async def _download_mega_async(self, req: DownloadRequest, db: Session):
        """Resolve a MEGA public link and stream-decrypt it to disk.

        MEGA content is client-side encrypted, so it gets its own path: parse the
        link, fetch the temp URL/size/name from MEGA's API, then AES-CTR decrypt
        while streaming. The temp URL expires, so this always re-resolves (never
        skips parsing on restart).
        """
        print(f"[DEBUG] MEGA 다운로드 시작: {req.id} - {req.url}")
        await self.send_download_update(req.id, {
            "status": "parsing", "progress": 0, "message": "MEGA 링크 분석 중..."
        })
        req.status = StatusEnum.parsing
        await db_async.commit(db)

        try:
            file_id, key = parse_mega_url(req.url)
            async with aiohttp.ClientSession() as session:
                info = await fetch_mega_file_info(session, file_id, key)

                # MEGA's decrypted attributes are the authoritative name — apply
                # unconditionally. (The URL alone only yields a host/id
                # placeholder, e.g. "mega.nz", which can carry a '.' and would
                # otherwise be mistaken for an already-resolved name.)
                req.file_name = info.name
                req.total_size = info.size
                req.file_size = _format_bytes(info.size)
                if not req.original_url:
                    req.original_url = req.url
                if not req.save_path:
                    req.save_path = generate_file_path(
                        info.name or f"download_{req.id}", is_temporary=True, owner=req.id
                    )
                ensure_own_part(req)
                assert_room_for(req.save_path, info.size)
                if not req.started_at:
                    req.started_at = datetime.datetime.now()
                req.status = StatusEnum.downloading
                await db_async.commit(db)

                await sse_manager.broadcast_message("filename_update", {
                    "id": req.id, "filename": req.file_name, "file_size": req.file_size
                })
                await self.send_download_update(req.id, {
                    "status": "downloading", "progress": 0, "message": "MEGA 다운로드 중..."
                })

                # Throttled progress: keep downloaded_size live, push SSE ~1/s.
                last_sse = [0.0]

                def progress_cb(downloaded: int, total: int):
                    req.downloaded_size = downloaded
                    now = time.time()
                    if now - last_sse[0] >= 1.0 or downloaded >= total:
                        last_sse[0] = now
                        pct = round(downloaded / total * 100, 1) if total else 0
                        asyncio.create_task(self.send_download_update(
                            req.id, {"status": "downloading", "progress": pct}
                        ))

                written = await download_mega_file(
                    session, info, req.save_path,
                    progress_cb=progress_cb,
                    is_cancelled=lambda: cancel_signal.is_cancelled(req.id),
                )

            # Rename .part → final name
            req.save_path = await finish_part(req.save_path)

            req.status = StatusEnum.done
            req.downloaded_size = written
            req.finished_at = datetime.datetime.now()
            _clear_failure_metadata(req)
            await db_async.commit(db)
            await self.send_download_update(req.id, {
                "status": "done", "progress": 100, "message": "다운로드 완료"
            })
            try:
                send_telegram_notification(
                    req.file_name, "success", language="ko",
                    file_size_str=req.file_size, save_path=req.save_path,
                    download_mode="local",
                )
            except Exception as telegram_error:
                print(f"[WARNING] 텔레그램 성공 알림 실패: {telegram_error}")

        except asyncio.CancelledError:
            # stop_download_async owns the 'stopped' status; just unwind.
            raise
        except Exception as e:
            print(f"[ERROR] MEGA 처리 실패: {e}")
            message = mega_error_message(e) if isinstance(e, MegaApiError) else str(e)
            verdict = apply_failure_to_request(req, "MEGA", message)
            req.status = _status_after_failure(verdict)
            req.finished_at = datetime.datetime.now()
            await db_async.commit(db)
            await self.send_download_update(req.id, {
                "status": "failed",
                "message": verdict.user_message,
                "stage": "MEGA",
                "raw_error": str(e),
                "failure_kind": verdict.kind,
                "next_retry_at": verdict.next_retry_at.isoformat() if verdict.next_retry_at else None,
                "attempt_count": verdict.attempt_count,
            })

    async def stop_download_async(self, req_id: int, db: Session) -> bool:
        """Stop an async download"""
        try:
            print(f"[DEBUG] 다운로드 중지 시작 - ID: {req_id}")

            # 0. Set the cancel signal immediately — the 1fichier countdown/wait
            #    loop wakes up without DB polling.
            cancel_signal.signal_cancel(req_id)

            # 1. Cancel the running task immediately
            task_cancelled = False
            if req_id in self.download_tasks:
                try:
                    task = self.download_tasks[req_id]
                    task.cancel()
                    print(f"[DEBUG] 태스크 취소 요청 완료: {req_id}")

                    # Fast cancellation with a short timeout
                    try:
                        await asyncio.wait_for(task, timeout=TASK_CANCEL_TIMEOUT_SEC)
                    except (asyncio.CancelledError, asyncio.TimeoutError):
                        pass

                    # Remove the task immediately
                    del self.download_tasks[req_id]
                    task_cancelled = True
                    print(f"[DEBUG] 태스크 정리 완료: {req_id}")
                except Exception as e:
                    print(f"[ERROR] 태스크 취소 실패: {e}")

            # 2. Update the status in the DB
            try:
                req = await db_async.first(db.query(DownloadRequest).filter(DownloadRequest.id == req_id))
                if req:
                    req.status = StatusEnum.stopped
                    req.progress = 0
                    req.message = "다운로드가 중지되었습니다."
                    # 정지는 자동 재시도까지 멈추는 것이다. 이 값이 남아 있으면
                    # 화면에 "재시도 대기 (3:06)" 카운트다운이 계속 돌아, 방금
                    # 세운 항목이 곧 다시 출발할 것처럼 보인다.
                    req.next_retry_at = None
                    await db_async.commit(db)
                    print(f"[DEBUG] DB 상태 업데이트 완료: {req_id}")
                else:
                    print(f"[WARNING] DB에서 다운로드 요청을 찾을 수 없음: {req_id}")
            except Exception as e:
                print(f"[ERROR] DB 업데이트 실패: {e}")

            # 3. Send the SSE update
            try:
                await self.send_download_update(req_id, {
                    "status": "stopped",
                    "progress": 0,
                    "message": "다운로드가 중지되었습니다."
                })
                print(f"[DEBUG] SSE 업데이트 전송 완료: {req_id}")
            except Exception as e:
                print(f"[ERROR] SSE 전송 실패: {e}")

            print(f"[DEBUG] 다운로드 중지 완료 - ID: {req_id}")
            return True

        except Exception as e:
            print(f"[ERROR] 다운로드 중지 실패 - ID: {req_id}, 에러: {e}")
            traceback.print_exc()
            return False

    async def _extract_filename_from_url(self, req: DownloadRequest, db: Session):
        """Extract the file name from the URL"""
        try:
            print(f"[LOG] URL에서 파일명 추출 시도: {req.url}")

            parsed_url = urlparse(req.url)
            path = unquote(parsed_url.path)

            # Opendrive special handling
            if "opendrive.com" in req.url.lower():
                # URL pattern: https://www.opendrive.com/d/ODlfMzkzMTYwMTlf/Hollow%20Knight%20Silksong_U%201.0.28497%20%28Kor%29.nsp
                # The file name is included in the URL path
                path_parts = path.split('/')
                if len(path_parts) >= 3:
                    filename = unquote(path_parts[-1])  # The last part is the file name
                    if filename and '.' in filename:
                        req.file_name = filename
                        print(f"[LOG] Opendrive 파일명 추출: {filename}")
                        await db_async.commit(db)

                        # Reset the save path with the new file name
                        req.save_path = generate_file_path(req.file_name, is_temporary=True, owner=req.id)
                        print(f"[LOG] Opendrive 저장경로 재설정: {req.save_path}")
                        await db_async.commit(db)

                        # Send the file name update over SSE
                        await sse_manager.broadcast_message("filename_update", {
                            "id": req.id,
                            "filename": req.file_name,
                            "file_size": req.file_size
                        })
                        return

            # Extract the file name from a typical URL
            if path and '/' in path:
                filename = path.split('/')[-1]
                if filename and '.' in filename:
                    req.file_name = filename
                    print(f"[LOG] 일반 URL 파일명 추출: {filename}")

                    # Reset the save path with the new file name
                    req.save_path = generate_file_path(req.file_name, is_temporary=True, owner=req.id)
                    print(f"[LOG] 일반 URL 저장경로 재설정: {req.save_path}")
                    await db_async.commit(db)

                    # Send the file name update over SSE
                    await sse_manager.broadcast_message("filename_update", {
                        "id": req.id,
                        "filename": req.file_name,
                        "file_size": req.file_size
                    })
                    return

            # Read Content-Disposition during the actual GET. A preliminary
            # HEAD consumes a separate request and can use a different session.

            print(f"[WARNING] URL에서 파일명 추출 실패: {req.url}")

        except Exception as e:
            print(f"[ERROR] 파일명 추출 실패: {e}")

    def _task_cleanup(self, req_id: int):
        """Task cleanup"""
        # Clear the cancel signal too, to prevent in-memory leaks.
        cancel_signal.clear(req_id)
        # Drop the live speed reading. A stale one is worse than none: the grid
        # would keep advertising throughput for a download that has stopped.
        live_progress.clear(req_id)
        release_parts(req_id)
        # Idempotent: the stop handler may have already removed the task.
        self.download_tasks.pop(req_id, None)
        # Free this download's proxy-rotation index so the dict can't grow forever.
        proxy_manager.release_download(req_id)
        print(f"[LOG] 다운로드 태스크 정리: {req_id}")

        # Always try to start the next pending download. A slot frees up whether
        # this one completed, failed, or was *stopped* — and the sweep only starts
        # rows still in 'pending' state, so the just-finished/stopped download is
        # never itself restarted here. (Previously a stop returned early and left
        # other queued downloads stranded until an unrelated download finished.)
        asyncio.create_task(self._delayed_start_next_pending())

    async def _delayed_start_next_pending(self):
        """Start a pending download after a delay for the semaphore to release"""
        try:
            # Wait briefly for the semaphore to release (waiting for the async with block to exit)
            await asyncio.sleep(0.5)
            print(f"[DEBUG] 세마포어 해제 대기 완료, 자동 시작 체크")

            # Log the current semaphore state
            fichier_state = {k: v._value for k, v in self._fichier_semaphores.items()} or "미사용"
            print(f"[DEBUG] 현재 세마포어 상태 - 1fichier(출구별): {fichier_state}, 전체: {self.total_download_semaphore._value}")

            await self._start_next_pending_download()
        except Exception as e:
            print(f"[ERROR] 지연된 자동 시작 실패: {e}")

    async def _start_next_pending_download(self):
        """(Re)launch pending downloads that have no live task.

        Each download task queues itself on the correct semaphore (per-site or
        the shared general/1fichier one), so a freed slot is picked up by an
        already-parked task automatically. This sweep only needs to relaunch
        pendings that lost their task (e.g. after a server restart); ones still
        parked on a semaphore are skipped to avoid duplicate tasks. We therefore
        do NOT gate on semaphore values here — that old check used the wrong
        (general) semaphore for per-site hosts and left pendings unstarted."""
        try:
            db = SessionLocal()

            # Query only ordinary semaphore-pending downloads. A row with a
            # next_retry_at value is not waiting for this download slot: it was
            # deliberately scheduled by the failure/host-queue backoff and is
            # owned by DownloadService's retry sweeper. Starting it here used to
            # bypass that deadline every time any task cleaned up, turning a
            # 45-75 second browser-queue delay into a roughly five-second retry
            # loop against DataNodes.
            pending_downloads = await db_async.all_rows(db.query(DownloadRequest).filter(
                DownloadRequest.status == StatusEnum.pending,
                DownloadRequest.next_retry_at.is_(None),
            ).order_by(DownloadRequest.requested_at.asc()))

            if not pending_downloads:
                print("[LOG] 대기중인 다운로드 없음")
                return

            started_count = 0
            for req in pending_downloads:
                # Skip ones already parked on a semaphore (live task present).
                existing = self.download_tasks.get(req.id)
                if existing is not None and not existing.done():
                    continue
                success = await self.start_download_async(req, db)
                if success:
                    started_count += 1
                    print(f"[LOG] 대기 다운로드 자동 시작: {req.id}")

            if started_count > 0:
                print(f"[LOG] 총 {started_count}개 다운로드 자동 시작됨")

        except Exception as e:
            print(f"[ERROR] 자동 다운로드 시작 실패: {e}")
        finally:
            db.close()

    async def auto_start_pending_downloads(self):
        """Auto-start pending downloads (public method)"""
        await self._start_next_pending_download()

    async def get_download_status(self, req_id: int) -> Dict[str, Any]:
        """Query download status"""
        try:
            db = SessionLocal()
            req = await db_async.first(db.query(DownloadRequest).filter(DownloadRequest.id == req_id))

            if not req:
                return {"error": "다운로드 요청을 찾을 수 없음"}

            return {
                "id": req.id,
                "status": req.status.value if req.status else "unknown",
                "progress": round((req.downloaded_size / req.total_size * 100), 1) if req.total_size and req.total_size > 0 else 0,
                "url": req.url,
                "filename": req.file_name,
                "error_message": req.error
            }
        except Exception as e:
            return {"error": f"상태 조회 실패: {e}"}
        finally:
            db.close()

    async def cleanup_all_tasks(self):
        """Clean up all download tasks"""
        self.shutting_down = True
        for req_id, task in list(self.download_tasks.items()):
            try:
                task.cancel()
                await asyncio.wait_for(task, timeout=TASK_CANCEL_TIMEOUT_SEC)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
            finally:
                if req_id in self.download_tasks:
                    del self.download_tasks[req_id]

        print(f"[LOG] 모든 다운로드 태스크 정리 완료")


# Global instance
download_core = DownloadCore()
