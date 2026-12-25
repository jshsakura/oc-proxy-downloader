# -*- coding: utf-8 -*-
"""Tests for per-site hoster parsers such as MegaUp/DataNodes."""

from types import SimpleNamespace

import pytest

from core import hoster_parsers as hp
from core import hoster_sites as hs
from core.browser_solver import BrowserSolveResult
from core.hoster_common import HosterParseError, _raise_for_dead_page


def test_hoster_404_is_not_mislabeled_as_deleted():
    with pytest.raises(HosterParseError, match="HTTP 404"):
        _raise_for_dead_page("MediaFire", "Temporary link expired", 404)
    with pytest.raises(HosterParseError, match="파일 없음 또는 삭제됨"):
        _raise_for_dead_page("MediaFire", "This file has been deleted", 404)


@pytest.mark.parametrize("url", [
    "https://vikingfile.com/f/abc", "https://vik1ngfile.site/f/abc",
    "https://vik1ngf1le.online/f/abc", "https://vikingf1le.us.to/f/abc",
    "https://akirabox.com/abc/file", "https://akirabox.to/abc/file",
    "https://www.rootz.so/d/abc",
    "https://datavaults.co/abc/file.nsp",
])
def test_new_hoster_urls_route_to_parser(url):
    assert hp.is_special_hoster_url(url)


def test_new_hoster_metadata_extractors():
    assert hs._extract_vikingfile_info("https://vikingfile.com/f/x", '<h2 id="filename">game.nsp</h2><p id="size">103.64 kB</p>') == {"name": "game.nsp", "size": "103.64 kB"}
    assert hs._extract_akirabox_info("https://akirabox.to/x/file", '<meta property="og:title" content="game.nsp"><meta name="description" content="NSP file · 13.08 GB — download it free.">') == {"name": "game.nsp", "size": "13.08 GB"}
    assert hs._extract_datavaults_info("https://datavaults.co/x/file.nsp", '<form><input name="fname" value="file.nsp"><p>Size: 374.3 MB</p></form>') == {"name": "file.nsp", "size": "374.3 MB"}


def test_datavaults_download_stops_at_actual_human_verification(monkeypatch):
    from types import SimpleNamespace
    page = SimpleNamespace(status_code=200, url="https://datavaults.co/x/file.nsp",
                           text='<form><input name="fname" value="game.nsp"><p>Size: 374.3 MB</p><div class="g-recaptcha"></div></form>', headers={})
    monkeypatch.setattr(hs, "_scraper", lambda p: SimpleNamespace(get=lambda *a, **k: page))
    with pytest.raises(hp.HosterParseError, match="reCAPTCHA v2") as failure:
        hp.parse_special_hoster_sync("https://datavaults.co/x/file.nsp")
    assert failure.value.file_info == {"name": "game.nsp", "size": "374.3 MB"}


def test_rootz_parser_returns_direct_link_and_metadata(monkeypatch):
    monkeypatch.setattr(hs, "resolve_rootz_page", lambda url, proxies=None: ("https://cdn.example/game.nsp", {"name": "game.nsp", "size": "1 GB"}, "Chrome"))
    result = hs.parse_rootz_sync("https://www.rootz.so/d/abc")
    assert result["download_link"] == "https://cdn.example/game.nsp"
    assert result["file_info"] == {"name": "game.nsp", "size": "1 GB"}


def test_viking_parser_reuses_browser_page_for_metadata(monkeypatch):
    monkeypatch.setattr(hs, "solve_download_page", lambda url, flow, proxies=None: BrowserSolveResult(
        "https://vikingfile.com/d/abc/game.nsp", {}, "Chrome",
        '<h2 id="filename">game.nsp</h2><p id="size">103.64 kB</p>',
    ))
    result = hs.parse_vikingfile_sync("https://vikingfile.com/f/abc")
    assert result["file_info"] == {"name": "game.nsp", "size": "103.64 kB"}
    assert result["download_link"] == "https://vikingfile.com/d/abc/game.nsp"


def test_akirabox_parser_uses_redirected_page_as_referer(monkeypatch):
    monkeypatch.setattr(hs, "solve_download_page", lambda url, flow, proxies=None: BrowserSolveResult(
        "https://akirabox.com/download/signed/file.nsp", {"session": "v"}, "Chrome",
        '<meta property="og:title" content="file.nsp">',
        "https://akirabox.to/abc/file",
    ))

    result = hs.parse_akirabox_sync("https://akirabox.com/abc/file")

    assert result["referer"] == "https://akirabox.to/abc/file"
    assert result["cookies"] == {"session": "v"}


class _FakeCookies:
    def get_dict(self):
        return {"sid": "cookie"}


class _FakeResponse:
    def __init__(self, text="", status_code=200, headers=None):
        self.text = text
        self.status_code = status_code
        self.headers = headers or {}


