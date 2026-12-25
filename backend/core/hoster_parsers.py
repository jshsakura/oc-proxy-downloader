# -*- coding: utf-8 -*-
"""Registry + dispatch for special file hosts (everything but 1fichier).

Routes a host page to its resolver in ``core.hoster_sites`` via a data-driven
registry, and exposes the public entry points the download core imports. Shared
primitives live in ``core.hoster_common``.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Dict, Optional

import cloudscraper  # noqa: F401 -- re-exported so tests can patch hp.cloudscraper
import requests  # noqa: F401 -- re-exported so tests can patch hp.requests
from bs4 import BeautifulSoup

# Primitives used here, plus names re-exported to external importers
# (simple_parser, ouo_unwrap_service, download_core) and to tests via ``hp.<name>``.
from core.hoster_common import (
    HosterParseError,
    _cloudflare_challenge_seen,
    _extract_title_filename,  # noqa: F401 -- re-exported for tests
    _flaresolverr_request_get,  # noqa: F401 -- re-exported for tests
    _get_page_with_flaresolverr,
    _host,
    _response_text,
    _scraper,
    get_flaresolverr_context_for_url,  # noqa: F401 -- re-exported (external + tests)
    get_flaresolverr_cookies_for_url,  # noqa: F401 -- re-exported for tests
    resolve_flaresolverr_url,  # noqa: F401 -- re-exported (ouo_unwrap_service)
)
# parse_* resolvers land in this module's globals() so the registry can dispatch
# to them by name (late binding); the __all__ in hoster_sites limits the star.
from core.hoster_sites import *  # noqa: F403
from core.hoster_sites import BUNKR_HOSTS, _extract_megaup_file_info
from core import hoster_legacy_sites as legacy
from core.generic_links import parse_google_drive_sync
from core.host_policy import BUZZHEAVIER_DOMAINS, VIKINGFILE_DOMAINS, http_failure_message
from core.buzzheavier import _extract_buzzheavier_info, parse_buzzheavier_sync  # noqa: F401 -- registry targets
# info_extract targets are also resolved via globals() by HOSTER_REGISTRY:
from core.browser_solver import (
    BROWSER_REQUIRED_HOSTS,
    BROWSER_UNSUPPORTED_MESSAGE,
    is_browser_supported,
)
from core.hoster_sites import (  # noqa: F401
    _extract_akirabox_info,
    _extract_datavaults_info,
    _extract_datanodes_file_info,
    _extract_mediafire_file_info,
    _extract_multiup_file_info,
    _extract_vikingfile_info,
)


def _multiup_info_from_page(url: str, html_text: str) -> Dict[str, str]:
    return _extract_multiup_file_info(html_text, url)


def is_special_hoster_url(url: str) -> bool:
    # SPECIAL_HOSTS is derived from HOSTER_REGISTRY near the bottom of this module;
    # resolved at call time, so the forward reference is fine.
    return _spec_for_url(url) is not None


def should_preserve_original_url(url: str) -> bool:
    """Whether retry/debug flows should keep the original page URL."""
    return is_special_hoster_url(url)


def requires_direct_hoster_session(url: str) -> bool:
    """Special host tokens must use the same route as their file transport.

    The special-host streaming method uses direct egress. Proxying only the
    parser can issue an IP-bound address which the subsequent GET cannot use.
    """
    spec = _spec_for_url(url)
    return spec is not None


# ---------------------------------------------------------------------------
# Registry — the single source of truth for special-host dispatch
# ---------------------------------------------------------------------------

def _megaup_info_from_page(url: str, html_text: str) -> Dict[str, str]:
    soup = BeautifulSoup(html_text or "", "html.parser")
    return _extract_megaup_file_info(soup, url, html_text)


@dataclass(frozen=True)
class HosterSpec:
    """One resolvable file host.

    ``parse`` / ``info_extract`` are the *names* of module-level functions, not
    the objects — they are resolved via ``globals()`` at dispatch time so that
    tests (and callers) can monkeypatch the module-level parser and still have
    the registry pick up the replacement (late binding).

    ``parse(url, proxies)`` resolves the real download link. ``info_extract``,
    when set, reads just the name/size from a single page GET's HTML — used for
    the lightweight queue-time prefetch. Leave it ``None`` for hosts whose info
    cannot be read from a plain server-side GET (IP-gated APIs, per-request
    tokens, etc.); the full parser is always the source of truth.
    """

    name: str
    hostnames: tuple
    parse: str
    info_extract: Optional[str] = None


HOSTER_REGISTRY = (
    HosterSpec("Google Drive", ("drive.google.com", "drive.usercontent.google.com", "docs.google.com"), "parse_google_drive_sync"),
    HosterSpec("MultiUp", ("multiup.io",), "parse_multiup_sync", "_multiup_info_from_page"),
    HosterSpec(
        "MixDrop",
        (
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
        ),
        "parse_mixdrop_sync",
    ),
    HosterSpec("MegaUp", ("megaup.net",), "parse_megaup_sync", "_megaup_info_from_page"),
    HosterSpec("DataNodes", ("datanodes.to",), "parse_datanodes_sync", "_extract_datanodes_file_info"),
    HosterSpec("GoFile", ("gofile.io",), "parse_gofile_sync"),
    HosterSpec("Send.now", ("send.now",), "legacy.parse_sendnow_sync"),
    HosterSpec("MediaFire", ("mediafire.com",), "parse_mediafire_sync", "_extract_mediafire_file_info"),
    HosterSpec("Pixeldrain", ("pixeldrain.com",), "parse_pixeldrain_sync"),
    HosterSpec("Bunkr", BUNKR_HOSTS, "parse_bunkr_sync"),
    HosterSpec("VikingFile", VIKINGFILE_DOMAINS, "parse_vikingfile_sync", "_extract_vikingfile_info"),
    HosterSpec("Buzzheavier", BUZZHEAVIER_DOMAINS, "parse_buzzheavier_sync", "_extract_buzzheavier_info"),
    HosterSpec("AkiraBox", ("akirabox.com", "akirabox.to"), "parse_akirabox_sync", "_extract_akirabox_info"),
    HosterSpec("Rootz", ("rootz.so",), "parse_rootz_sync"),
    HosterSpec("DataVaults", ("datavaults.co",), "parse_datavaults_sync", "_extract_datavaults_info"),
    *(HosterSpec(site.name, site.domains[:2] if key == "tusfiles" else site.domains[:1] if key == "clickndownload" else tuple(h for h in site.domains if h != "clickndownload.org") if key == "clicknupload" else site.domains,
                f"legacy.parse_{key}_sync") for key, site in legacy.SITES.items() if key != "sendnow"),
)


def _expand_www(hostnames: tuple) -> set:
    """A host and its www. alias both route to the same spec."""
    expanded = set()
    for host in hostnames:
        expanded.add(host)
        expanded.add(f"www.{host}")
    return expanded


_HOST_TO_SPEC = {
    host: spec for spec in HOSTER_REGISTRY for host in _expand_www(spec.hostnames)
}
SPECIAL_HOSTS = frozenset(_HOST_TO_SPEC)
# Hosts whose name/size can be read from a single page GET (see HosterSpec).
_INFO_ONLY_HOSTS = frozenset(
    host for host, spec in _HOST_TO_SPEC.items() if spec.info_extract is not None
)


def _spec_for_url(url):
    host = _host(url)
    spec = _HOST_TO_SPEC.get(host)
    if spec is None and re.fullmatch(r"www\d+\.zippyshare\.com", host):
        spec = _HOST_TO_SPEC.get("zippyshare.com")
    return spec


def parse_special_hoster_sync(
    url: str, password: Optional[str] = None, proxies: Optional[Dict[str, str]] = None
) -> Dict[str, object]:
    """Resolve a special host page into the download-core parse_result shape."""
    spec = _spec_for_url(url)
    if spec is None:
        raise HosterParseError("지원하지 않는 호스팅 사이트")
    # Hosts that always end at a captcha are refused up front on builds without a
    # browser. Discovering it mid-parse still failed, but only after a page fetch
    # and a form POST that could never lead anywhere.
    if _host(url).removeprefix("www.") in BROWSER_REQUIRED_HOSTS and not is_browser_supported():
        raise HosterParseError(BROWSER_UNSUPPORTED_MESSAGE)
    resolver = getattr(legacy, spec.parse.split(".", 1)[1]) if spec.parse.startswith("legacy.") else globals()[spec.parse]
    return resolver(url, proxies=proxies)


def fetch_special_hoster_file_info_sync(
    url: str, proxies: Optional[Dict[str, str]] = None
) -> Dict[str, str]:
    """Fetch only the filename/size of a special-host page (no link resolution).

    A lightweight GET after host admission. Returns ``{}`` for unsupported
    info reads or extraction failures. An explicit HTTP 429 propagates so the
    caller pauses the host queue instead of immediately making a full parse.
    """
    spec = _spec_for_url(url)
    if spec is None or spec.info_extract is None:
        return {}
    try:
        scraper = _scraper(proxies)
        response = scraper.get(url, timeout=30)
        if response.status_code == 429:
            raise HosterParseError(http_failure_message(
                response.status_code, response.reason, response.headers
            ))
        text = _response_text(response)
        if _cloudflare_challenge_seen(response, text):
            fs_page = _get_page_with_flaresolverr(url, proxies=proxies)
            if fs_page:
                text, _, url = fs_page
        return globals()[spec.info_extract](url, text)
    except HosterParseError:
        raise
    except Exception as exc:
        print(f"[WARNING] 특수 호스터 정보 사전조회 실패({_host(url)}): {exc}")
        return {}
