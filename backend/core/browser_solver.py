# -*- coding: utf-8 -*-
"""Headful-browser fallback for hosters guarded by an in-page Turnstile widget.

cloudscraper and FlareSolverr both clear Cloudflare's interstitial challenge, but
neither can solve a Cloudflare Turnstile widget embedded *inside* a host's own
download page. This module drives a patched Chromium through that page and hands
back the direct link the browser was about to fetch.

Headless mode does not work: Turnstile silently withholds the token no matter how
long it is polled. The browser therefore runs headful against an X display, which
the container provides through Xvfb.
"""

from __future__ import annotations

import hashlib
import os
import json
from pathlib import Path
import re
import string
import threading
import time

import requests
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable, Dict, Optional
from urllib.parse import parse_qs, unquote, urlparse

from patchright.sync_api import Page, sync_playwright

from core.host_policy import BUZZHEAVIER_DOMAINS, VIKINGFILE_DOMAINS, canonical_host, http_failure_message
from core.hoster_common import HosterParseError, _format_size_bytes, _raise_for_dead_page
from core.config import CONFIG_DIR


__all__ = [
    'BROWSER_FLOW_HOSTS',
    'BROWSER_REQUIRED_HOSTS',
    'BROWSER_UNSUPPORTED_MESSAGE',
    'BrowserFlow',
    'BrowserSolveResult',
    'flow_for_host',
    'is_browser_supported',
    'solve_download_page',
    'resolve_rootz_page',
]


VIEWPORT = {"width": 1280, "height": 1200}
PAGE_LOAD_TIMEOUT_MS = 60_000
CLICK_TIMEOUT_MS = 20_000
POLL_INTERVAL_MS = 1_000

READY_TEXT_TIMEOUT_S = 60
# Popunder ad scripts swallow the first click on the step-1 button, so the click
# is repeated until the captcha step actually appears. 3회 — 이미 열린 페이지
# 안의 클릭이라 호스터로 나가는 요청은 아니지만, 재시도는 어디서든 3회로 맞춘다.
SUBMIT_ATTEMPTS = 3
SUBMIT_SETTLE_MS = 4_000
# How long the step-1 button gets to show up before the flow gives up on it.
SUBMIT_TIMEOUT_S = 20
WIDGET_TIMEOUT_S = 15
TOKEN_TIMEOUT_S = 60
# The countdown button needs more than one press: the first arms the host's timer,
# a later one fires the request that yields the file URL. DataNodes runs that
# timer without showing it: the button reads "Your file is ready" throughout and
# only a press ~30s after the first one sends the request. A fixed count of
# presses ran out when an ad ate a few of them, so the window is in seconds.
ACTION_WINDOW_S = 120
ACTION_ROUND_WAIT_MS = 6_000

# Wall-clock budget for one solve, deliberately under download_core's 300s
# SPECIAL_HOSTER_PARSE_TIMEOUT_SEC. That outer cap runs on asyncio.wait_for, which
# abandons the await but cannot stop this thread — so without a budget of its own a
# slow solve would keep holding _SOLVE_LOCK after its download was already failed,
# and every queued link behind it would stall. The step timeouts below can sum past
# this; the deadline is what actually bounds the run.
SOLVE_BUDGET_SEC = 270
# How briefly a solve waits for its turn before handing the link back to the queue.
# Deliberately tiny: this call runs on the asyncio default executor, which the whole
# app shares, so a thread parked here is a thread the API cannot use. Waiting long
# also buys nothing — KIND_QUEUED reschedules without spending the retry budget, so
# coming back in a minute costs the link nothing and costs the backend nothing.
LOCK_WAIT_SEC = 3
# Starting a browser with less than this remaining only burns the slot: the host's
# own countdown alone is ~15s and the click rounds add ~50s more.
MIN_SOLVE_BUDGET_SEC = 90

# The host hands the file over by navigating the tab at its storage node. Chromium
# turns that into a download event only when the node actually answers; when the
# node is unreachable the navigation dies as a network error and the link — which
# the host DID issue — is lost. So navigations are watched too, and a file-looking
# one on the host's own domain counts as the answer. The app's downloader then
# either fetches it or fails with the node's real reason ("node unreachable"),
# which beats reporting "captcha passed but no link was issued".
_PAGE_EXTENSIONS = frozenset({
    "htm", "html", "php", "asp", "aspx", "jsp", "js", "css", "json", "xml",
})
_FILE_PATH_RE = re.compile(r"\.([A-Za-z0-9]{2,5})$")

TURNSTILE_CONTAINER = ".cf-turnstile"
# The checkbox sits this far in from the widget container's left edge, vertically centred.
CHECKBOX_OFFSET_X = 30
MIN_WIDGET_HEIGHT = 10

# The character set http.cookies accepts in a cookie name; anything else raises
# CookieError when aiohttp builds the jar for the download.
LEGAL_COOKIE_NAME_CHARS = frozenset(
    string.ascii_letters + string.digits + "!#$%&'*+-.^_`|~:"
)

# Captcha solving is gated on two axes.
#
# Per host: one solve at a time for a given site. A site is never hit
# concurrently, so its rate stays near one request per solve (~40-60s, the
# countdown dominates) and it has no reason to serve harder challenges. Two
# different sites do not queue behind each other.
#
# Across hosts: a ceiling on how many browsers exist at once, because each headful
# Chromium costs several hundred MB and parses run on a thread pool
# ("parse_concurrency", default 3) that would otherwise start one per link.
DEFAULT_MAX_CONCURRENT_BROWSERS = 2