class _FakeScraper:
    def __init__(self, get_response=None, post_response=None):
        self.headers = {}
        self.cookies = _FakeCookies()
        self.get_response = get_response or _FakeResponse()
        self.post_response = post_response or _FakeResponse()
        self.captured_post = None

    def get(self, *args, **kwargs):
        return self.get_response

    def post(self, *args, **kwargs):
        self.captured_post = {"args": args, "kwargs": kwargs}
        return self.post_response


def test_megaup_parser_extracts_file_info_and_download_link(monkeypatch):
    html = """
    <html>
      <head><title>IRISFAL.rar - MegaUp</title></head>
      <body>
        <h2>IRISFAL.rar</h2>
        <strong>IRISFAL.rar (2.19 GB)</strong>
        <script>
          $('.download-timer').html("<a class='btn btn--primary'
            href='https://download.megaup.net/?url=abc123'><span>DOWNLOAD</span></a>");
        </script>
      </body>
    </html>
    """
    monkeypatch.setattr(
        hp.cloudscraper,
        "create_scraper",
        lambda: _FakeScraper(get_response=_FakeResponse(html)),
    )
    monkeypatch.setattr(
        hs,
        "_resolve_megaup_final_link",
        lambda link, **kwargs: (link, kwargs["cookies"], kwargs["user_agent"], kwargs["referer"]),
    )

    result = hp.parse_megaup_sync("https://megaup.net/id/IRISFAL.rar")

    assert result["download_link"] == "https://download.megaup.net/?url=abc123"
    assert result["file_info"] == {"name": "IRISFAL.rar", "size": "2.19 GB"}
    assert result["wait_time"] == 2
    assert result["cookies"] == {"sid": "cookie"}


def test_megaup_resolver_follows_download_token_page(monkeypatch):
    captured = {}
    html = """
    <html><title>Download Page - MegaUp</title>
      <a href="https://megadl.boats/download/movie.rar?download_token=tok">click here</a>
    </html>
    """

    class _Resp:
        text = html
        url = "https://download.megaup.net/?url=abc"
        headers = {"Content-Type": "text/html; charset=UTF-8"}

        def close(self):
            pass

    def fake_get(url, headers, cookies, timeout, allow_redirects, stream, proxies=None):
        captured.update({"url": url, "headers": headers, "cookies": cookies, "stream": stream})
        return _Resp()

    monkeypatch.setattr(
        hs,
        "get_flaresolverr_context_for_url",
        lambda url, referer="", proxies=None: {"cookies": {"cf_clearance": "ok"}, "user_agent": "Chrome/142"},
    )
    monkeypatch.setattr(hp.requests, "get", fake_get)

    final_link, cookies, user_agent, referer = hs._resolve_megaup_final_link(
        "https://download.megaup.net/?url=abc",
        referer="https://megaup.net/id/movie.rar",
        cookies={"sid": "cookie"},
        user_agent="Chrome/125",
    )

    assert final_link == "https://megadl.boats/download/movie.rar?download_token=tok"
    assert cookies == {"sid": "cookie", "cf_clearance": "ok"}
    assert user_agent == "Chrome/142"
    assert referer == "https://download.megaup.net/?url=abc"
    assert captured["stream"] is True


def test_megaup_resolver_redeems_the_countdown_hop(monkeypatch):
    """Since 2026-08 the intermediate page no longer carries the tokenized URL: it
    links to a ``?pt=`` hop that 302s to the storage node once its countdown has
    run. Reading only the old anchor handed the token page itself back as the
    "file", and the download then failed on the HTML it served."""
    hop = "https://megaup.net/9f50c9a?pt=cGFzcw%3D%3D"
    html = f"""
    <html><title>Download Page - MegaUp</title>
      <button id="btndownload">Creating Download Link...</button>
      <div id="afterdownload">please <a href="{hop}">click here</a> to access the URL</div>
    </html>
    """
    node = ("https://e7.megaupdownup.org/9f50c9a/movie.rar"
            "?download_token=b87b66a0")
    seen = []

    class _Resp:
        def __init__(self, headers, text=""):
            self.headers = headers
            self.text = text
            self.url = "https://download.megaup.net/?url=abc"

        def close(self):
            pass

    def fake_get(url, headers, cookies, timeout, allow_redirects, stream, proxies=None):
        seen.append((url, allow_redirects))
        if url == hop:
            # The hop answers 200 with the file page until its countdown is up.
            if len(seen) < 3:
                return _Resp({"Content-Type": "text/html"})
            return _Resp({"Location": node})
        return _Resp({"Content-Type": "text/html; charset=UTF-8"}, html)

    monkeypatch.setattr(
        hs,
        "get_flaresolverr_context_for_url",
        lambda url, referer="", proxies=None: {"cookies": {"cf_clearance": "ok"}, "user_agent": "Chrome/142"},
    )
    monkeypatch.setattr(hp.requests, "get", fake_get)
    monkeypatch.setattr(hs.time, "sleep", lambda seconds: None)

    final_link, cookies, _, referer = hs._resolve_megaup_final_link(
        "https://download.megaup.net/?url=abc",
        referer="https://megaup.net/id/movie.rar",
        cookies={"sid": "cookie"},
        user_agent="Chrome/125",
    )

    assert final_link == node
    assert cookies == {"sid": "cookie", "cf_clearance": "ok"}
    assert referer == "https://download.megaup.net/?url=abc"
    assert [redirects for _, redirects in seen[1:]] == [False, False], \
        "the hop must be read from its redirect, never followed into the file"


