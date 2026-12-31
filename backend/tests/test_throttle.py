# -*- coding: utf-8 -*-
"""The speed limit is shared by every transfer and can be lifted at any time."""
import asyncio
import time

import pytest

from core.hoster_labels import supported_domains
from core.throttle import Throttle

MB = 1024 * 1024


async def _transfer(throttle, size, chunk=8192):
    for _ in range(size // chunk):
        await throttle.wait(chunk)


def _seconds(throttle, sizes):
    async def run():
        await asyncio.gather(*(_transfer(throttle, size) for size in sizes))

    started = time.monotonic()
    asyncio.run(run())
    return time.monotonic() - started


@pytest.mark.parametrize("sizes", [(2 * MB,), (MB, MB)])
def test_transfers_share_one_limit(sizes):
    throttle = Throttle()
    throttle.set_limit_mb(4)
    assert 0.4 < _seconds(throttle, sizes) < 0.9


@pytest.mark.parametrize("value", [0, None, "", "abc", -1])
def test_anything_but_a_positive_number_means_no_limit(value):
    throttle = Throttle()
    throttle.set_limit_mb(1)
    throttle.set_limit_mb(value)
    assert _seconds(throttle, (4 * MB,)) < 0.2


def test_supported_domains_cover_registry_and_special_hosts():
    domains = supported_domains()
    assert {"1fichier.com", "mega.nz", "gofile.io", "pixeldrain.com"} <= set(domains)
    assert not any(d.startswith("www.") for d in domains)