_HOST_LOCKS: Dict[str, threading.Lock] = {}
_HOST_LOCKS_GUARD = threading.Lock()
_BROWSER_SLOTS = threading.BoundedSemaphore(DEFAULT_MAX_CONCURRENT_BROWSERS)


# Matched by the error classifier as KIND_QUEUED, which retries on a short delay
# without spending the retry budget a real failure needs.
QUEUE_WAIT_MESSAGE = "같은 사이트의 다른 링크를 처리하는 중이라 대기열에서 시간이 초과되었습니다"

# Classified by error_messages as a terminal, clearly-explained failure rather than
# something the user could fix by retrying.
BROWSER_UNSUPPORTED_MESSAGE = (
    "이 호스터는 브라우저 캡차 우회가 필요하며 Docker 버전에서만 지원됩니다 "
    "(standalone 빌드에는 브라우저가 포함되어 있지 않습니다)"
)


def _host_lock(host: str) -> threading.Lock:
    """The queue for one site, created on first use."""
    host = canonical_host(host)
    with _HOST_LOCKS_GUARD:
        lock = _HOST_LOCKS.get(host)
        if lock is None:
            lock = threading.Lock()
            _HOST_LOCKS[host] = lock
        return lock

TOKEN_JS = (
    "() => {const e = document.querySelector('[name=\"cf-turnstile-response\"]');"
    " return e ? e.value : '';}"
)
USER_AGENT_JS = "() => navigator.userAgent"


@dataclass(frozen=True)
class BrowserFlow:
    """The click path through one host's captcha-guarded download page.

    ready_text       text that marks the page as interactive (host pre-check animation)
    submit_selector  step-1 button that reveals the captcha, retried on popunder theft
    action_selector  the countdown / start button, pressed until the download begins
    """

    ready_text: Optional[str] = None
    submit_selector: Optional[str] = None
    action_selector: str = 'button:has-text("Download"), button:has-text("Start")'
    direct_link_selector: Optional[str] = None
    widget_selector: str = TURNSTILE_CONTAINER
    token_required: bool = True
    follow_issued_redirect: bool = False


@dataclass(frozen=True)
class BrowserSolveResult:
    download_link: str
    cookies: Dict[str, str]
    user_agent: str
    page_html: str = ""
    page_url: str = ""


# The 2026-08 redesign dropped the "File Ready" pre-check banner: step 1 now
# renders its button straight away and merely keeps it disabled until the page is
# interactive. Waiting for text that never appears burnt a minute of the budget,
# so readiness is left to the click's own actionability wait.
DATANODES_FLOW = BrowserFlow(
    submit_selector='button[name="method_free"]',
    action_selector='button:has-text("Free Download"), button:has-text("Start Download")',
)
SEND_NOW_FLOW = BrowserFlow(
    # Send.now's current challenge page does not render a button.  After the
    # Turnstile token is issued it exposes a form submit input named
    # ``download_a``; pressing that POSTs the verification form and only then
    # opens the real file page.  Keep the ordinary selectors too because the
    # next page still uses a Download button/link.
    action_selector=(
        'input[type="submit"][name="download_a"]:visible, '
        'button#downloadbtn:visible'
    ),
)
MIXDROP_FLOW = BrowserFlow(
    # MixDrop runs reCAPTCHA v3 itself after the click and changes this anchor
    # into the final download link after a short countdown.
    action_selector="a.download-btn",
)
MIXDROP_DOMAINS = frozenset({
    "mixdrop.ag",
    "mixdrop.top",
    "mxdrop.top",
    "mxdrop.click",
    "mixdrop.click",
    "mxdrop.to",
    "mixdrop.to",
    "mixdrop.co",
    "mixdrop.sx",
    "mixdrop.vc",
    "mixdrop.ps",
    "mixdrop.my",
    "mixdrop.sn",
})
VIKING_FLOW = BrowserFlow(
    direct_link_selector='a#download-link[href^="http"]',
    widget_selector="#captcha",
    token_required=False,
)
AKIRABOX_FLOW = BrowserFlow(
    direct_link_selector='a#download[href^="http"], a#download-button[href^="http"]',
    # Current Akira renders Turnstile programmatically inside its download
    # card. There is no .cf-turnstile class on the actual widget container.
    widget_selector='#download-button div:has(> input[name="cf-turnstile-response"]), .cf-turnstile',
    follow_issued_redirect=True,
)
AKIRA_STORAGE_SUFFIXES = (".akirabox.xyz", ".akirabox.com")
DEFAULT_FLOW = BrowserFlow()

_FLOWS = {
    "datanodes.to": DATANODES_FLOW,
    "send.now": SEND_NOW_FLOW,
    **{domain: MIXDROP_FLOW for domain in MIXDROP_DOMAINS},
    **{domain: VIKING_FLOW for domain in VIKINGFILE_DOMAINS},
    "akirabox.com": AKIRABOX_FLOW,
    "akirabox.to": AKIRABOX_FLOW,
}

# Hosts that have a browser flow at all. Used to route their parses onto the
# dedicated pool in core.executors, so a minutes-long solve never occupies a
# shared worker.
BROWSER_FLOW_HOSTS = frozenset({
    *_FLOWS,
    "ouo.io",
    "ouo.press",
    "gofile.io",
    "rapidgator.net",
    "terabox.com",
    "teraboxapp.com",
    "terabox.app",
    "1024terabox.com",
    "rootz.so",
    "send.cm",
    "tusfiles.com",
    "tusfiles.net",
    # No browser of ours, but each parse waits on FlareSolverr for up to minutes.
    *BUZZHEAVIER_DOMAINS,
    "filecrypt.cc",
    "filecrypt.co",
    "filecrypt.to",
    "linkcuy.com",
    "momerybox.com",
})