def test_megaup_resolver_keeps_the_page_link_when_no_hop_is_offered(monkeypatch):
    """A page shape we don't recognise must not turn into a bogus link."""
    class _Resp:
        text = "<html><body>nothing useful here</body></html>"
        url = "https://download.megaup.net/?url=abc"
        headers = {"Content-Type": "text/html"}

        def close(self):
            pass

    monkeypatch.setattr(
        hs,
        "get_flaresolverr_context_for_url",
        lambda url, referer="", proxies=None: {"cookies": {}, "user_agent": None},
    )
    monkeypatch.setattr(
        hp.requests, "get",
        lambda url, headers, cookies, timeout, allow_redirects, stream, proxies=None: _Resp(),
    )

    final_link, _, _, referer = hs._resolve_megaup_final_link(
        "https://download.megaup.net/?url=abc",
        referer="https://megaup.net/id/movie.rar",
        cookies={},
        user_agent="Chrome/125",
    )

    assert final_link == "https://download.megaup.net/?url=abc"
    assert referer == "https://megaup.net/id/movie.rar"


def test_megaup_parser_reports_dead_page(monkeypatch):
    monkeypatch.setattr(
        hp.cloudscraper,
        "create_scraper",
        lambda: _FakeScraper(get_response=_FakeResponse("File Not Found", 404)),
    )

    with pytest.raises(hp.HosterParseError, match="MegaUp 파일 없음"):
        hp.parse_megaup_sync("https://megaup.net/dead/file.rar")


def test_datanodes_parser_posts_download2_and_uses_redirect(monkeypatch):
    page = """
    <html>
      <title>Download File</title><span>popup limit 2 MB</span><strong>movie.rar 2.19 GB</strong>
      <input type="hidden" name="rand" value="abc-rand">
    </html>
    """
    fake = _FakeScraper(
        get_response=_FakeResponse(page),
        post_response=_FakeResponse("", 302, headers={"Location": "https://cdn.datanodes.to/file.rar"}),
    )
    monkeypatch.setattr(hp.cloudscraper, "create_scraper", lambda: fake)

    result = hp.parse_datanodes_sync(
        "https://datanodes.to/f0mley3vka9k/IRISFAL-NSwTcH-%5BBASE%5D.rar"
    )

    assert result["download_link"] == "https://cdn.datanodes.to/file.rar"
    assert result["file_info"]["name"] == "IRISFAL-NSwTcH-[BASE].rar"
    assert result["file_info"]["size"] == "2.19 GB"
    post_kwargs = fake.captured_post["kwargs"]
    posted = {key: value for key, (_, value) in post_kwargs["files"].items()}
    assert posted["op"] == "download2"
    assert posted["id"] == "f0mley3vka9k"
    assert posted["rand"] == "abc-rand"
    assert "file_code=f0mley3vka9k" in post_kwargs["headers"]["Cookie"]


def test_datanodes_parser_follows_download1_countdown_json(monkeypatch):
    page = """
    <html>
      <form>
        <input type="hidden" name="op" value="download1">
        <input type="hidden" name="id" value="f0mley3vka9k">
        <input type="hidden" name="fname" value="movie.rar">
        <input type="hidden" name="referer" value="">
        <button name="method_free" value="Free Download >>">Continue</button>
      </form>
    </html>
    """
    countdown = """
    <html>
      <download-countdown code="f0mley3vka9k" referer="https://datanodes.to/download"
        rand="abc-rand" free-method="Free Download &gt;&gt;" premium-method="">
      </download-countdown>
    </html>
    """

    class QueueScraper(_FakeScraper):
        def __init__(self):
            super().__init__(get_response=_FakeResponse(page))
            self.posts = []

        def post(self, *args, **kwargs):
            self.posts.append({"args": args, "kwargs": kwargs})
            if len(self.posts) == 1:
                return _FakeResponse(countdown)
            return _FakeResponse('{"url":"https%3A%2F%2Ftunnel5.dlproxy.uk%2Fdownload%2Fmovie.rar%3Fsig%3Dabc"}')

    fake = QueueScraper()
    monkeypatch.setattr(hp.cloudscraper, "create_scraper", lambda: fake)

    result = hp.parse_datanodes_sync("https://datanodes.to/f0mley3vka9k/movie.rar")

    assert result["download_link"] == "https://tunnel5.dlproxy.uk/download/movie.rar?sig=abc"
    assert fake.posts[0]["kwargs"]["data"]["op"] == "download1"
    posted = {key: value for key, (_, value) in fake.posts[1]["kwargs"]["files"].items()}
    assert posted["op"] == "download2"
    assert posted["rand"] == "abc-rand"
    assert posted["g_captch__a"] == "1"


