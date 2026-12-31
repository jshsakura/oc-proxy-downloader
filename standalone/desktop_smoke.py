"""Start the packaged desktop app and prove that it brings up its own engine.

usage: desktop_smoke.py windows|macos|linux APP_DIR

Then close the app the hard way and check that the engine does not stay behind.
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import psutil

START_TIMEOUT_SEC = 90
STOP_TIMEOUT_SEC = 20


def engines():
    found = []
    for process in psutil.process_iter(["name"]):
        if (process.info["name"] or "").startswith("ocproxy-engine"):
            found.append(process)
    return found


def engine_answer():
    """The auth status the engine reports, or None while it is not up yet."""
    for process in engines():
        try:
            ports = [c.laddr for c in process.net_connections(kind="tcp") if c.status == psutil.CONN_LISTEN]
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        for address in ports:
            assert address.ip == "127.0.0.1", f"engine is reachable from outside: {address}"
            with urllib.request.urlopen(f"http://127.0.0.1:{address.port}/api/auth/status", timeout=5) as response:
                return json.load(response)
    return None


def wait(check, seconds):
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        value = check()
        if value:
            return value
        time.sleep(1)
    return None


def main():
    target, app = sys.argv[1], Path(sys.argv[2])
    command = {
        "windows": [str(app / "ocproxy.exe")],
        "macos": [str(app / "Contents/MacOS/ocproxy")],
        "linux": ["xvfb-run", "-a", str(app / "ocproxy")],
    }[target]
    started = subprocess.Popen(command)
    status = wait(engine_answer, START_TIMEOUT_SEC)
    print("engine status:", status)
    assert status, "the app did not bring up its engine"
    assert status["authentication_enabled"], "the engine must not be open to other programs"

    tree = [p for p in psutil.Process(started.pid).children(recursive=True) if p.name().startswith("ocproxy") and not p.name().startswith("ocproxy-engine")]
    for process in tree or [psutil.Process(started.pid)]:
        process.kill()
    assert wait(lambda: not engines(), STOP_TIMEOUT_SEC), "the engine stayed behind after the app died"
    print("engine stopped with the app")


if __name__ == "__main__":
    main()
