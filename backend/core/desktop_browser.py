# -*- coding: utf-8 -*-
"""The browser that runs hoster pages, on a server or on the user's own computer.

The Docker image ships Chromium, a virtual display and a FlareSolverr container.
The desktop app has none of them, but it has a real screen and nearly always an
installed Chrome or Edge. With ``OC_DESKTOP=1`` that browser does both jobs:

- the captcha flows launch it instead of the bundled Chromium
- pages behind a Cloudflare challenge open in it instead of in FlareSolverr

The window is visible on purpose. Turnstile gives no token to a headless browser,
and a person can press the checkbox when the automatic click is not accepted.
"""

import os
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Dict, Optional
from urllib.parse import urlparse

from patchright.sync_api import Error as BrowserError, sync_playwright

CHALLENGE_TITLES = ("just a moment", "잠시만", "attention required", "checking your browser")
CHALLENGE_MARK_JS = "() => typeof window._cf_chl_opt !== 'undefined'"
CHALLENGE_HOST = "challenges.cloudflare.com"
CHECKBOX_OFFSET_X = 30
CLICK_EVERY_SEC = 4
POLL_MS = 500

_WINDOWS_BROWSERS = (
    r"Google\Chrome\Application\chrome.exe",
    r"Microsoft\Edge\Application\msedge.exe",
)
_MAC_BROWSERS = (
    "Google Chrome.app/Contents/MacOS/Google Chrome",
    "Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)
_LINUX_BROWSERS = ("google-chrome", "google-chrome-stable", "microsoft-edge", "chromium", "chromium-browser")

# One challenge window at a time: several popping up at once would take over the
# user's screen. Separate from the captcha slots so neither can wait on the other.
_PAGE_SLOT = threading.BoundedSemaphore(1)


def is_desktop() -> bool:
    return os.environ.get("OC_DESKTOP") == "1"


def installed_browser() -> Optional[str]:
    """Path of the Chrome or Edge on this computer."""
    if sys.platform.startswith("win"):
        roots = [os.environ.get(name) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        candidates = [Path(root) / name for name in _WINDOWS_BROWSERS for root in roots if root]
    elif sys.platform == "darwin":
        roots = [Path("/Applications"), Path.home() / "Applications"]
        candidates = [root / name for name in _MAC_BROWSERS for root in roots]
    else:
        return next((path for path in map(shutil.which, _LINUX_BROWSERS) if path), None)
    return next((str(path) for path in candidates if path.is_file()), None)


def launch(pw):
    """Start the browser this installation uses."""
    if not is_desktop():
        return pw.chromium.launch(headless=False)
    return pw.chromium.launch(
        headless=False,
        executable_path=installed_browser(),
        # A covered window stops rendering, and the challenge stops with it.
        args=["--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding"],
    )


def proxy_settings(proxies: Optional[Dict[str, str]]) -> Optional[Dict[str, str]]:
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


def _is_challenge(page) -> bool:
    return page.title().strip().lower().startswith(CHALLENGE_TITLES) or page.evaluate(CHALLENGE_MARK_JS)


def _press_checkbox(page) -> None:
    """Click the challenge checkbox if the page is showing one."""
    for frame in page.frames:
        if urlparse(frame.url).hostname == CHALLENGE_HOST:
            box = frame.frame_element().bounding_box()
            if box and box["height"] > 10:
                page.mouse.click(box["x"] + CHECKBOX_OFFSET_X, box["y"] + box["height"] / 2)
            return


def _wait_out_challenge(page, deadline: float) -> bool:
    next_click = time.monotonic() + CLICK_EVERY_SEC
    clear = 0
    while time.monotonic() < deadline:
        try:
            clear = 0 if _is_challenge(page) else clear + 1
            # The tab is briefly blank while the challenge hands over to the real
            # page, so one clear look is not enough.
            if clear >= 2:
                page.wait_for_load_state("domcontentloaded")
                return True
            if not clear and time.monotonic() >= next_click:
                next_click = time.monotonic() + CLICK_EVERY_SEC
                _press_checkbox(page)
        except BrowserError as exc:
            # Passing the challenge navigates the tab under the probe.
            if "navigat" not in str(exc).lower() and "detached" not in str(exc).lower():
                raise
            clear = 0
        page.wait_for_timeout(POLL_MS)
    return False


def fetch_page(url: str, referer: str = "", proxies: Optional[Dict[str, str]] = None,
               timeout_ms: int = 60_000) -> Optional[dict]:
    """Open a page past Cloudflare, in the shape of a FlareSolverr ``solution``."""
    if not installed_browser():
        print("[WARNING] Cloudflare 확인에 쓸 크롬이나 엣지가 없습니다")
        return None
    if not _PAGE_SLOT.acquire(timeout=timeout_ms / 1000):
        print("[WARNING] Cloudflare 확인 대기 시간 초과")
        return None
    try:
        with sync_playwright() as pw:
            browser = launch(pw)
            try:
                context = browser.new_context(no_viewport=True, proxy=proxy_settings(proxies))
                page = context.new_page()
                deadline = time.monotonic() + timeout_ms / 1000
                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms, referer=referer or None)
                if not _wait_out_challenge(page, deadline):
                    print(f"[WARNING] Cloudflare 확인을 통과하지 못했습니다: {urlparse(url).hostname}")
                    return None
                return {
                    "url": page.url,
                    # Like FlareSolverr: a page that rendered is reported as 200.
                    "status": 200,
                    "response": page.content(),
                    "cookies": context.cookies(),
                    "userAgent": page.evaluate("() => navigator.userAgent"),
                }
            finally:
                browser.close()
    except BrowserError as exc:
        print(f"[WARNING] Cloudflare 확인용 브라우저 오류: {exc}")
        return None
    finally:
        _PAGE_SLOT.release()
