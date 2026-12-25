# -*- coding: utf-8 -*-
"""Buzzheavier (buzzheavier.com, bzzhr.co, bhvr.cc) public file links.

The file page sits behind Cloudflare and carries a signed download button,
``hx-get="/<id>/download?t=<token>"``. Requesting that address the way the
page's HTMX does answers 204 with the storage address in ``Hx-Redirect``.
Without the token the same header just points back at the page.

Measured 2026-12-24 on a 2 KB file uploaded for the purpose: page through
FlareSolverr, one token request, storage address on ``ts.buzzheavier.com``.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Dict, Optional
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from core.hoster_common import (
    DEFAULT_HOSTER_USER_AGENT,
    HosterParseError,
    HosterParseResult,
    _cloudflare_challenge_seen,
    _cookies_dict,
    _extract_size_from_text,
    _get_page_with_flaresolverr,
    _raise_for_dead_page,
    _response_text,
    _scraper,
    apply_flaresolverr_session,
)
from core.host_policy import BUZZHEAVIER_DOMAINS, canonical_host, http_failure_message

_LABEL = "Buzzheavier"
# The first button is the main server; "mirror 2" repeats it with ``alt=true``.
_DOWNLOAD_BUTTON_RE = re.compile(r'hx-get="(/[^"?]+/download\?t=[^"]+)"')


def _extract_buzzheavier_info(url: str, html_text: str) -> Dict[str, str]:
    soup = BeautifulSoup(html_text or "", "html.parser")
    info: Dict[str, str] = {}
    name = soup.select_one("p.file-name") or soup.select_one('meta[name="title"]')
    if name:
        text = (name.get("content") or name.get_text(" ", strip=True)).strip()
        if text:
            info["name"] = text
    button = soup.select_one("a.download-btn")
    size = _extract_size_from_text(str(button)) if button else ""
    if size:
        info["size"] = size
    return info


def _download_button_path(html_text: str) -> str:
    match = _DOWNLOAD_BUTTON_RE.search(html_text or "")
    return html.unescape(match.group(1)) if match else ""


def _is_not_found_page(html_text: str) -> bool:
    """A missing or expired file. FlareSolverr reports this page as HTTP 200."""
    title = BeautifulSoup(html_text or "", "html.parser").title
    return bool(title) and title.get_text(strip=True).lower() == "not found"


def _storage_address(issued: str, page_url: str) -> str:
    """The address ``Hx-Redirect`` hands over, or "" when it is not a file."""
    target = urljoin(page_url, (issued or "").strip())
    parsed = urlparse(target)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
        return ""
    # The site's own hosts serve pages. A refused request is sent back to one of
    # them; files come from a storage host such as ts.buzzheavier.com.
    if parsed.hostname.lower().removeprefix("www.") in BUZZHEAVIER_DOMAINS:
        return ""
    return target


def _is_own_storage(download_link: str) -> bool:
    return canonical_host(urlparse(download_link).hostname or "") == BUZZHEAVIER_DOMAINS[0]


@dataclass
class _Page:
    """A file page and the session that may ask for its file."""

    scraper: object
    text: str
    status: int
    url: str
    user_agent: str = DEFAULT_HOSTER_USER_AGENT
    cleared_cookies: Optional[Dict[str, str]] = None


def _open_plain(url: str, proxies) -> tuple[_Page, bool]:
    """The page from a plain request, and whether Cloudflare challenged it."""
    scraper = _scraper(proxies)
    response = scraper.get(url, timeout=30)
    text = _response_text(response)
    page = _Page(scraper, text, getattr(response, "status_code", 0), getattr(response, "url", None) or url)
    return page, _cloudflare_challenge_seen(response, text)


def _open_cleared(url: str, proxies) -> _Page:
    """The page through FlareSolverr, on a session no challenge has touched.

    A session that met the challenge is refused (403) even once it holds the
    clearance cookie, so the cookie always goes onto a new one.
    """
    fs_page = _get_page_with_flaresolverr(url, proxies=proxies)
    if not fs_page:
        raise HosterParseError(f"{_LABEL} Cloudflare 확인을 통과하지 못했습니다 (FlareSolverr 응답 없음)")
    text, cookies, page_url = fs_page
    _raise_for_dead_page(_LABEL, text, fs_page.status_code)
    scraper = _scraper(proxies)
    status, user_agent = apply_flaresolverr_session(scraper, fs_page)
    return _Page(scraper, text, status, page_url, user_agent, cookies)


def _press_download(page: _Page):
    """Ask for the file the way the page's button does."""
    if page.status != 200 or not _download_button_path(page.text):
        _raise_for_dead_page(_LABEL, page.text, page.status)
        if _is_not_found_page(page.text):
            raise HosterParseError(f"{_LABEL} 파일 없음 또는 삭제됨 (삭제 여부 미확인)")
        raise HosterParseError(f"{_LABEL} 페이지에 다운로드 버튼이 없습니다 (폴더 링크이거나 페이지 구조 변경)")
    return page.scraper.get(
        urljoin(page.url, _download_button_path(page.text)),
        headers={"HX-Request": "true", "HX-Current-URL": page.url, "Referer": page.url},
        timeout=30,
        allow_redirects=False,
    )


def parse_buzzheavier_sync(url: str, proxies: Optional[Dict[str, str]] = None) -> Dict[str, object]:
    page, challenged = _open_plain(url, proxies)
    if challenged:
        page = _open_cleared(url, proxies)
    issued = _press_download(page)
    # Cloudflare challenges request by request: the page can pass and the button
    # not. The token belongs to the page, so the page is read again, once.
    if not challenged and _cloudflare_challenge_seen(issued, _response_text(issued)):
        page = _open_cleared(url, proxies)
        issued = _press_download(page)

    if issued.status_code == 429:
        raise HosterParseError(http_failure_message(issued.status_code, issued.reason, issued.headers))
    download_link = _storage_address(issued.headers.get("Hx-Redirect") or "", page.url)
    if not download_link:
        raise HosterParseError(
            f"{_LABEL}가 다운로드 주소를 발급하지 않았습니다 (HTTP {issued.status_code})"
        )
    cookies = {**_cookies_dict(page.scraper), **(page.cleared_cookies or {})}
    return HosterParseResult(
        download_link=download_link,
        file_info=_extract_buzzheavier_info(page.url, page.text) or None,
        # The site's cookies go to its own storage hosts only.
        cookies=cookies if _is_own_storage(download_link) else None,
        user_agent=page.user_agent,
        referer=page.url,
    ).as_parse_result()