def test_datanodes_parser_rejects_homepage_as_download_link(monkeypatch):
    fake = _FakeScraper(
        get_response=_FakeResponse("<html><strong>movie.rar 2 MB</strong></html>"),
        post_response=_FakeResponse("<a href='https://datanodes.to/'>Download</a>", 200),
    )
    monkeypatch.setattr(hp.cloudscraper, "create_scraper", lambda: fake)

    with pytest.raises(hp.HosterParseError, match="다운로드 링크를 찾을 수 없음"):
        hp.parse_datanodes_sync("https://datanodes.to/f0mley3vka9k/movie.rar")


def test_rapidgator_large_free_file_is_reported_as_premium_required(monkeypatch):
    html = """
    <html><body>
      <p><strong>Downloading:</strong> big.rar</p>
      <div>File size: <strong>2.19 GB</strong></div>
      <div>You can download files up to 500 MB in free mode</div>
    </body></html>
    """
    monkeypatch.setattr(
        hp.cloudscraper,
        "create_scraper",
        lambda: _FakeScraper(get_response=_FakeResponse(html)),
    )

    with pytest.raises(hp.HosterParseError, match="500 MB 초과"):
        hp.parse_rapidgator_constraints_sync("https://rapidgator.net/file/abc/big.rar.html")


def test_blocked_hosts_are_identified():
    assert hp.is_special_hoster_url("https://gofile.io/d/abc") is True
    assert hp.is_special_hoster_url("https://send.now/abc") is True


def _patch_gofile_website(monkeypatch, contents):
    from core import hoster_web
    monkeypatch.setattr(hp, "is_browser_supported", lambda: True)
    monkeypatch.setattr(hoster_web, "resolve_gofile_website", lambda *a: {
        "data": contents["data"], "cookies": {"accountToken": "guest-tok"},
        "user_agent": "real-browser-agent", "referer": "https://gofile.io/d/6uARDV"})


def test_gofile_content_id_extraction():
    assert hs._gofile_content_id("https://gofile.io/d/6uARDV") == "6uARDV"
    assert hs._gofile_content_id("https://gofile.io/6uARDV") == "6uARDV"
    assert hs._gofile_content_id("https://gofile.io/d/6uARDV/") == "6uARDV"
    assert hs._gofile_content_id("https://gofile.io/") == ""


def test_multiup_extracts_filename_and_size_from_metadata():
    html = """
    <meta name="description"
      content="Download Digimon Story Time Stranger [010062E01FE0C000][v0][Base].part1.rar (6.00 GB) on gofile.io mixdrop.ag ">
    """

    assert hs._extract_multiup_file_info(html, "https://multiup.io/download/id/file.rar") == {
        "name": "Digimon Story Time Stranger [010062E01FE0C000][v0][Base].part1.rar",
        "size": "6.00 GB",
    }


def test_multiup_posts_csrf_and_resolves_gofile_mirror(monkeypatch):
    source_url = "https://multiup.io/download/de16/file.rar"

    class Response:
        def __init__(self, text, url):
            self.text = text
            self.url = url
            self.status_code = 200

        def raise_for_status(self):
            return None

    class Session:
        def __init__(self):
            self.headers = {}
            self.proxies = {}
            self.posted = None

        def get(self, url, timeout):
            return Response("""
                <meta name="description" content="Download file.rar (6.00 GB) on gofile.io">
                <form action="/fr/mirror/de16" method="post">
                  <input name="_csrf_token" value="token-123">
                </form>
            """, url)

        def post(self, url, data, headers, timeout):
            self.posted = (url, data, headers)
            assert url == "https://multiup.io/fr/mirror/de16"
            assert data == {"_csrf_token": "token-123"}
            assert headers["Referer"] == source_url
            return Response("""
                <a nameHost="mixdrop.ag" link="https://mixdrop.ag/f/nope"></a>
                <a nameHost="gofile.io" link="https://gofile.io/d/VNgJf9"></a>
            """, url)

    monkeypatch.setattr(hs.requests, "Session", Session)
    monkeypatch.setattr(
        hs,
        "parse_gofile_sync",
        lambda url, proxies=None: {
            "download_link": "https://store.gofile.io/download/file.rar",
            "file_info": None,
            "cookies": {"accountToken": "guest"},
        },
    )

    result = hp.parse_special_hoster_sync(source_url)

    assert result["download_link"] == "https://store.gofile.io/download/file.rar"
    assert result["file_info"] == {"name": "file.rar", "size": "6.00 GB"}


