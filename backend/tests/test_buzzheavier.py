# -*- coding: utf-8 -*-
"""Buzzheavier links: signed button on the page, storage address in Hx-Redirect."""

import pytest

from core import buzzheavier as bz
from core import hoster_parsers as hp
from core.executors import CAPTCHA_PARSE_EXECUTOR, parse_executor_for
from core.hoster_common import HosterParseError
from core.host_policy import host_key_for_url
from core.link_containers import supported_destination

PAGE_URL = "https://buzzheavier.com/abc123def456"
# Trimmed from the page of a 2 KB file uploaded on 2026-12-24.
PAGE = """
<html><head><title>game [0100AAAA0000A000][v0].nsp</title>
<meta name="title" content="game [0100AAAA0000A000][v0].nsp"></head><body>
<p class="file-name">game [0100AAAA0000A000][v0].nsp</p>
<p class="text-disabled">3 downloads · 9 views · Uploaded December 24, 2026</p>
<a class="download-btn" hx-get="/abc123def456/download?t=TOKEN.SIG">Download File 1.37GB</a>
<a hx-get="/abc123def456/download?t=TOKEN.SIG&amp;alt=true">Slow? Try mirror 2</a>
</body></html>
"""


class _Resp:
    def __init__(self, text="", status_code=200, headers=None, url=PAGE_URL):
        self.text = text
        self.status_code = status_code
        self.headers = headers or {}
        self.url = url
        self.reason = "reason"


class _Cookies(dict):
    def get_dict(self):
        return dict(self)


class _Scraper:
    def __init__(self, responses):
        self.headers = {}
        self.cookies = _Cookies()
        self.calls = []
        self._responses = responses

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs.get("headers") or {}))
        return self._responses.pop(0)


def _use(monkeypatch, *responses):
    """Every session the parser opens draws from one queue of responses."""
    queue = list(responses)
    sessions = []

    def open_session(proxies=None):
        sessions.append(_Scraper(queue))
        return sessions[-1]

    monkeypatch.setattr(bz, "_scraper", open_session)
    return sessions


@pytest.mark.parametrize("url", [
    PAGE_URL, "https://www.buzzheavier.com/abc123def456",
    "https://bzzhr.co/abc123def456", "https://bhvr.cc/abc123def456",
])
def test_every_buzzheavier_domain_is_one_supported_host(url):
    assert hp.is_special_hoster_url(url)
    assert host_key_for_url(url) == "buzzheavier.com"
    assert supported_destination(url)


def test_parse_waits_on_flaresolverr_away_from_the_shared_pool():
    assert parse_executor_for(PAGE_URL) is CAPTCHA_PARSE_EXECUTOR


def test_storage_address_comes_from_the_signed_button(monkeypatch):
    issued = "https://ts.buzzheavier.com/d/abc123def456?v=SIGNED"
    sessions = _use(monkeypatch, _Resp(PAGE), _Resp(status_code=204, headers={"Hx-Redirect": issued}))

    result = hp.parse_special_hoster_sync(PAGE_URL)

    assert result["download_link"] == issued
    assert result["file_info"] == {"name": "game [0100AAAA0000A000][v0].nsp", "size": "1.37GB"}
    assert result["referer"] == PAGE_URL
    button_url, headers = sessions[0].calls[1]
    assert button_url == "https://buzzheavier.com/abc123def456/download?t=TOKEN.SIG"
    assert headers["HX-Request"] == "true"
    assert headers["HX-Current-URL"] == PAGE_URL


def test_redirect_back_to_the_page_is_a_refusal_not_a_file(monkeypatch):
    _use(monkeypatch, _Resp(PAGE), _Resp(status_code=204, headers={"Hx-Redirect": PAGE_URL}))

    with pytest.raises(HosterParseError, match="주소를 발급하지 않았습니다"):
        bz.parse_buzzheavier_sync(PAGE_URL)


@pytest.mark.parametrize("issued", [
    "", "http://ts.buzzheavier.com/d/x",
    "https://user:pw@ts.buzzheavier.com/d/x",  # privacy-ok: an address with credentials, not an email
    "/", "/login", "https://www.buzzheavier.com/abc123def456", "https://bzzhr.co/abc123def456",
])
def test_unusable_issued_address_is_rejected(monkeypatch, issued):
    _use(monkeypatch, _Resp(PAGE), _Resp(status_code=204, headers={"Hx-Redirect": issued}))

    with pytest.raises(HosterParseError, match="주소를 발급하지 않았습니다"):
        bz.parse_buzzheavier_sync(PAGE_URL)


def test_site_cookies_are_not_sent_to_a_storage_host_outside_the_site(monkeypatch):
    issued = "https://storage.example.net/d/abc123def456"
    _use(monkeypatch, _Resp(PAGE), _Resp(status_code=204, headers={"Hx-Redirect": issued}))
    monkeypatch.setattr(bz, "_cookies_dict", lambda scraper: {"sid": "x"})

    result = bz.parse_buzzheavier_sync(PAGE_URL)

    assert result["download_link"] == issued
    assert result["cookies"] == {}