# The subset where the browser is unavoidable: every free download ends at a
# captcha, so a build without one can refuse the link immediately. Send.now is
# deliberately absent — it only shows a captcha sometimes, and FlareSolverr still
# resolves the rest, so gating it up front would break links that do work.
BROWSER_REQUIRED_HOSTS = frozenset({"gofile.io", "datanodes.to", *MIXDROP_DOMAINS, *VIKINGFILE_DOMAINS, "akirabox.com", "akirabox.to", "rootz.so"})


def flow_for_host(host: str) -> BrowserFlow:
    """The flow registered for this host, or a generic click-the-download-button one."""
    normalised = (host or "").lower().removeprefix("www.")
    return _FLOWS.get(normalised, DEFAULT_FLOW)


def _usable_cookies(raw_cookies, url: str) -> Dict[str, str]:
    """Keep only the cookies the file server could plausibly want.

    The page loads popunder ad networks, which drop their own cookies into the
    same browser context. Those are useless to the download and dangerous to
    forward: a name that ``http.cookies`` rejects — an empty one in particular —
    makes aiohttp raise ``Illegal key ''`` the moment the transfer starts. So the
    set is narrowed to the host's own cookies with names that are legal to send.
    """
    host = (urlparse(url).hostname or "").lower()
    usable: Dict[str, str] = {}
    for cookie in raw_cookies:
        name = cookie.get("name") or ""
        domain = (cookie.get("domain") or "").lstrip(".").lower()
        if not name or not domain:
            continue
        if not set(name) <= LEGAL_COOKIE_NAME_CHARS:
            continue
        if host == domain or host.endswith(f".{domain}"):
            usable[name] = cookie.get("value") or ""
    return usable


def _download_page_cookies(raw_cookies, requested_url: str, page_url: str) -> Dict[str, str]:
    """Keep host cookies after a page redirects to another hoster domain.

    AkiraBox redirects its .com file page to .to, then issues a .com signed URL.
    Filtering only against the requested .com URL drops the live .to session.
    """
    cookies = _usable_cookies(raw_cookies, requested_url)
    if page_url and page_url != requested_url:
        cookies.update(_usable_cookies(raw_cookies, page_url))
    return cookies


def _same_site(candidate_host: str, page_host: str) -> bool:
    """Whether both hosts sit under the same two-label domain.

    Storage nodes are subdomains of the host's own domain (``stor03.datanodes.to``),
    while the popunder ad networks are not — which is exactly the line that has to
    be drawn when deciding whether a navigation is the file or an ad.
    """
    def tail(host: str) -> str:
        return ".".join((host or "").lower().split(".")[-2:])

    return bool(candidate_host) and tail(candidate_host) == tail(page_host)


def _is_file_navigation(candidate: str, page_url: str) -> bool:
    """Whether this navigation is the host handing over the file itself.

    Narrow on purpose: a storage node on the host's own domain, under a hostname
    that is not the page's own. The host's site also links file-named pages
    (``datanodes.to/<code>/<name>.rar`` re-renders the download page), and taking
    one of those for the file would hand the downloader an HTML page to save.
    """
    parsed = urlparse(candidate or "")
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    page_host = (urlparse(page_url).hostname or "").lower()
    if host == page_host or not _same_site(host, page_host):
        return False
    match = _FILE_PATH_RE.search((parsed.path or "").rstrip("/"))
    return bool(match) and match.group(1).lower() not in _PAGE_EXTENSIONS


def _guard_hoster_navigation(route, page: Page, source_url: str,
                             captured: Optional[Dict[str, str]] = None) -> None:
    """Keep an external top-level redirect from replacing the download page.

    Some hosts open third-party ads during the free-download clicks. If one
    replaces the main tab, the old flow keeps clicking on that unrelated page
    and eventually reports a fictitious captcha success. Subframes, including
    Turnstile, must still load normally.
    """
    request = route.request
    try:
        main_navigation = request.is_navigation_request() and request.frame == page.main_frame
    except Exception:
        main_navigation = False
    target_host = (urlparse(request.url).hostname or "").lower()
    source_host = (urlparse(source_url).hostname or "").lower()
    current_host = (urlparse(page.url).hostname or "").lower()
    if (getattr(request, 'method', 'GET') == 'POST'
            and captured is not None and _same_site(target_host, source_host)):
        fields = parse_qs(getattr(request, 'post_data', '') or '', keep_blank_values=True)
        if fields.get('op', [''])[0] in {'download1', 'download2'}:
            # Captcha confirmation and file issuance may both use download2,
            # but have different controls. A changed nonce alone does not
            # authorize replaying the same submitted stage.
            controls = tuple(sorted(k for k in fields if k not in {'rand', 'g-recaptcha-response', 'cf-turnstile-response'}))
            fingerprint = (request.url, fields['op'][0], tuple(fields.get('id', [])), controls)
            submitted = captured.setdefault('_submitted_stages', set())
            if fingerprint in submitted:
                captured['error'] = '동일 다운로드 단계 재제출을 중단했습니다'
                route.fulfill(status=204, body='')
                return
            submitted.add(fingerprint)
    if (main_navigation and source_host in MIXDROP_DOMAINS
            and target_host.endswith(".mxcontent.net")
            and urlparse(request.url).path.startswith("/d/")):
        # MixDrop's free button goes straight to its delivery domain. Keep the
        # signed URL before Chromium attempts the large browser download.
        if captured is not None:
            captured.setdefault("url", request.url)
        route.fulfill(status=204, body="")
        return
    allowed_host = (
        _same_site(target_host, source_host)
        or _same_site(target_host, current_host)
        or (source_host in {'akirabox.com', 'www.akirabox.com', 'akirabox.to', 'www.akirabox.to'}
            and target_host in {'akirabox.com', 'www.akirabox.com', 'akirabox.to', 'www.akirabox.to'})
        or (target_host in MIXDROP_DOMAINS and source_host in MIXDROP_DOMAINS)
    )
    if main_navigation and target_host and not allowed_host:
        print(f"[DEBUG] 호스터 외부 페이지 이동 억제: {target_host}")
        # A rejected top-level navigation turns Chromium's original tab into
        # chrome-error://. HTTP 204 cancels the navigation but keeps its page.
        route.fulfill(status=204, body="")
    else:
        route.continue_()