def test_multiup_falls_back_to_mixdrop_when_gofile_blocks_the_egress(monkeypatch):
    class Response:
        status_code = 200
        url = "https://multiup.io/download/id/file.rar"

        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

    class Session:
        headers = {}
        proxies = {}

        def get(self, url, timeout):
            return Response('<form action="/fr/mirror/id"><input name="_csrf_token" value="x"></form>')

        def post(self, url, data, headers, timeout):
            return Response('''
                <a nameHost="gofile.io" link="https://gofile.io/d/x"></a>
                <a nameHost="mixdrop.ag" link="https://mixdrop.ag/f/x"></a>
            ''')

    monkeypatch.setattr(hs.requests, "Session", Session)
    monkeypatch.setattr(
        hs,
        "parse_gofile_sync",
        lambda *a, **k: (_ for _ in ()).throw(hp.HosterParseError("데이터센터 IP")),
    )
    monkeypatch.setattr(
        hs,
        "parse_mixdrop_sync",
        lambda *a, **k: {"download_link": "https://mixdrop-cdn.example/file.rar", "file_info": None},
    )

    result = hp.parse_special_hoster_sync("https://multiup.io/download/id/file.rar")

    assert result["download_link"] == "https://mixdrop-cdn.example/file.rar"


def test_multiup_tries_megaup_once_before_mixdrop(monkeypatch):
    class Response:
        status_code = 200
        url = "https://multiup.io/download/id/file.rar"

        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            pass

    class Session:
        headers = {}
        proxies = {}

        def get(self, url, timeout):
            return Response('<form action="/mirror/id"><input name="token" value="x"></form>')

        def post(self, url, data, headers, timeout):
            return Response('''
                <a nameHost="gofile.io" link="https://gofile.io/d/x"></a>
                <a nameHost="megaup.net" link="https://megaup.net/f/x"></a>
                <a nameHost="mixdrop.ag" link="https://mixdrop.ag/f/x"></a>
            ''')

    calls = []

    def fail_gofile(*_args, **_kwargs):
        calls.append("gofile")
        raise hp.HosterParseError("파일 없음")

    def resolve_megaup(*_args, **_kwargs):
        calls.append("megaup")
        return {"download_link": "https://megaup.net/direct/file.rar", "file_info": None}

    monkeypatch.setattr(hs.requests, "Session", Session)
    monkeypatch.setattr(hs, "parse_gofile_sync", fail_gofile)
    monkeypatch.setattr(hs, "parse_megaup_sync", resolve_megaup)
    monkeypatch.setattr(hs, "parse_mixdrop_sync", lambda *_a, **_k: pytest.fail("must stop after MegaUp succeeds"))

    result = hp.parse_special_hoster_sync("https://multiup.io/download/id/file.rar")
    assert result["download_link"] == "https://megaup.net/direct/file.rar"
    # MegaUp leads: it answers plain requests, and Gofile expires idle files.
    assert calls == ["megaup"]


def test_multiup_reports_when_only_unsupported_mirrors_exist(monkeypatch):
    class Response:
        status_code = 200
        url = "https://multiup.io/download/id/file.rar"

        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

    class Session:
        headers = {}
        proxies = {}

        def get(self, url, timeout):
            return Response('<form action="/fr/mirror/id"><input name="_csrf_token" value="x"></form>')

        def post(self, url, data, headers, timeout):
            return Response('<a nameHost="unsupported.test" link="https://unsupported.test/f/x"></a>')

    monkeypatch.setattr(hs.requests, "Session", Session)

    with pytest.raises(hp.HosterParseError, match="자동 다운로드 가능한 미러가 없음"):
        hp.parse_special_hoster_sync("https://multiup.io/download/id/file.rar")


def test_gofile_single_file_resolves_direct_link(monkeypatch):
    contents = {
        "status": "ok",
        "data": {
            "type": "folder",
            "children": {
                "abc": {
                    "type": "file",
                    "name": "movie.rar",
                    "size": 2353388182,
                    "link": "https://store1.gofile.io/download/abc/movie.rar",
                },
            },
        },
    }
    _patch_gofile_website(monkeypatch, contents)

    result = hp.parse_special_hoster_sync("https://gofile.io/d/6uARDV")

    assert result["download_link"] == "https://store1.gofile.io/download/abc/movie.rar"
    assert result["cookies"] == {"accountToken": "guest-tok"}
    assert result["file_info"]["name"] == "movie.rar"
    assert result["file_info"]["size"] == "2.19 GB"


