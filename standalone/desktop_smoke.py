"""Start the packaged desktop app and prove that it brings up its own engine.

usage: desktop_smoke.py windows|macos|linux APP_DIR [SCREENSHOT.png]

Along the way it checks what only a desktop app does: a second start hands over
to the first one, and on Windows closing the window leaves the app in the tray.
Then close the app the hard way and check that the engine does not stay behind.
"""
import ctypes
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


def visible_windows(pid):
    """Top-level windows of `pid` that are on screen (Windows only)."""
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def look(handle, _):
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(ctypes.c_void_p(handle), ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(ctypes.c_void_p(handle)):
            found.append(handle)
        return True

    user32.EnumWindows(look, None)
    return found


def start_again(command):
    """A second start must bring up the first app's window and leave."""
    code = subprocess.run(command, timeout=STOP_TIMEOUT_SEC).returncode
    assert code == 0, f"the second start ended with {code}"
    print("the second start handed over to the first")


def screenshot(target, path):
    if target == "windows":
        # A copied link must show up as an offer inside the app.
        subprocess.run(["powershell", "-Command", "Set-Clipboard 'https://pixeldrain.com/u/abc123'"], check=True)
        time.sleep(4)
        script = (
            "Add-Type -AssemblyName System.Windows.Forms,System.Drawing;"
            "$b=[System.Windows.Forms.SystemInformation]::VirtualScreen;"
            "$i=New-Object System.Drawing.Bitmap $b.Width,$b.Height;"
            "[System.Drawing.Graphics]::FromImage($i).CopyFromScreen($b.Location,[System.Drawing.Point]::Empty,$b.Size);"
            f"$i.Save('{path}')"
        )
        subprocess.run(["powershell", "-Command", script], check=True)
    elif target == "macos":
        subprocess.run(["screencapture", "-x", str(path)], check=True)


def check_tray(pid, command):
    WM_CLOSE = 0x0010
    windows = visible_windows(pid)
    assert windows, "the app has no window"
    for handle in windows:
        ctypes.windll.user32.PostMessageW(ctypes.c_void_p(handle), WM_CLOSE, None, None)
    assert wait(lambda: not visible_windows(pid), STOP_TIMEOUT_SEC), "closing did not hide the window"
    time.sleep(3)
    assert psutil.pid_exists(pid) and engine_answer(), "closing the window stopped the app"
    start_again(command)
    assert wait(lambda: visible_windows(pid), STOP_TIMEOUT_SEC), "the window did not come back"
    print("the window closed to the tray and came back")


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

    # The engine answers a little before the app has loaded its first screen.
    time.sleep(8)
    if len(sys.argv) > 3:
        screenshot(target, Path(sys.argv[3]).resolve())
    if target == "windows":
        check_tray(started.pid, command)
    elif target == "macos":
        start_again(command)

    tree = [p for p in psutil.Process(started.pid).children(recursive=True) if p.name().startswith("ocproxy") and not p.name().startswith("ocproxy-engine")]
    for process in tree or [psutil.Process(started.pid)]:
        process.kill()
    assert wait(lambda: not engines(), STOP_TIMEOUT_SEC), "the engine stayed behind after the app died"
    print("engine stopped with the app")


if __name__ == "__main__":
    main()