def _capture_download_response(response, page_url: str, captured: Dict[str, str],
                               main_frame=None) -> None:
    """Read the host's final ``download2`` JSON response directly.

    DataNodes' Vue component obtains the storage URL with ``fetch`` and only
    afterwards assigns it to ``document.location``. Watching that later
    navigation alone is lossy: Chromium can reject an unreachable storage node
    before Playwright exposes a useful navigation/download event. The JSON is
    the authoritative hand-off and also carries the host's real error when it
    refuses to mint a link.
    """
    try:
        request = response.request
        headers = {str(k).lower(): str(v) for k, v in request.headers.items()}
        issuance = request.method.upper() == "POST" and headers.get("x-dn-dl") == "1"
        response_host = (urlparse(getattr(response, "url", "") or getattr(request, "url", "")).hostname or "").lower()
        page_host = (urlparse(page_url).hostname or "").lower()
        if response_host and not _same_site(response_host, page_host):
            return
        navigation = (main_frame is not None and request.is_navigation_request()
                      and request.frame == main_frame)
        if (response_host and (issuance or navigation)
                and getattr(response, "status", 200) >= 400):
            captured["http_error"] = http_failure_message(
                response.status, response.status_text,
                {"Retry-After": response.headers.get("retry-after", "")})
            return
        if not issuance:
            return
        status = getattr(response, "status", 200)
        print(f"[DEBUG] 링크 발급 요청 응답: HTTP {status}")
        if 300 <= status < 400:
            # The page fetches with redirect: "manual", so a redirect here ends
            # the click silently on its side too. Name it instead of pressing
            # the button until the budget runs out.
            target = urlparse(response.headers.get("location", "")).path or "?"
            captured["error"] = f"링크 대신 다른 페이지로 돌려보냈습니다 (HTTP {status} → {target})"
            return
        try:
            data = response.json()
        except ValueError:
            captured["error"] = "링크 대신 웹 페이지를 돌려줬습니다 (다운로드 페이지 만료)"
            return
        if not isinstance(data, dict):
            return
        candidate = unquote(str(data.get("url") or ""))
        parsed = urlparse(candidate)
        # The host's signed download2 response can point to a storage domain
        # outside datanodes.to. Unlike arbitrary page navigations, this JSON is
        # the host's own hand-off, so accept its absolute HTTP(S) link.
        page_path = (parsed.path or "").rstrip("/")
        if (parsed.scheme in {"http", "https"} and parsed.hostname
                and not parsed.username and not parsed.password
                and (parsed.hostname.lower() != page_host or page_path not in {"", "/download"})):
            captured.setdefault("url", candidate)
        error = str(data.get("error") or "").strip()
        if error:
            captured["error"] = error[:500]
    except Exception:
        # A non-JSON challenge page is handled by the page flow/retry loop. An
        # event listener must never abort the browser solve itself.
        return