def test_gofile_top_level_file_resolves_direct_link(monkeypatch):
    contents = {
        "status": "ok",
        "data": {
            "type": "file",
            "name": "single.zip",
            "link": "https://store2.gofile.io/download/xyz/single.zip",
        },
    }
    _patch_gofile_website(monkeypatch, contents)

    result = hp.parse_special_hoster_sync("https://gofile.io/d/abc")

    assert result["download_link"] == "https://store2.gofile.io/download/xyz/single.zip"
    assert result["file_info"]["name"] == "single.zip"


def test_gofile_keeps_real_browser_session_without_paid_api_calls(monkeypatch):
    contents = {"data": {"type": "file", "link": "https://store.gofile.io/download/web/id/f.rar"}}
    _patch_gofile_website(monkeypatch, contents)
    monkeypatch.setattr(hs.requests.Session, "request", lambda *a, **k: pytest.fail("Do not fabricate paid API requests"))
    result = hp.parse_special_hoster_sync("https://gofile.io/d/6uARDV")
    assert result["user_agent"] == "real-browser-agent"
    assert result["referer"] == "https://gofile.io/d/6uARDV"
    assert result["cookies"] == {"accountToken": "guest-tok"}


@pytest.mark.parametrize("link", ["https://gofile.io.evil.test/download/web/f", "https://advert.test/f.rar", "https://store.gofile.io/login"])
def test_gofile_refuses_non_storage_address(monkeypatch, link):
    _patch_gofile_website(monkeypatch, {"data": {"type": "file", "link": link}})
    with pytest.raises(hp.HosterParseError, match="파일 서버 주소"):
        hp.parse_special_hoster_sync("https://gofile.io/d/abc")


def test_gofile_multi_file_folder_is_reported(monkeypatch):
    contents = {
        "status": "ok",
        "data": {
            "type": "folder",
            "children": {
                "a": {"type": "file", "name": "a.rar", "link": "https://x/a"},
                "b": {"type": "file", "name": "b.rar", "link": "https://x/b"},
            },
        },
    }
    _patch_gofile_website(monkeypatch, contents)

    with pytest.raises(hp.HosterParseError, match="여러 개"):
        hp.parse_special_hoster_sync("https://gofile.io/d/6uARDV")


def test_flaresolverr_cookie_bootstrap_uses_origin_not_file_url(monkeypatch):
    captured = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "status": "ok",
                "solution": {
                    "userAgent": "Chrome/142",
                    "cookies": [{"name": "cf_clearance", "value": "ok"}],
                },
            }

    def fake_post(url, json, timeout):
        captured["payload"] = json
        return _Resp()

    monkeypatch.setattr(hp.requests, "post", fake_post)

    context = hp.get_flaresolverr_context_for_url(
        "https://download.megaup.net/?url=large-file-token",
        referer="https://megaup.net/file",
    )

    assert context == {"cookies": {"cf_clearance": "ok"}, "user_agent": "Chrome/142"}
    assert hp.get_flaresolverr_cookies_for_url("not a url") == {}
    assert captured["payload"]["url"] == "https://download.megaup.net/"
    assert "large-file-token" not in captured["payload"]["url"]


def test_sendnow_observes_real_browser_form_with_one_session(monkeypatch):
    from core import browser_solver as browser
    html = '<html><h1 class="node-name">movie.rar</h1></html>'
    calls = []
    monkeypatch.setattr(hp, "is_browser_supported", lambda: True)
    monkeypatch.setattr(browser, "solve_download_page", lambda url, flow, proxies=None:
        calls.append((url, flow, proxies)) or BrowserSolveResult(
            "https://u1112.send.now/download/movie.rar", {"session":"actual"}, "UA/1.0", html, url))
    monkeypatch.setattr(hs, "_get_page_with_flaresolverr", lambda *a, **kw: pytest.fail("separate preliminary browser request"))
    result = hp.parse_special_hoster_sync("https://send.now/abcdefghijkl")
    assert result["download_link"] == "https://u1112.send.now/download/movie.rar"
    assert result["cookies"] == {"session":"actual"}
    assert result["user_agent"] == "UA/1.0"
    assert len(calls) == 1 and calls[0][1] is browser.SEND_NOW_FLOW