def test_page_without_a_button_says_so(monkeypatch):
    sessions = _use(monkeypatch, _Resp("<html><p class='file-name'>folder</p></html>"))

    with pytest.raises(HosterParseError, match="다운로드 버튼이 없습니다"):
        bz.parse_buzzheavier_sync(PAGE_URL)
    assert len(sessions[0].calls) == 1


def test_not_found_page_is_a_missing_file_not_a_changed_layout(monkeypatch):
    # The page an unknown id returned on 2026-12-24, read through FlareSolverr.
    _use(monkeypatch, _Resp("<html><head><title>Not Found</title></head>"
                            "<body>Whatever lived here has returned to the void.</body></html>"))

    with pytest.raises(HosterParseError, match="파일 없음 또는 삭제됨"):
        bz.parse_buzzheavier_sync(PAGE_URL)


def test_http_404_is_reported_without_confirming_deletion(monkeypatch):
    _use(monkeypatch, _Resp("<html>nothing here</html>", status_code=404))

    with pytest.raises(HosterParseError, match="HTTP 404"):
        bz.parse_buzzheavier_sync(PAGE_URL)


def test_cloudflare_page_is_read_through_flaresolverr(monkeypatch):
    issued = "https://ts.buzzheavier.com/d/abc123def456?v=SIGNED"
    sessions = _use(
        monkeypatch,
        _Resp("<title>Just a moment...</title>", status_code=403),
        _Resp(status_code=204, headers={"Hx-Redirect": issued}),
    )
    solution = {"response": PAGE, "status": 200, "url": PAGE_URL, "userAgent": "FS-UA",
                "cookies": [{"name": "cf_clearance", "value": "c"}]}
    monkeypatch.setattr(bz, "_get_page_with_flaresolverr",
                        lambda url, proxies=None: bz_page(solution))

    result = bz.parse_buzzheavier_sync(PAGE_URL)

    assert result["download_link"] == issued
    assert result["user_agent"] == "FS-UA"
    assert result["cookies"]["cf_clearance"] == "c"
    # The session that met the challenge is not the one that asks for the file.
    challenged, cleared = sessions
    assert len(challenged.calls) == 1
    assert cleared.headers["User-Agent"] == "FS-UA"
    assert cleared.calls[0][0].endswith("/download?t=TOKEN.SIG")


def test_button_challenged_after_a_clean_page_is_pressed_again_once(monkeypatch):
    # Measured 2026-12-24: the page answered 200 and the button request 403.
    issued = "https://ts.buzzheavier.com/d/abc123def456?v=SIGNED"
    challenge = _Resp("<title>Just a moment...</title>", status_code=403)
    sessions = _use(monkeypatch, _Resp(PAGE), challenge,
                    _Resp(status_code=204, headers={"Hx-Redirect": issued}))
    solution = {"response": PAGE.replace("TOKEN.SIG", "FRESH.SIG"), "status": 200, "url": PAGE_URL,
                "userAgent": "FS-UA", "cookies": [{"name": "cf_clearance", "value": "c"}]}
    monkeypatch.setattr(bz, "_get_page_with_flaresolverr", lambda url, proxies=None: bz_page(solution))

    result = bz.parse_buzzheavier_sync(PAGE_URL)

    assert result["download_link"] == issued
    assert sessions[1].calls[0][0].endswith("/download?t=FRESH.SIG")
    assert sum(len(session.calls) for session in sessions) == 3


def test_button_still_challenged_after_clearance_is_a_failure(monkeypatch):
    challenge = _Resp("<title>Just a moment...</title>", status_code=403)
    sessions = _use(monkeypatch, challenge, challenge)
    solution = {"response": PAGE, "status": 200, "url": PAGE_URL, "userAgent": "FS-UA", "cookies": []}
    monkeypatch.setattr(bz, "_get_page_with_flaresolverr", lambda url, proxies=None: bz_page(solution))

    with pytest.raises(HosterParseError, match="HTTP 403"):
        bz.parse_buzzheavier_sync(PAGE_URL)
    assert sum(len(session.calls) for session in sessions) == 2


def test_cloudflare_without_flaresolverr_fails_before_asking_for_a_file(monkeypatch):
    sessions = _use(monkeypatch, _Resp("<title>Just a moment...</title>", status_code=403))
    monkeypatch.setattr(bz, "_get_page_with_flaresolverr", lambda url, proxies=None: None)

    with pytest.raises(HosterParseError, match="Cloudflare"):
        bz.parse_buzzheavier_sync(PAGE_URL)
    assert len(sessions) == 1 and len(sessions[0].calls) == 1


def bz_page(solution):
    from core.hoster_common import FlaresolverrPage
    return FlaresolverrPage(solution, PAGE_URL)