def _proxy_settings(proxies: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """Translate a requests-style proxy mapping into Playwright's proxy option.

    Credentials embedded in the URL (``http://user:pass@host:port``) have to be
    split out, because Chromium ignores userinfo in a --proxy-server value.
    """
    if not proxies:
        return None
    raw = proxies.get("https") or proxies.get("http")
    if not raw:
        return None

    parsed = urlparse(raw)
    if not parsed.hostname:
        return None

    port = f":{parsed.port}" if parsed.port else ""
    settings = {"server": f"{parsed.scheme or 'http'}://{parsed.hostname}{port}"}
    if parsed.username:
        settings["username"] = parsed.username
    if parsed.password:
        settings["password"] = parsed.password
    return settings


@contextmanager
def _queued_browser_slot(host: str, deadline: "Deadline"):
    """Take this site's turn, then one of the shared browser slots.

    Both waits draw on the solve's own budget, and running out of either yields a
    "queued" error rather than a failure: the link goes back to the queue with its
    retry budget intact instead of being spent on standing in line.

    The site queue is taken first so that a link waiting for a busy browser pool
    still holds its site's turn — two links for one site can never overlap.
    """
    site_queue = _host_lock(host)
    if not site_queue.acquire(timeout=min(LOCK_WAIT_SEC, deadline.remaining())):
        raise HosterParseError(QUEUE_WAIT_MESSAGE)
    try:
        if deadline.remaining() < MIN_SOLVE_BUDGET_SEC:
            raise HosterParseError(QUEUE_WAIT_MESSAGE)
        slot_wait = max(1.0, deadline.remaining() - MIN_SOLVE_BUDGET_SEC)
        if not _BROWSER_SLOTS.acquire(timeout=slot_wait):
            raise HosterParseError(QUEUE_WAIT_MESSAGE)
        try:
            yield
        finally:
            _BROWSER_SLOTS.release()
    finally:
        site_queue.release()


def is_browser_supported() -> bool:
    """Whether this build can actually drive a browser.

    Turnstile never issues a token to a headless browser, so a real display is
    required. Only the Docker image provides one (Xvfb) and ships Chromium.
    """
    return bool(os.environ.get("DISPLAY"))


def _require_display() -> None:
    """Refuse anywhere the fallback cannot run, with a reason the user can act on.

    Without this the standalone build would crash deep inside Playwright with a
    missing-executable error, because the import that pulls Playwright in happens
    long before anything checks whether a browser exists.
    """
    if not is_browser_supported():
        raise HosterParseError(BROWSER_UNSUPPORTED_MESSAGE)


class Deadline:
    """A shared wall-clock budget for one solve.

    Every wait in the flow is drawn from the same pot, so a page that is slow in
    several places cannot add its step timeouts together and outlive the run.
    """

    def __init__(self, budget_seconds: float) -> None:
        self._expires_at = time.monotonic() + budget_seconds

    def remaining(self) -> float:
        return max(0.0, self._expires_at - time.monotonic())

    def expired(self) -> bool:
        return self.remaining() <= 0

    def check(self, stage: str) -> None:
        if self.expired():
            raise HosterParseError(
                f"브라우저 캡차 우회 제한시간({SOLVE_BUDGET_SEC}초)을 초과했습니다 (중단 지점: {stage})"
            )

    def budget_ms(self, wanted_ms: int) -> int:
        """``wanted_ms`` clipped to what is left, so no single call outlives the budget."""
        return max(1, int(min(wanted_ms, self.remaining() * 1000)))


def _poll(page: Page, probe: Callable[[], object], seconds: int, deadline: Deadline):
    """Call probe once a second until it returns something truthy or time runs out."""
    for _ in range(seconds):
        if deadline.expired():
            return None
        try:
            value = probe()
        except Exception as exc:
            # The host navigates the tab when issuing a download. A locator
            # attached to the old document can briefly lose its JS context.
            # Retry the probe after navigation instead of failing the item.
            if not _is_navigation_race(exc):
                raise
            value = None
        if value:
            return value
        page.wait_for_timeout(POLL_INTERVAL_MS)
    return None


def _is_navigation_race(exc: Exception) -> bool:
    message = str(exc).lower()
    return "execution context was destroyed" in message and "navigation" in message


def _turnstile_box(page: Page, selector: str = TURNSTILE_CONTAINER) -> Optional[dict]:
    """Bounding box of the Turnstile widget once it has actually been laid out."""
    if not page.locator(selector).count():
        return None
    box = page.locator(selector).first.bounding_box()
    if box and box["height"] > MIN_WIDGET_HEIGHT:
        return box
    return None


def _await_page_ready(page: Page, flow: BrowserFlow, deadline: Deadline) -> None:
    """Wait out the host's pre-check animation; clicking through it is ignored."""
    if not flow.ready_text:
        return
    _poll(page, lambda: page.locator(f"text={flow.ready_text}").count(),
          READY_TEXT_TIMEOUT_S, deadline)
    page.wait_for_timeout(SUBMIT_SETTLE_MS // 2)


def _reach_captcha(page: Page, flow: BrowserFlow, deadline: Deadline) -> Optional[dict]:
    """Advance to the captcha step, re-clicking when a popunder eats the click."""
    if not flow.submit_selector:
        return _poll(page, lambda: _turnstile_box(page, flow.widget_selector), WIDGET_TIMEOUT_S, deadline)

    submit = page.locator(flow.submit_selector).first
    # The step-1 button is rendered by the page's own script, so it is not in the
    # DOM the instant the navigation settles.
    if not _poll(page, lambda: submit.count(), SUBMIT_TIMEOUT_S, deadline):
        return None

    for _ in range(SUBMIT_ATTEMPTS):
        deadline.check("1단계 버튼")
        try:
            present = bool(submit.count())
        except Exception as exc:
            if not _is_navigation_race(exc):
                raise
            page.wait_for_timeout(POLL_INTERVAL_MS)
            continue
        if not present:
            break
        # The button is disabled until the page finishes arming itself, so this
        # click waits for it. A wait that runs out is one lost attempt, not a
        # failed solve — falling out of here with a raw Playwright timeout would
        # reach the user as an unclassifiable error instead of a named one.
        try:
            submit.click(timeout=deadline.budget_ms(CLICK_TIMEOUT_MS))
        except Exception as exc:
            print(f"[DEBUG] 1단계 버튼 클릭 재시도: {type(exc).__name__}")
            continue
        page.wait_for_timeout(SUBMIT_SETTLE_MS)
        box = _poll(page, lambda: _turnstile_box(page, flow.widget_selector), WIDGET_TIMEOUT_S, deadline)
        if box:
            return box
    return None


def _solve_turnstile(page: Page, box: dict, deadline: Deadline) -> str:
    """Tick the Turnstile checkbox and wait for the token to be written back."""
    page.mouse.click(box["x"] + CHECKBOX_OFFSET_X, box["y"] + box["height"] / 2)
    token = _poll(page, lambda: page.evaluate(TOKEN_JS), TOKEN_TIMEOUT_S, deadline)
    if not token:
        deadline.check("Turnstile 토큰 대기")
        raise HosterParseError(
            "Turnstile 캡차를 통과하지 못했습니다 (토큰 미발급)"
        )
    return str(token)


def _drive_to_download(
    page: Page,
    flow: BrowserFlow,
    captured: Dict[str, str],
    deadline: Deadline,
) -> str:
    """Press the action button until the browser starts fetching the file."""
    click_timeouts = 0
    presses = 0
    # The window opens at the first press, so a page that has not rendered its
    # button yet waits on the solve deadline, not on this window.
    press_until: Optional[float] = None
    while press_until is None or time.monotonic() < press_until:
        deadline.check("다운로드 시작 버튼")
        if captured.get("url"):
            return captured["url"]
        if captured.get("http_error"):
            raise HosterParseError(captured["http_error"])
        if captured.get("error"):
            raise HosterParseError(f"다운로드 요청 거부 (자동 재제출 없음): {captured['error']}")
        action = page.locator(flow.action_selector).first
        try:
            present = bool(action.count())
        except Exception as exc:
            if not _is_navigation_race(exc):
                raise
            page.wait_for_timeout(POLL_INTERVAL_MS)
            continue
        if present:
            presses += 1
            if press_until is None:
                press_until = time.monotonic() + ACTION_WINDOW_S
            try:
                label = " ".join(action.inner_text(timeout=1000).split())[:40]
            except Exception:
                label = "?"
            print(f"[DEBUG] 다운로드 버튼 누름 {presses}회: {label}")
            # The button relabels itself through the countdown ("Free Download" →
            # "Ready in 4s" → "Start Download"), and a click landing on the frame
            # that re-renders it times out. That is one lost press, not a failed
            # solve — the next round presses the settled button.
            try:
                action.click(timeout=deadline.budget_ms(CLICK_TIMEOUT_MS))
                click_timeouts = 0
            except Exception as exc:
                print(f"[DEBUG] 다운로드 버튼 클릭 재시도: {type(exc).__name__}")
                click_timeouts += 1
                if click_timeouts >= 3:
                    raise HosterParseError(
                        "다운로드 버튼 처리 후 링크를 받지 못했습니다 (버튼 클릭 3회 연속 시간 초과)"
                    ) from exc
        page.wait_for_timeout(min(ACTION_ROUND_WAIT_MS, deadline.budget_ms(ACTION_ROUND_WAIT_MS)))
        if captured.get("url"):
            return captured["url"]
        if captured.get("http_error"):
            raise HosterParseError(captured["http_error"])
        if captured.get("error"):
            raise HosterParseError(f"다운로드 요청 거부 (자동 재제출 없음): {captured['error']}")
    detail = captured.get("error")
    suffix = f" (호스터 응답: {detail})" if detail else ""
    raise HosterParseError(
        f"다운로드 버튼 처리 후 링크를 받지 못했습니다{suffix}"
    )


def _follow_akira_issued_redirect(page: Page, context, issued: str,
                                proxies=None, deadline=None) -> str:
    """Resolve the issued redirect once, without fetching the storage file.

    Requests does not follow redirects here and reads only response headers.
    Keeping a streaming response prevents a changed endpoint from buffering an
    entire file during parsing. The core receives the unchanged storage URL.
    """
    parsed = urlparse(issued)
    if (parsed.scheme != 'https'
            or parsed.netloc.lower() not in {'akirabox.com', 'www.akirabox.com', 'akirabox.to', 'www.akirabox.to',
                                            'akirabox.com:443', 'akirabox.to:443'}
            or not parsed.path.startswith('/download/')):
        raise HosterParseError('AkiraBox 버튼의 발급 주소 형식을 확인하지 못했습니다')
    timeout = (20, 30)
    if deadline is not None:
        deadline.check('AkiraBox 저장 서버 연결')
        half_budget = max(0.001, deadline.remaining() / 2)
        timeout = (min(20, half_budget), min(30, half_budget))
    with requests.Session() as session:
        # Match the browser route explicitly, including the absence of a proxy.
        session.trust_env = False
        session.proxies.update(proxies or {})
        session.cookies.update(_usable_cookies(context.cookies(), issued))
        headers = {'User-Agent': str(page.evaluate(USER_AGENT_JS)),
                   'Referer': page.url, 'Accept': '*/*', 'Accept-Encoding': 'identity'}
        with session.get(issued, headers=headers, stream=True, allow_redirects=False,
                         timeout=timeout) as response:
            if response.status_code not in {301, 302, 303, 307, 308}:
                raise HosterParseError(f'AkiraBox 발급 주소 HTTP {response.status_code}; 저장 서버 이동 미확인, 자동 반복 없음')
            candidate = response.headers.get('Location', '')
            target = urlparse(candidate)
            # Storage nodes live under .akirabox.xyz (eufb) and, for other
            # regions, under Akira's own domain (eeur1.akirabox.com).
            if (target.scheme != 'https' or not (target.hostname or '').endswith(AKIRA_STORAGE_SUFFIXES)
                    or target.username or target.password
                    or target.netloc.lower() != target.hostname.lower()):
                raise HosterParseError('AkiraBox 다운로드가 확인되지 않은 저장 서버로 이동했습니다')
            return candidate


def solve_download_page(
    url: str,
    flow: BrowserFlow,
    proxies: Optional[Dict[str, str]] = None,
) -> BrowserSolveResult:
    """Walk a Turnstile-guarded download page and return the direct file link.

    The link is read from the download the browser itself kicks off, which is the
    only place the host exposes it — the page never renders it as an anchor.

    ``proxies`` routes the browser through the same proxy the rest of the parse
    uses, so the captcha is solved from the address that will fetch the file.

    Solves queue per site and are bounded by ``SOLVE_BUDGET_SEC``; see
    ``_host_lock`` and ``_BROWSER_SLOTS``.
    """
    _require_display()
    deadline = Deadline(SOLVE_BUDGET_SEC)
    proxy = _proxy_settings(proxies)
    captured: Dict[str, str] = {}

    def on_download(download) -> None:
        captured.setdefault("url", download.url)
        # Only the URL is wanted; the real transfer is done by the app's downloader.
        download.cancel()

    def on_request(request) -> None:
        if request.is_navigation_request() and _is_file_navigation(request.url, page.url or url):
            captured.setdefault("url", request.url)

    def on_response(response) -> None:
        _capture_download_response(response, url, captured, page.main_frame)

    host = (urlparse(url).hostname or "").lower()
    with _queued_browser_slot(host, deadline):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False)
            page = None
            try:
                context = browser.new_context(
                    viewport=VIEWPORT,
                    accept_downloads=True,
                    proxy=proxy,
                )
                page = context.new_page()
                page.route(
                    "**/*",
                    lambda route: _guard_hoster_navigation(route, page, url, captured),
                )
                page.on("download", on_download)
                page.on("request", on_request)
                page.on("response", on_response)

                initial_response = page.goto(
                    url,
                    wait_until="networkidle",
                    timeout=deadline.budget_ms(PAGE_LOAD_TIMEOUT_MS),
                )
                if captured.get("http_error"):
                    raise HosterParseError(captured["http_error"])
                _await_page_ready(page, flow, deadline)
                _raise_for_dead_page(host, page.content(), initial_response.status if initial_response else 200)

                def direct_link() -> Optional[str]:
                    if not flow.direct_link_selector:
                        return None
                    anchor = page.locator(flow.direct_link_selector).first
                    return anchor.get_attribute("href") if anchor.count() else None

                link = direct_link()
                if link:
                    if flow.follow_issued_redirect:
                        link = _follow_akira_issued_redirect(page, context, link, proxies, deadline)
                        return BrowserSolveResult(link, _usable_cookies(context.cookies(), link), str(page.evaluate(USER_AGENT_JS)), page.content(), page.url)
                    return BrowserSolveResult(link, _download_page_cookies(context.cookies(), url, page.url), str(page.evaluate(USER_AGENT_JS)), page.content(), page.url)

                box = _reach_captcha(page, flow, deadline)
                if box:
                    if flow.token_required:
                        _solve_turnstile(page, box, deadline)
                    else:
                        page.mouse.click(box["x"] + CHECKBOX_OFFSET_X, box["y"] + box["height"] / 2)

                if flow.direct_link_selector:
                    link = _poll(page, direct_link, TOKEN_TIMEOUT_S, deadline)
                    if not link:
                        raise HosterParseError("다운로드 주소가 발급되지 않았습니다 (캡차 또는 호스트 제한)")
                    if flow.follow_issued_redirect:
                        link = _follow_akira_issued_redirect(page, context, link, proxies, deadline)
                        return BrowserSolveResult(link, _usable_cookies(context.cookies(), link), str(page.evaluate(USER_AGENT_JS)), page.content(), page.url)
                    return BrowserSolveResult(link, _download_page_cookies(context.cookies(), url, page.url), str(page.evaluate(USER_AGENT_JS)), page.content(), page.url)

                link = _drive_to_download(page, flow, captured, deadline)
                cookies = _download_page_cookies(context.cookies(), url, page.url)
                user_agent = str(page.evaluate(USER_AGENT_JS))
                return BrowserSolveResult(
                    download_link=link,
                    cookies=cookies,
                    user_agent=user_agent,
                    page_html=page.content(),
                    page_url=page.url,
                )
            except Exception as original:
                exc = (HosterParseError(captured["http_error"]) if captured.get("http_error")
                       else original if isinstance(original, HosterParseError) else HosterParseError(str(original)))
                if page is not None:
                    try:
                        exc.page_html = page.content()
                    except Exception:
                        pass
                raise exc
            finally:
                if page is not None:
                    try:
                        key = hashlib.sha256(url.encode()).hexdigest()[:16]
                        path = CONFIG_DIR / f'host_browser_{key}.html'
                        path.write_text(page.content()); path.chmod(0o600)
                        page.screenshot(path=str(CONFIG_DIR / f'host_browser_{key}.png'), timeout=3000)
                        context.storage_state(path=str(CONFIG_DIR / f'host_browser_{key}_session-private.json'))
                        meta = CONFIG_DIR / f'host_browser_{key}_context-private.json'
                        meta.write_text(json.dumps({'url':page.url,'user_agent':page.evaluate(USER_AGENT_JS)})); meta.chmod(0o600)
                    except Exception:
                        pass
                browser.close()


def resolve_rootz_page(url: str, proxies: Optional[Dict[str, str]] = None) -> tuple[str, Dict[str, object], str]:
    """Reuse Rootz's page-load metadata and resolve its proxy endpoint.

    The page itself calls download-by-short during hydration. A second fetch
    from our parser is refused with 403 even when the first response correctly
    says the file was deleted. Capture that first response instead of asking
    the host twice for the same metadata.
    """
    _require_display()
    parsed = urlparse(url)
    short_id = parsed.path.rstrip("/").rsplit("/", 1)[-1]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", short_id):
        raise HosterParseError("Rootz 링크 형식이 올바르지 않습니다")
    deadline = Deadline(SOLVE_BUDGET_SEC)
    with _queued_browser_slot("rootz.so", deadline):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False)
            try:
                context = browser.new_context(viewport=VIEWPORT, proxy=_proxy_settings(proxies))
                page = context.new_page()
                metadata: Dict[str, object] = {}

                def capture_metadata(response) -> None:
                    if metadata:
                        return
                    parsed_response = urlparse(response.url)
                    if (parsed_response.path != "/api/files/download-by-short"
                            or parse_qs(parsed_response.query).get("shortId") != [short_id]):
                        return
                    try:
                        metadata["status"] = response.status
                        metadata["body"] = response.json()
                        body = metadata["body"]
                        data = body.get("data") if isinstance(body, dict) else None
                        # Preserve enough evidence to audit an unavailable
                        # signal without another request; omit signed URLs and
                        # cookies. A captured response must match this short ID.
                        evidence = {
                            "source_short_id": short_id, "http_status": response.status,
                            "response_url": response.url, "api_success": body.get("success") if isinstance(body, dict) else None,
                            "api_error": body.get("error") if isinstance(body, dict) else None,
                            "file": {key: data.get(key) for key in ("id", "_id", "fileId", "status", "fileName", "size", "downloadAllowed") if key in data} if isinstance(data, dict) else None,
                            "deletion_confirmed": False,
                        }
                        destination = Path(CONFIG_DIR) / f"rootz_{short_id}_response.json"
                        temporary = destination.with_suffix(".tmp")
                        try:
                            temporary.write_text(json.dumps(evidence, ensure_ascii=False, indent=2))
                            temporary.replace(destination)
                        except OSError:
                            pass  # failure to archive must not invalidate parsed metadata
                    except Exception:
                        metadata["error"] = "파일 정보 응답을 읽지 못했습니다"

                page.on("response", capture_metadata)
                page.goto(url, wait_until="domcontentloaded", timeout=deadline.budget_ms(PAGE_LOAD_TIMEOUT_MS))
                # Hydration normally fires within a second. Give it a bounded
                # wait; a missing response is a real parse failure, not a reason
                # to send another metadata request that can trigger a block.
                until = time.monotonic() + min(10, deadline.remaining())
                while not metadata and time.monotonic() < until:
                    page.wait_for_timeout(250)
                if metadata.get("error"):
                    raise HosterParseError(f"Rootz: {metadata['error']}")
                meta = metadata.get("body")
                if not isinstance(meta, dict) or not meta.get("success") or not isinstance(meta.get("data"), dict):
                    reason = meta.get("error") if isinstance(meta, dict) else None
                    status = metadata.get("status")
                    raise HosterParseError(f"Rootz: {reason or (f'HTTP {status}' if status else '파일 정보 조회 실패')}")
                file = meta["data"]
                file_info = {
                    "name": str(file.get("fileName") or ""),
                    "size": _format_size_bytes(file.get("size") or 0),
                    "size_bytes": file.get("size"),
                }
                if file.get("status") != "active":
                    raise HosterParseError(f"Rootz: 파일이 비활성 상태입니다 ({file.get('status') or 'unknown'})", file_info=file_info)
                if file.get("passwordProtected"):
                    raise HosterParseError("Rootz: 비밀번호가 필요한 파일입니다", file_info=file_info)
                if not file.get("downloadAllowed") or (file.get("cooldownRemaining") or 0) > 0 or (file.get("waitSeconds") or 0) > 0:
                    raise HosterParseError("Rootz: 무료 다운로드 대기 또는 제한 중입니다", file_info=file_info)
                # The site's own button uses its internal fileId, falling back
                # to the short ID only when that field is absent.
                download_id = str(file.get("fileId") or short_id)
                result = page.evaluate("""async (id) => {
                    const controller = new AbortController();
                    const timer = setTimeout(() => controller.abort(), 60000);
                    try {
                        const response = await fetch(`/api/files/proxy-download/${encodeURIComponent(id)}`, {
                            method: 'HEAD', signal: controller.signal
                        });
                        const type = response.headers.get('content-type') || '';
                        if (!response.ok || type.includes('text/html') || type.includes('application/json'))
                            return {error: `다운로드 주소 확인 실패 (${response.status})`};
                        return {url: response.url};
                    } catch (error) {
                        return {error: error.name === 'AbortError' ? '다운로드 주소 확인 시간 초과' : error.message};
                    } finally {
                        clearTimeout(timer);
                    }
                }""", download_id)
                if result.get("error"):
                    raise HosterParseError(f"Rootz: {result['error']}", file_info=file_info)
                direct = str(result.get("url") or "")
                if not direct.startswith(("https://", "http://")) or _same_site(urlparse(direct).hostname or "", "rootz.so"):
                    raise HosterParseError("Rootz: 직접 다운로드 주소를 받지 못했습니다", file_info=file_info)
                return direct, file_info, str(page.evaluate(USER_AGENT_JS))
            finally:
                browser.close()