def test_mediafire_browser_fallback_uses_new_status_and_real_user_agent(monkeypatch):
    from core.hoster_common import FlaresolverrPage
    from requests.cookies import RequestsCookieJar
    from types import SimpleNamespace
    jar = RequestsCookieJar()
    scraper = SimpleNamespace(cookies=jar, headers={}, get=lambda *a, **kw:
        SimpleNamespace(status_code=403, text='<html>Just a moment challenge-platform</html>', headers={}))
    monkeypatch.setattr(hs, '_scraper', lambda proxies: scraper)
    monkeypatch.setattr(hs, '_get_page_with_flaresolverr', lambda *a, **kw: FlaresolverrPage({
        'status':200, 'url':'https://www.mediafire.com/file/source/file.rar',
        'userAgent':'actual-browser-UA', 'cookies':[{'name':'cf_clearance','value':'actual-cookie'}],
        'response':'<div class="filename">file.rar</div><a id="downloadButton" href="https://download1.mediafire.com/token/file.rar">Download</a>'}, a[0]))
    result = hs.parse_mediafire_sync('https://www.mediafire.com/file/source/file.rar')
    assert result['user_agent'] == 'actual-browser-UA'
    assert result['cookies']['cf_clearance'] == 'actual-cookie'
    assert result['download_link'] == 'https://download1.mediafire.com/token/file.rar'


# --- proxy threading (use_proxy parses through a user proxy) ---


def test_gofile_web_route_uses_direct_egress(monkeypatch):
    monkeypatch.setattr(hp, "is_browser_supported", lambda: True)
    assert hp.requires_direct_hoster_session("https://gofile.io/d/abc")
    with pytest.raises(hp.HosterParseError, match="같은 직접 연결"):
        hp.parse_special_hoster_sync("https://gofile.io/d/abc", proxies={"https":"http://proxy:8080"})


def test_flaresolverr_payload_includes_proxy(monkeypatch):
    captured = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"status": "ok", "solution": {}}

    def fake_post(url, json=None, timeout=None):
        captured["payload"] = json
        return _Resp()

    monkeypatch.setattr(hp.requests, "post", fake_post)

    proxies = {"http": "http://9.9.9.9:3128", "https": "http://9.9.9.9:3128"}
    hp._flaresolverr_request_get("https://example.com", proxies=proxies)

    assert captured["payload"]["proxy"] == {"url": "http://9.9.9.9:3128"}


def test_flaresolverr_payload_omits_proxy_when_none(monkeypatch):
    captured = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"status": "ok", "solution": {}}

    def fake_post(url, json=None, timeout=None):
        captured["payload"] = json
        return _Resp()

    monkeypatch.setattr(hp.requests, "post", fake_post)

    hp._flaresolverr_request_get("https://example.com")

    assert "proxy" not in captured["payload"]


def test_special_hoster_forwards_proxies_to_gofile(monkeypatch):
    monkeypatch.setattr(hp, "is_browser_supported", lambda: True)
    seen = {}

    def fake_gofile(url, proxies=None):
        seen["proxies"] = proxies
        return {"download_link": "https://store.gofile.io/x", "file_info": None}

    monkeypatch.setattr(hp, "parse_gofile_sync", fake_gofile)

    proxies = {"http": "http://7.7.7.7:80", "https": "http://7.7.7.7:80"}
    hp.parse_special_hoster_sync("https://gofile.io/d/abc", proxies=proxies)

    assert seen["proxies"] == proxies


# --- Title-based filename extraction (SEO page-title vs. real filename) ---

def _soup(html_text):
    return hp.BeautifulSoup(html_text, "html.parser")


def test_title_extraction_rejects_seo_page_title_and_falls_back_to_url():
    # A truncated NxBrew post <title> with a "[1.0.1]" version dot must NOT be
    # mistaken for the real filename — fall back to the hoster URL's filename.
    html = (
        "<html><head><title>Freaky Trip [0100B4101CB08800][v65536]"
        "[1.0.1][UPD]… by NxBrew</title></head>"
        "<body><h1>Freaky Trip [0100B4101CB08800][v65536][1.0.1][UPD]"
        "… by NxBrew</h1></body></html>"
    )
    got = hp._extract_title_filename(_soup(html), "https://datanodes.to/abc/Freaky.Trip.UPD.nsp")
    assert got == "Freaky.Trip.UPD.nsp"


def test_title_extraction_keeps_real_filename_and_strips_site_suffix():
    html = "<html><head><title>My.Game.v1.0.1.nsp - MegaUp</title></head></html>"
    assert hp._extract_title_filename(_soup(html), "https://x/y") == "My.Game.v1.0.1.nsp"


def test_title_extraction_rejects_version_only_heading():
    html = "<html><head><h1>Some Game [1.0.1] Update</h1></head></html>"
    got = hp._extract_title_filename(_soup(html), "https://datanodes.to/code/realname.xci")
    assert got == "realname.xci"


