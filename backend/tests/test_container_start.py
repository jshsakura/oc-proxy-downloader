# -*- coding: utf-8 -*-
"""The container's start script.

On 2026-12-08 the container restarted and every browser host failed for two
weeks: /tmp kept the X lock of the previous run, so Xvfb exited at once with
"Server is already active for display 99".
"""

from pathlib import Path

import pytest

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"


@pytest.mark.skipif(not DOCKERFILE.exists(), reason="Dockerfile is not part of this checkout")
def test_stale_display_lock_is_removed_before_the_display_starts():
    script = DOCKERFILE.read_text(encoding="utf-8")

    remove_lock = script.index('rm -f "/tmp/.X${DISPLAY#:}-lock" "/tmp/.X11-unix/X${DISPLAY#:}"')
    start_display = script.index('Xvfb "$DISPLAY"')

    assert remove_lock < start_display
