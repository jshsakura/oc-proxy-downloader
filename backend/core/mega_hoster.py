# -*- coding: utf-8 -*-
"""MEGA.nz public-link resolution and streaming download.

Flow (anonymous, no account):
1. ``parse_mega_url`` pulls the file id + decryption key out of the share link
   (both the legacy ``/#!id!key`` and current ``/file/id#key`` formats).
2. ``fetch_mega_file_info`` asks MEGA's API for the temporary content URL, size
   and encrypted attributes, then derives the AES key/IV and the real filename.
3. ``MegaTransfer`` streams the encrypted bytes and AES-CTR-decrypts them on
   MEGA's chunk boundaries, verifying the chained CBC-MAC. It carries on from
   the last whole chunk after a drop or a restart.

The decryption happens entirely client-side; MEGA never sees the key. See
``mega_crypto`` for the primitives. (Algorithm ref: odwyersoftware/mega.py.)
"""

import asyncio
import os
import random
from dataclasses import dataclass
from contextlib import aclosing
from typing import AsyncIterator, Awaitable, Callable, Optional, Tuple
from urllib.parse import urlparse

import aiohttp
from Crypto.Cipher import AES
from Crypto.Util import Counter

from core.lanes import MIN_SPLIT_SIZE, SEGMENT, ordered
from core.throttle import throttle
from core.mega_crypto import (
    A32,
    a32_to_bytes,
    base64_to_a32,
    base64_url_decode,
    bytes_to_a32,
    decrypt_attr,
    get_chunks,
    unpack_file_key,
)

MEGA_API_URL = "https://g.api.mega.co.nz/cs"

# As many as MEGA's own web page opens for one file.
MEGA_LANES = 4

# Stream read timeout per socket read (the overall transfer has no total cap).
_SOCK_READ_TIMEOUT = 120
_READ_SIZE = 256 * 1024

# MEGA API error codes (negative ints). Dead = retrying is pointless; the rest
# are temporary (congestion / quota / expired URL) and worth a later retry.
MEGA_DEAD_CODES = frozenset({-9, -16})        # ENOENT (gone), EBLOCKED
MEGA_BUSY_CODES = frozenset({-3})              # EAGAIN: MEGA asks for a retry in seconds
MEGA_QUOTA_CODES = frozenset({-17})           # EOVERQUOTA — per-IP bandwidth cap
_MEGA_ERROR_TEXT = {
    -3: "일시적 혼잡 (EAGAIN)",
    -4: "요청 한도 (ERATELIMIT)",
    -6: "이 링크에 접속이 너무 많음 (ETOOMANY)",
    -8: "임시 다운로드 URL 만료 (EEXPIRED)",
    -9: "파일을 찾을 수 없음 (ENOENT)",
    -16: "차단된 파일/사용자 (EBLOCKED)",
    -17: "대역폭 한도 초과 (EOVERQUOTA)",
    -18: "일시적으로 사용 불가 (ETEMPUNAVAIL)",
}


class MegaApiError(Exception):
    """A negative MEGA API status (or a missing content URL)."""

    def __init__(self, code: int):
        self.code = code
        super().__init__(f"MEGA API 오류 {code}: {_MEGA_ERROR_TEXT.get(code, '알 수 없음')}")

    @property
    def is_dead(self) -> bool:
        return self.code in MEGA_DEAD_CODES

    @property
    def is_quota(self) -> bool:
        return self.code in MEGA_QUOTA_CODES


@dataclass(frozen=True)
class MegaFileInfo:
    download_url: str
    size: int
    name: str
    aes_key: bytes      # 16-byte AES key (already XOR-folded)
    iv: A32             # (iv0, iv1, 0, 0)
    meta_mac: A32       # (mac0, mac1) expected after decryption


def is_mega_url(url: str) -> bool:
    """True for a MEGA *file* share link (folder links return False)."""
    p = urlparse(url or "")
    host = (p.hostname or "").lower().removeprefix("www.")
    if (p.scheme not in {"http", "https"} or p.username or p.password
            or host not in {"mega.nz", "mega.co.nz", "mega.io"}):
        return False
    return "/folder/" not in p.path.lower() and not p.fragment.lower().startswith('f!')


def mega_error_message(err: MegaApiError) -> str:
    """Render a MegaApiError as text the central classifier routes to a kind."""
    if err.is_dead:
        return f"mega 파일 없음 또는 삭제됨 ({err})"
    if err.is_quota:
        return f"mega 대역폭 한도 초과 ({err})"
    return f"mega 일시 오류 ({err})"