def test_fetch_info_only_returns_empty_for_unsupported_host():
    # GoFile is IP-gated; no server-side info read, no network call.
    assert hp.fetch_special_hoster_file_info_sync("https://gofile.io/d/abc") == {}


def test_fetch_info_only_reads_datanodes_name_and_size(monkeypatch):
    page = "<html><title>Download File</title><strong>movie.rar 2.19 GB</strong></html>"
    fake = _FakeScraper(get_response=_FakeResponse(page))
    monkeypatch.setattr(hp.cloudscraper, "create_scraper", lambda: fake)

    info = hp.fetch_special_hoster_file_info_sync(
        "https://datanodes.to/f0mley3vka9k/movie.rar"
    )
    assert info["name"] == "movie.rar"
    assert info["size"] == "2.19 GB"


def test_fetch_info_only_swallows_errors(monkeypatch):
    def _boom():
        raise RuntimeError("network down")

    monkeypatch.setattr(hp.cloudscraper, "create_scraper", lambda: _boom())
    assert hp.fetch_special_hoster_file_info_sync("https://datanodes.to/x/y.rar") == {}


def test_datavaults_does_not_resubmit_a_form_that_did_not_advance(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    page = SimpleNamespace(status_code=200, text='<form><input type="hidden" name="op" value="download1"><input type="hidden" name="id" value="same"></form>', url='https://datavaults.co/same', reason='OK', headers={})
    session = SimpleNamespace(get=Mock(return_value=page), post=Mock(return_value=page), headers={}, cookies={})
    monkeypatch.setattr(hs, '_scraper', lambda *args: session)
    with pytest.raises(HosterParseError, match='진행되지 않았습니다'):
        hs.parse_datavaults_sync(page.url)
    session.get.assert_called_once()
    session.post.assert_called_once()


def test_datavaults_stops_before_post_when_access_is_refused(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    page = SimpleNamespace(status_code=403, text='file deleted', url='https://datavaults.co/same', reason='Forbidden', headers={})
    session = SimpleNamespace(get=Mock(return_value=page), post=Mock(), headers={}, cookies={})
    monkeypatch.setattr(hs, '_scraper', lambda *args: session)
    with pytest.raises(HosterParseError, match='HTTP 403'):
        hs.parse_datavaults_sync(page.url)
    session.get.assert_called_once()
    session.post.assert_not_called()


def test_multiup_mirror_choice_passes_over_mirrors_that_already_failed(monkeypatch):
    """A dead Gofile copy must not fail a file MegaUp still holds."""
    page = (
        '<form action="/fr/mirror/id" method="post">'
        '<input name="_csrf_token" value="t"></form>'
    )
    mirrors = (
        '<a namehost="gofile.io" link="https://gofile.io/d/abc"></a>'
        '<a namehost="megaup.net" link="https://megaup.net/xyz/file.rar"></a>'
    )

    class Session:
        def __init__(self):
            self.headers = {}
            self.proxies = {}

        def get(self, url, timeout):
            return SimpleNamespace(status_code=200, url=url, text=page, content=page.encode(),
                                   headers={}, encoding="utf-8", raise_for_status=lambda: None)

        def post(self, url, data, headers, timeout):
            return SimpleNamespace(status_code=200, url=url, text=mirrors, content=mirrors.encode(),
                                   headers={}, encoding="utf-8", raise_for_status=lambda: None)

    monkeypatch.setattr(hs.requests, "Session", Session)
    url = "https://multiup.io/download/id/file.rar"

    assert hs.resolve_multiup_mirror_sync(url) == "https://megaup.net/xyz/file.rar"
    assert hs.resolve_multiup_mirror_sync(url, frozenset({"megaup.net"})) == "https://gofile.io/d/abc"
    with pytest.raises(HosterParseError, match="모든 지원 미러"):
        hs.resolve_multiup_mirror_sync(url, frozenset({"gofile.io", "megaup.net"}))


def test_multiup_skips_mirrors_it_marks_invalid_and_tries_vikingfile():
    """MultiUp's own check said which copies were gone; every one it marked failed."""
    mirrors = [
        ("https://megaup.net/a/file.rar", "invalid"),
        ("https://mixdrop.ag/f/b", "invalid"),
        ("https://gofile.io/d/c", "unknown"),
        ("https://vikingfile.com/f/d", "valid"),
    ]

    names = [name for name, _, _ in hs._multiup_mirror_candidates(mirrors)]

    assert names == ["VikingFile", "Gofile"]


def test_mixdrop_missing_file_page_is_recognised_at_once():
    """The browser waited 270 s for a button on this page for each MultiUp file."""
    page = "<h2>WE ARE SORRY</h2><p>We can't find the file you are looking for.</p>"
    with pytest.raises(HosterParseError, match="파일 없음"):
        _raise_for_dead_page("MixDrop", page, 200)
