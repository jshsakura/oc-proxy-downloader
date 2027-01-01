# -*- coding: utf-8 -*-
"""The desktop app runs without Docker: no FlareSolverr, no bundled Chromium."""
import io
import types

import pytest

import main
from core import browser_solver, desktop_browser, hoster_common


class _Chromium:
    def __init__(self):
        self.options = None

    def launch(self, **options):
        self.options = options
        return "browser"


def _launch():
    chromium = _Chromium()
    desktop_browser.launch(types.SimpleNamespace(chromium=chromium))
    return chromium.options


def test_server_launch_is_unchanged(monkeypatch):
    monkeypatch.delenv("OC_DESKTOP", raising=False)
    assert _launch() == {"headless": False}


def test_desktop_launches_the_installed_browser(monkeypatch):
    monkeypatch.setenv("OC_DESKTOP", "1")
    monkeypatch.setattr(desktop_browser, "installed_browser", lambda: "/apps/chrome")
    options = _launch()
    assert options["executable_path"] == "/apps/chrome"
    assert options["headless"] is False


@pytest.mark.parametrize("path, supported", [("/apps/chrome", True), (None, False)])
def test_captcha_hosts_follow_the_installed_browser(monkeypatch, path, supported):
    monkeypatch.setenv("OC_DESKTOP", "1")
    monkeypatch.setattr(browser_solver, "installed_browser", lambda: path)
    assert browser_solver.is_browser_supported() is supported


def test_windows_finds_chrome_before_edge(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop_browser.sys, "platform", "win32")
    monkeypatch.setattr(desktop_browser, "_WINDOWS_BROWSERS", ("chrome.exe", "msedge.exe"))
    for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(tmp_path))
    (tmp_path / "msedge.exe").touch()
    assert desktop_browser.installed_browser().endswith("msedge.exe")
    (tmp_path / "chrome.exe").touch()
    assert desktop_browser.installed_browser().endswith("chrome.exe")


@pytest.mark.parametrize("desktop, setting, own", [
    ("1", "", True),
    ("1", "http://nas:8191", False),
    ("", "", False),
])
def test_own_browser_only_stands_in_for_a_missing_flaresolverr(monkeypatch, desktop, setting, own):
    monkeypatch.setenv("OC_DESKTOP", desktop)
    monkeypatch.delenv("FLARESOLVERR_URL", raising=False)
    monkeypatch.setattr(hoster_common, "get_config", lambda: {"flaresolverr_url": setting})
    monkeypatch.setattr(hoster_common, "fetch_page", lambda url, **kw: {"url": url, "status": 200, "response": "own"})

    def refuse(*args, **kwargs):
        raise ConnectionError("no FlareSolverr in this test")

    monkeypatch.setattr(hoster_common.requests, "post", refuse)
    solution = hoster_common._flaresolverr_request_get("https://example.com/f")
    assert bool(solution) is own


def test_engine_stops_when_the_app_closes_its_pipe(monkeypatch):
    server = types.SimpleNamespace(should_exit=False)
    stopped = []
    monkeypatch.setattr(main.sys, "stdin", types.SimpleNamespace(buffer=io.BytesIO(b"")))
    monkeypatch.setattr(main.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(main.os, "_exit", stopped.append)
    main.stop_with_app(server)
    assert server.should_exit is True
    assert stopped == [0]


def test_a_blank_moment_is_not_a_passed_challenge(monkeypatch):
    # The tab goes blank between the challenge and the page it was guarding.
    looks = iter([True, False, True, False, False])
    monkeypatch.setattr(desktop_browser, "_is_challenge", lambda page: next(looks))
    monkeypatch.setattr(desktop_browser, "_press_checkbox", lambda page: None)
    page = types.SimpleNamespace(wait_for_timeout=lambda ms: None, wait_for_load_state=lambda state: None)
    assert desktop_browser._wait_out_challenge(page, desktop_browser.time.monotonic() + 5) is True
    assert next(looks, "used up") == "used up"