def parse_mega_url(url: str) -> Tuple[str, str]:
    """Return ``(file_id, key)`` from a MEGA file share link.

    Raises ValueError for folder links or links missing the ``#`` key — those
    can't be downloaded anonymously by this single-file path.
    """
    url = (url or "").strip()
    p = urlparse(url)
    if ((p.hostname or "").lower().removeprefix("www.") not in {"mega.nz", "mega.co.nz", "mega.io"}
            or p.scheme not in {"http", "https"} or p.username or p.password):
        raise ValueError("MEGA 링크가 아닙니다")
    if "/folder/" in url or "/#F!" in url or "#F!" in url:
        raise ValueError("MEGA 폴더 링크는 지원하지 않습니다 (단일 파일 링크만)")

    # Current format: https://mega.nz/file/<id>#<key>
    if "/file/" in url:
        tail = url.split("/file/", 1)[1]
        if "#" not in tail:
            raise ValueError("MEGA 링크에 복호화 키(#...)가 없습니다")
        file_id, key = tail.split("#", 1)
        return file_id.split("/", 1)[0], key

    # Legacy format: https://mega.nz/#!<id>!<key>
    if "#!" in url:
        frag = url.split("#!", 1)[1]
        if "!" not in frag:
            raise ValueError("MEGA 링크에 복호화 키가 없습니다")
        file_id, key = frag.split("!", 1)
        return file_id, key

    raise ValueError("MEGA 파일 링크 형식이 아닙니다")


async def fetch_mega_file_info(
    session: aiohttp.ClientSession, file_id: str, key: str
) -> MegaFileInfo:
    """Resolve the temp download URL, size and filename for a public file."""
    seq_id = random.randint(0, 0xFFFFFFFF)
    payload = [{"a": "g", "g": 1, "p": file_id}]
    async with session.post(
        MEGA_API_URL,
        params={"id": str(seq_id)},
        json=payload,
        timeout=aiohttp.ClientTimeout(total=30),
    ) as response:
        response.raise_for_status()
        data = await response.json(content_type=None)

    # The API returns a bare negative int on a global error, or a list whose
    # first element is the file dict (or a negative int for a per-file error).
    if isinstance(data, int):
        raise MegaApiError(data)
    item = data[0]
    if isinstance(item, int):
        raise MegaApiError(item)
    if "g" not in item:
        raise MegaApiError(-9)  # no content URL → treat as not accessible

    aes_key, iv, meta_mac = unpack_file_key(base64_to_a32(key))
    attribs = decrypt_attr(base64_url_decode(item["at"]), aes_key)
    return MegaFileInfo(
        download_url=item["g"],
        size=int(item["s"]),
        name=attribs.get("n") or file_id,
        aes_key=a32_to_bytes(aes_key),
        iv=iv,
        meta_mac=meta_mac,
    )


class _ChainedCbcMac:
    """MEGA's file MAC: a CBC-MAC per chunk, chained through a second CBC pass."""

    def __init__(self, aes_key: bytes, iv: A32):
        self._key = aes_key
        self._block_iv = a32_to_bytes((iv[0], iv[1], iv[0], iv[1]))
        self._chain = AES.new(aes_key, AES.MODE_CBC, b"\0" * 16)
        self._mac = b"\0" * 16

    def update(self, chunk: bytes) -> None:
        # One call for the whole chunk: a call per 16-byte block held the event
        # loop for a visible moment on every megabyte.
        padded = chunk + b"\0" * (-len(chunk) % 16)
        block_mac = AES.new(self._key, AES.MODE_CBC, self._block_iv).encrypt(padded)[-16:]
        self._mac = self._chain.encrypt(block_mac)

    def result(self) -> A32:
        m = bytes_to_a32(self._mac)
        return (m[0] ^ m[1], m[2] ^ m[3])


class MegaStreamCut(IOError):
    """The body ended before the file did."""


class MegaIntegrityError(IOError):
    """Every byte arrived, but they are not the file the link describes."""


class MegaTransfer:
    """One file on its way to disk, kept across reconnects.

    The MAC covers the whole file in order, so picking up in the middle needs the
    state for everything before it. Within one run that state simply stays here;
    after a restart ``load`` rebuilds it from the ``.part``.
    """

    def __init__(self, info: MegaFileInfo, dest_path: str, lanes: int = 1):
        self.lanes = lanes
        self.info = info
        self.dest_path = dest_path
        self._chunks = list(get_chunks(info.size))
        self.restart()

    def restart(self) -> None:
        """Forget everything on disk and begin at byte zero."""
        self.done = 0
        self.reused = 0
        self._index = 0
        self._mac = _ChainedCbcMac(self.info.aes_key, self.info.iv)

    def load(self, is_cancelled: Callable[[], bool] = lambda: False) -> None:
        """Take over the whole chunks of an earlier run. Blocking: use a thread."""
        if not self.dest_path.endswith(".part") or not os.path.exists(self.dest_path):
            return
        with open(self.dest_path, "rb") as part:
            for _offset, length in self._chunks:
                plain = part.read(length)
                if len(plain) != length or is_cancelled():
                    break
                self._mac.update(plain)
                self._index += 1
                self.done += length
        self.reused = self.done

    def _cipher(self):
        start = ((self.info.iv[0] << 32) + self.info.iv[1]) << 64
        # Chunks begin on a block boundary, so the counter is a plain division.
        return AES.new(self.info.aes_key, AES.MODE_CTR,
                       counter=Counter.new(128, initial_value=start + self.done // 16))

    async def run(
        self,
        session: aiohttp.ClientSession,
        on_progress: Optional[Callable[[int, int], Awaitable[None]]] = None,
        is_cancelled: Callable[[], bool] = lambda: False,
    ) -> int:
        """Fetch what is missing. Safe to call again after a dropped connection."""
        if self.done < self.info.size:
            await self._fetch(session, on_progress, is_cancelled)
        if self._mac.result() != tuple(self.info.meta_mac):
            # A wrong key or damaged ciphertext can produce a full-length file.
            # Keep its partial file for inspection, but never call it complete.
            raise MegaIntegrityError("MEGA 파일 무결성 검증 실패 (MAC 불일치; 부분 파일 보존)")
        return self.done

    async def _request(self, session, start: int, end: int) -> AsyncIterator[bytes]:
        size = self.info.size
        url = self.info.download_url
        if (start, end) != (0, size):
            # MEGA's own clients name the range in the path, not in a header.
            url = f"{url}/{start}-{end - 1}"
        async with session.get(
            url,
            timeout=aiohttp.ClientTimeout(total=None, connect=60, sock_read=_SOCK_READ_TIMEOUT),
        ) as response:
            try:
                response.raise_for_status()
            except aiohttp.ClientResponseError as error:
                if error.status == 509:  # the bandwidth quota of this IP is spent
                    raise MegaApiError(-17) from error
                raise
            if (start, end) != (0, size) and response.headers.get("Content-Length") != str(end - start):
                raise MegaStreamCut("MEGA 이어받기 위치가 다릅니다: 전송이 중간에 끊겼습니다")
            while part := await response.content.read(_READ_SIZE):
                yield part

    def _parts(self):
        """Whole MAC chunks joined into pieces worth a request of their own."""
        start = end = self.done
        for offset, length in self._chunks[self._index:]:
            end = offset + length
            if end - start >= SEGMENT:
                yield start, end
                start = end
        if end > start:
            yield start, end

    async def _fetch(self, session, on_progress, is_cancelled) -> None:
        size = self.info.size
        if self.lanes > 1 and size - self.done >= MIN_SPLIT_SIZE:
            stream = ordered(
                list(self._parts()), lambda start, end: self._request(session, start, end), self.lanes)
        else:
            stream = self._request(session, self.done, size)
        cipher = self._cipher()
        held = bytearray()
        async with aclosing(stream) as body:
            with open(self.dest_path, "r+b" if self.done else "wb") as out:
                out.seek(self.done)
                out.truncate()
                async for data in body:
                    if is_cancelled():
                        raise asyncio.CancelledError()
                    held += data
                    while self._index < len(self._chunks) and len(held) >= self._chunks[self._index][1]:
                        length = self._chunks[self._index][1]
                        plain = cipher.decrypt(bytes(held[:length]))
                        del held[:length]
                        out.write(plain)
                        self._mac.update(plain)
                        self._index += 1
                        self.done += length
                        await throttle.wait(length)
                        if on_progress:
                            await on_progress(self.done, size)
        if self.done < size:
            raise MegaStreamCut(f"MEGA 전송이 중간에 끊겼습니다: {self.done + len(held)}/{size}")
