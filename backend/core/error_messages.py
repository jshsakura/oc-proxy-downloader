# -*- coding: utf-8 -*-
"""Translate download/parse failure causes into user-friendly messages + classify them.

The raw exception message alone (e.g. ``HTTP 404: Not Found``) does not tell an
ordinary user what went wrong or what to do, so known error patterns are
classified and normalized into the following format::

    [<stage>] <cause summary> (<raw message>)
    Action: <what the user can do>

In addition, each failure is tagged with a ``kind`` label so that pointless
batch/single retries can be skipped and a different cooldown can be applied per
kind.

Classification (kind) values:

- ``dead``: a definitive failure where 1fichier states in the body that the file
  was deleted/reported/does not exist. Retrying yields the same result. Can be
  pinned permanently from a single observation.
- ``auth_required``: cannot pass without logging into a 1fichier account.
- ``rate_limited``: explicit wait requirement (429, "you must wait", free-quota
  exceeded notice). If ``retry_after_seconds`` is set, it auto-retries after that
  time.
- ``cloudflare``: failed to bypass the Cloudflare challenge. Recoverable by
  waiting / switching network.
- ``proxy_blocked``: VPS/VPN/Professional infrastructure block. May pass on a
  different proxy or a residential line.
- ``blocked``: an explicit host/network refusal confirmed by a response marker.
  A missing form or parser extraction failure alone is not proof of a block.
- ``transient``: network/timeout/5xx/one-off 404·410 cases. Exponential backoff.
- ``unknown``: classification failed. Quarantined after accumulated attempts.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
import json
from pathlib import Path
import random
import re
from typing import List, Optional, Tuple
from core.host_policy import host_key_for_url


@lru_cache(maxsize=24)
def _failure_locale(language: str) -> dict:
    """Read the UI locale without depending on startup's translation cache."""
    if not re.fullmatch(r"[A-Za-z]{2,3}(?:-[A-Za-z]{2,3})?", language or ""):
        language = "en"
    path = Path(__file__).resolve().parents[1] / "locales" / f"{language}.json"
    if not path.is_file():
        path = path.with_name("en.json")
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _failure_phrase(language: str, key: str) -> str:
    return _failure_locale(language).get(key) or _failure_locale("en").get(key) or key


def _failure_host(raw: str) -> str:
    for label in ("1fichier", "DataVaults", "MultiUp", "GoFile", "Gofile", "Rootz", "AkiraBox", "MixDrop", "MegaUp", "DataNodes", "Rapidgator", "Send.now", "Pixeldrain", "MediaFire", "Bunkr", "VikingFile"):
        if raw.lower().startswith(label.lower()):
            return "GoFile" if label == "Gofile" else label
    return ""


def _multiup_mirror_reasons(raw: str, language: str) -> str:
    """Summarize nested failures without exposing raw parser responses."""
    if not raw.lower().startswith("multiup 모든 지원 미러 실패 ("):
        return ""
    body = raw.partition("(")[2].removesuffix(")")
    lines = []
    allowed = {"gofile": "GoFile", "megaup": "MegaUp", "mixdrop": "MixDrop"}
    for part in body.split("; ")[:3]:
        label, separator, detail = part.partition(": ")
        canonical = allowed.get(label.strip().lower())
        if not separator or not canonical:
            continue
        classified = classify_error("파싱", detail)
        reason = classified.summary if language == "ko" else _failure_phrase(language, f"kind_{classified.kind}")
        lines.append(f"{canonical}: {reason}")
    return "\n" + "\n".join(lines) if lines else ""


# kind constants
KIND_DEAD = "dead"
KIND_SOURCE_UNCONFIRMED = "source_unconfirmed"
KIND_AUTH_REQUIRED = "auth_required"
KIND_RATE_LIMITED = "rate_limited"
KIND_DAILY_QUOTA = "daily_quota"
KIND_SLOT_BUSY = "slot_busy"
KIND_BROWSER_PARSE = "browser_parse"
KIND_CLOUDFLARE = "cloudflare"
KIND_PROXY_BLOCKED = "proxy_blocked"
KIND_BLOCKED = "blocked"
KIND_TRANSIENT = "transient"
# Not a failure: the link is waiting its turn in a per-site queue. Kept apart from
# TRANSIENT so queueing never spends the retry budget a real failure needs.
KIND_QUEUED = "queued"
KIND_UNKNOWN = "unknown"

# Retry policy — referenced by `_compute_next_retry_at`.
# (Simple constants for dict comparison: KIND → backoff seconds)
# A transport failure gets one delayed automatic attempt. Host refusals get
# none; their queue cooldown is tracked separately from retry scheduling.
_TRANSIENT_BACKOFF = (1800,)

# Every wait is spread by up to this fraction of itself. Without it a batch of
# downloads that failed together — a host hiccup, a bulk restart — wakes at the
# same instant and arrives as one synchronised burst, which reads exactly like
# an attack from the host's side.
_JITTER_RATIO = 0.25
_UNKNOWN_MAX_ATTEMPTS = 1  # unknown responses are quarantined on first observation
_TRANSIENT_MAX_ATTEMPTS = len(_TRANSIENT_BACKOFF)
_ATTEMPTS_RING_SIZE = 5  # attempts_json ring-buffer length

# Auto-retry ceiling per recoverable kind. Once a failure has accumulated this
# many attempts without success, `_compute_next_retry_at` returns None so the
# background sweeper stops re-running it forever. The download stays 'failed'
# with a note; a manual "다시 받기" resets attempt_count and grants a fresh budget.
# Kinds NOT listed here (DEAD / AUTH_REQUIRED / unknown_terminal) are already
# terminal and never auto-retry; UNKNOWN is bounded separately by
# `_UNKNOWN_MAX_ATTEMPTS` (quarantine → unknown_terminal). DAILY_QUOTA is left
# out on purpose: the quota belongs to the IP, not the link, and it always
# resets, so giving up on a link after two spent days only strands it.
# A known refusal is never probed automatically again. Retrying a block page,
# proxy rejection, or Cloudflare challenge from the same machine is more likely
# to extend the block than clear it. Genuine transport failures get one retry
# after at least thirty minutes; an explicit rate-limit gets no auto retry.
_MAX_AUTO_RETRY_ATTEMPTS = {
    KIND_SOURCE_UNCONFIRMED: 1,
    KIND_TRANSIENT: 2,  # initial request + one retry after at least 30 minutes
    KIND_RATE_LIMITED: 1,  # wait for manual retry; host cooldown is persisted separately
    # 1fichier's busy page itself says to wait for a slot. Three waits of one,
    # two and four hours, one request each, then hand back to the user.
    KIND_SLOT_BUSY: 4,
    KIND_BROWSER_PARSE: 1,  # repeated captcha solves can trigger a host block
    KIND_CLOUDFLARE: 1,
    KIND_PROXY_BLOCKED: 1,
    KIND_BLOCKED: 1,
}

_NO_AUTOMATIC_RETRY_KINDS = frozenset({
    KIND_CLOUDFLARE,
    KIND_PROXY_BLOCKED,
    KIND_BLOCKED,
})


@dataclass(frozen=True)
class ClassifiedError:
    stage: str  # "파싱" (parse) | "다운로드" (download)
    summary: str  # Korean cause summary
    action: str  # action for the user to take
    raw: str  # raw message
    kind: str = KIND_UNKNOWN
    # True if the failure is confirmed by a body marker — can be pinned
    # permanently from a single observation.
    # HTTP-code-based inference is False (a single observation is insufficient).
    definitive: bool = False
    # Explicitly known wait time (seconds). Populated only when 1fichier returns
    # "you must wait N seconds" in the body. None otherwise.
    retry_after_seconds: Optional[int] = None

    def to_user_message(self, language: str = "ko") -> str:
        if language == "en" and self.raw.lower().startswith("datavaults 무료 다운로드에 recaptcha v2"):
            return (
                "[Parsing failed] DataVaults requires human reCAPTCHA v2 verification for free downloads.\n"
                "Action: Automatic retry is disabled. Complete verification on the site or use another mirror."
            )
        if language == "en" and self.raw.lower().startswith("multiup 모든 지원 미러 실패"):
            return (
                "[Parsing failed] All supported MultiUp mirrors failed."
                + _multiup_mirror_reasons(self.raw, language) + "\n"
                "Action: Check each mirror's reason. Automatic retry is disabled."
            )
        if language == "en" and self.raw.lower().startswith("gofile 웹 인증 토큰 거부"):
            return (
                "[Parsing failed] GoFile rejected the website token.\n"
                "Action: GoFile may have changed its token. Update the downloader; automatic retry is disabled."
            )
        if language == "en" and self.raw.lower().startswith("gofile 무료 조회 속도 제한"):
            return (
                "[Parsing failed] GoFile has limited free metadata requests.\n"
                "Action: Wait before a manual retry. Automatic retry is disabled."
            )
        if self.raw.lower().startswith("rootz: 파일이 비활성 상태입니다 (deleted)") and language == "en":
            return (
                "[Parsing failed] The Rootz API reported the file status as 'deleted'.\n"
                "Action: The link remains selectable. Automatic retry is disabled."
            )
        if self.raw.lower().startswith("rootz:") and language == "en":
            return (
                "[Parsing failed] Rootz refused to provide this file's download link.\n"
                "Action: Automatic retry is disabled. Check the link in a browser "
                "or use another mirror."
            )
        if "akirabox storage unavailable" in self.raw.lower() and language == "en":
            return (
                "[Download failed] AkiraBox issued a link, but its file server refused the download (403). "
                "File deletion and the reason for refusal are unconfirmed.\n"
                "Action: Automatic retry is disabled. Use a mirror of the same file; the original link is preserved."
            )
        if self.kind == KIND_SLOT_BUSY and language in {"ko", "en"}:
            return _slot_busy_message(self.stage, language, will_retry=False)
        if language == "ko":
            return f"[{self.stage} 실패] {self.summary}" + _multiup_mirror_reasons(self.raw, language) + f"\n조치: {self.action}"

        # Existing locale files already translate every failure kind. Additional
        # cause/action keys below cover cases where a kind alone is misleading
        # (human captcha, multi-file folder, unsupported host). Never expose the
        # internal exception text or parser tokens in a user-facing message.
        lowered = self.raw.lower()
        if "recaptcha" in lowered or "turnstile" in lowered:
            cause_key = "failure_cause_human"
        elif "폴더에 파일이 여러 개" in lowered:
            cause_key = "failure_cause_multiple"
        elif "지원하지" in lowered or "미지원" in lowered:
            cause_key = "failure_cause_unsupported"
        elif "디스크 용량이 부족" in lowered or "no space left" in lowered:
            cause_key = "disk_full_error"
        else:
            cause_key = f"kind_{self.kind}"
        cause = _failure_phrase(language, cause_key)
        host = _failure_host(self.raw)
        if host:
            cause = f"{host}: {cause}"
        action_key = (
            "failure_action_wait" if self.kind in {KIND_DAILY_QUOTA, KIND_RATE_LIMITED, KIND_QUEUED, KIND_SLOT_BUSY}
            else "failure_action_retry" if self.kind in {KIND_TRANSIENT, KIND_UNKNOWN}
            else "failure_action_manual"
        )
        title = _failure_phrase(language, "download_failed")
        action = _failure_phrase(language, action_key)
        return f"{title}: {cause}" + _multiup_mirror_reasons(self.raw, language) + f"\n{action}"


# Classification rules — the first matching entry from the top is used. Keywords
# are matched as lowercase substrings.
# Format: (keyword, summary, action, kind, definitive)
#
# Ordering principles:
#   1. Definitive body-marker reasons (definitive=True) come first — so the exact
#      reason is caught even if it happens to co-occur in an HTTP-code string.
#   2. Then 1fichier's own block messages (the Korean prefix the parser raises).
#   3. Finally, generic HTTP/network patterns.
_RULES: Tuple[Tuple[str, str, str, str, bool], ...] = (
    # --- this machine, not the host ---
    ("디스크 용량이 부족", "저장할 디스크의 공간이 모자랍니다",
     "공간을 비운 뒤 다시 받기를 누르세요. 받아 둔 부분부터 이어받습니다.",
     KIND_UNKNOWN, False),
    ("no space left", "저장할 디스크의 공간이 모자랍니다",
     "공간을 비운 뒤 다시 받기를 누르세요. 받아 둔 부분부터 이어받습니다.",
     KIND_UNKNOWN, False),
    ("[winerror 112]", "저장할 디스크의 공간이 모자랍니다",
     "공간을 비운 뒤 다시 받기를 누르세요. 받아 둔 부분부터 이어받습니다.", KIND_UNKNOWN, False),
    # --- the save location itself; the codes only appear in local file errors ---
    ("[errno 2]", "저장 위치를 찾을 수 없습니다",
     "드라이브가 연결되어 있는지, 설정의 저장 위치가 맞는지 확인한 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[errno 19]", "저장 위치를 찾을 수 없습니다",
     "드라이브가 연결되어 있는지, 설정의 저장 위치가 맞는지 확인한 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 2]", "저장 위치를 찾을 수 없습니다",
     "드라이브가 연결되어 있는지, 설정의 저장 위치가 맞는지 확인한 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 3]", "저장 위치를 찾을 수 없습니다",
     "드라이브가 연결되어 있는지, 설정의 저장 위치가 맞는지 확인한 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 21]", "저장 위치를 찾을 수 없습니다",
     "드라이브가 연결되어 있는지, 설정의 저장 위치가 맞는지 확인한 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[errno 13]", "저장 위치에 쓸 수 없습니다",
     "폴더의 쓰기 권한을 확인하거나 설정에서 다른 저장 위치를 고른 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[errno 30]", "저장 위치에 쓸 수 없습니다",
     "폴더의 쓰기 권한을 확인하거나 설정에서 다른 저장 위치를 고른 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 5]", "저장 위치에 쓸 수 없습니다",
     "폴더의 쓰기 권한을 확인하거나 설정에서 다른 저장 위치를 고른 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 19]", "저장 위치에 쓸 수 없습니다",
     "폴더의 쓰기 권한을 확인하거나 설정에서 다른 저장 위치를 고른 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 32]", "다른 프로그램이 파일을 쓰고 있습니다",
     "백신이나 동영상 프로그램이 파일을 놓은 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 33]", "다른 프로그램이 파일을 쓰고 있습니다",
     "백신이나 동영상 프로그램이 파일을 놓은 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[errno 36]", "파일 이름이 이 디스크에 저장하기에 너무 깁니다",
     "설정에서 경로가 더 짧은 저장 위치를 고른 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[errno 63]", "파일 이름이 이 디스크에 저장하기에 너무 깁니다",
     "설정에서 경로가 더 짧은 저장 위치를 고른 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 206]", "파일 이름이 이 디스크에 저장하기에 너무 깁니다",
     "설정에서 경로가 더 짧은 저장 위치를 고른 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[errno 27]", "파일이 이 디스크가 담을 수 있는 크기보다 큽니다",
     "FAT32 디스크는 4GB 까지만 담습니다. 설정에서 다른 저장 위치를 고르세요.", KIND_UNKNOWN, False),
    ("[winerror 223]", "파일이 이 디스크가 담을 수 있는 크기보다 큽니다",
     "FAT32 디스크는 4GB 까지만 담습니다. 설정에서 다른 저장 위치를 고르세요.", KIND_UNKNOWN, False),
    ("[errno 5]", "저장 장치가 오류를 냈습니다",
     "디스크와 연결선을 점검한 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 23]", "저장 장치가 오류를 냈습니다",
     "디스크와 연결선을 점검한 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("[winerror 1117]", "저장 장치가 오류를 냈습니다",
     "디스크와 연결선을 점검한 뒤 다시 받기를 누르세요.", KIND_UNKNOWN, False),
    ("이름을 바꾸지 못했습니다", "파일은 다 받았지만 이름을 바꾸지 못했습니다",
     "백신이나 다른 프로그램이 파일을 쓰고 있는지 확인하세요. 다시 시도하면 새로 받지 않고 마무리만 합니다.",
     KIND_TRANSIENT, False),
    # Composite mirror errors must be classified before their nested host
    # messages. A dead GoFile/MegaUp mirror does not make every MultiUp mirror
    # dead, and the user needs the full per-mirror explanation.
    ("multiup 모든 지원 미러 실패",
     "MultiUp의 지원 미러에서 다운로드 주소를 얻지 못했습니다",
     "표시된 미러별 원인을 확인하세요. 같은 미러들을 자동으로 다시 조회하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("datavaults 무료 다운로드에 recaptcha v2",
     "DataVaults가 무료 다운로드에 사람 확인을 요구합니다",
     "자동 재시도하지 않습니다. 사이트에서 직접 확인을 마치거나 다른 미러를 사용하세요.",
     KIND_AUTH_REQUIRED, True),
    ("rapidgator 무료 다운로드 시간당 한도",
     "Rapidgator 무료 다운로드 시간당 한도에 도달했습니다",
     "무료 회원은 120분에 파일 하나입니다. 대기시간이 지난 뒤 다시 받으세요.",
     KIND_RATE_LIMITED, True),
    ("rapidgator는 대기시간/captcha/계정 제약",
     "Rapidgator 무료 다운로드 절차를 현재 처리할 수 없습니다",
     "같은 링크를 자동 재시도하지 않습니다. 다른 미러를 사용하세요.",
     KIND_AUTH_REQUIRED, True),
    ("pixeldrain 파일 없음 또는 삭제됨",
     "Pixeldrain 페이지가 '파일 없음'이라고 표시했습니다",
     "다른 파일 링크를 사용하세요.", KIND_DEAD, True),
    ("호스터 페이지 http 404 (삭제 여부 미확인)",
     "호스터 페이지가 404를 반환했지만 파일 삭제는 확인되지 않았습니다",
     "자동 재시도하지 않습니다. 브라우저에서 링크를 확인한 뒤 수동으로 다시 시도하세요.",
     KIND_SOURCE_UNCONFIRMED, False),
    ("gofile 폴더에 다운로드할 파일이 없음",
     "GoFile 폴더에 다운로드할 파일이 없습니다",
     "폴더 내용을 확인하세요. 자동 재시도하지 않습니다.", KIND_DEAD, True),
    ("multiup에 자동 다운로드 가능한 미러가 없음",
     "MultiUp에 현재 처리할 수 있는 미러가 없습니다",
     "표시된 미러를 확인하거나 다른 링크를 사용하세요. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("multiup 미러 목록 폼을 찾을 수 없음",
     "MultiUp 미러 목록을 읽지 못했습니다",
     "사이트 화면이 바뀌었을 수 있습니다. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("terabox 공유의 파일은 이미 모두 목록에",
     "이 공유의 파일은 이미 모두 목록에 있습니다",
     "받아야 할 파일이 있으면 해당 줄을 다시 시도하세요. 이 줄은 지워도 됩니다.",
     KIND_BROWSER_PARSE, False),
    ("terabox 공유 파일이 너무 많",
     "TeraBox 공유 파일이 너무 많아 한 번에 등록하지 못했습니다",
     "폴더를 나누어 공유하세요. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("terabox 공유에서 이 파일을 찾지",
     "TeraBox 공유에서 이 파일이 사라졌습니다",
     "공유 링크를 다시 등록하세요. 자동 재시도하지 않습니다.",
     KIND_DEAD, False),
    ("gofile 폴더에 파일이 여러 개",
     "GoFile 폴더에 파일이 여러 개라 대상을 고를 수 없습니다",
     "개별 파일 링크를 사용하세요. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("pixeldrain 리스트(앨범) 링크는 지원하지 않음",
     "Pixeldrain 앨범은 단일 파일 다운로드 대상이 아닙니다",
     "앨범 안의 개별 파일 링크(/u/)를 사용하세요.", KIND_BROWSER_PARSE, False),
    ("gofile 콘텐츠 조회 실패",
     "GoFile API가 알 수 없는 상태를 반환했습니다",
     "응답 상태를 확인하세요. 자동 재시도하지 않습니다.", KIND_BROWSER_PARSE, False),
    ("gofile 게스트 토큰 발급 실패",
     "GoFile 게스트 토큰을 받지 못했습니다",
     "GoFile 상태를 확인하세요. 자동 재시도하지 않습니다.", KIND_BROWSER_PARSE, False),
    ("호스팅 페이지 파싱 시간 초과",
     "호스팅 페이지 파싱 시간이 초과되었습니다",
     "실행 중인 파서가 끝나기 전 새 요청을 시작하지 않습니다. 수동으로 다시 시도하세요.",
     KIND_BROWSER_PARSE, False),
    ("다운로드 주소가 발급되지 않았습니다",
     "호스터가 다운로드 주소를 발급하지 않았습니다",
     "캡차나 호스트 제한을 확인하세요. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("링크에서 콘텐츠 id를 찾을 수 없음",
     "다운로드 링크에서 파일 ID를 찾지 못했습니다",
     "URL을 확인하세요. 자동 재시도하지 않습니다.", KIND_BROWSER_PARSE, False),
    ("링크에서 파일 id를 찾을 수 없음",
     "다운로드 링크에서 파일 ID를 찾지 못했습니다",
     "URL을 확인하세요. 자동 재시도하지 않습니다.", KIND_BROWSER_PARSE, False),
    ("파일 코드를 찾을 수 없음",
     "다운로드 링크에서 파일 코드를 찾지 못했습니다",
     "URL을 확인하세요. 자동 재시도하지 않습니다.", KIND_BROWSER_PARSE, False),
    ("rootz 링크 형식이 올바르지 않습니다",
     "Rootz 링크 형식이 올바르지 않습니다",
     "URL을 확인하세요. 자동 재시도하지 않습니다.", KIND_BROWSER_PARSE, False),
    ("지원하지 않는 호스팅 사이트",
     "이 호스팅 사이트는 다운로드 파서가 없습니다",
     "지원 사이트 목록을 확인하거나 다른 링크를 사용하세요.", KIND_BROWSER_PARSE, False),
    ("api가 json이 아닌 응답 반환",
     "호스터 API가 파일 정보 대신 웹 페이지를 반환했습니다",
     "응답 원인을 확인하세요. Cloudflare 차단으로 단정하지 않고 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    # --- definitive dead: 1fichier body marker ---
    ("1fichier 차단: 소유자가 파일을 삭제함",
     "1fichier 페이지가 '소유자가 파일을 삭제함'이라고 표시했습니다",
     "다른 다운로드 링크를 사용하세요. (재시도해도 같은 결과)",
     KIND_DEAD, True),
    ("1fichier 차단: 파일 삭제됨", "1fichier 페이지가 '파일이 삭제됨'이라고 표시했습니다",
     "다른 다운로드 링크를 사용하세요. (재시도해도 같은 결과)",
     KIND_DEAD, True),
    ("1fichier 차단: 파일이 신고되어 차단됨",
     "1fichier 페이지가 '신고로 차단된 파일'이라고 표시했습니다",
     "다른 다운로드 링크를 사용하세요. (재시도해도 같은 결과)",
     KIND_DEAD, True),
    ("1fichier 차단: 파일 없음", "1fichier 페이지가 '파일 없음'이라고 표시했습니다",
     "URL 의 파일 ID 가 정확한지 확인하세요.",
     KIND_DEAD, True),
    ("file not found", "호스트 페이지가 'File not found'라고 표시했습니다",
     "URL 의 파일 ID 가 정확한지 확인하세요.",
     KIND_DEAD, True),
    ("file has been deleted", "호스트 페이지가 '파일이 삭제됨'이라고 표시했습니다",
     "다른 다운로드 링크를 사용하세요.",
     KIND_DEAD, True),
    ("file has been reported", "호스트 페이지가 '신고로 차단된 파일'이라고 표시했습니다",
     "다른 다운로드 링크를 사용하세요.",
     KIND_DEAD, True),
    ("megaup 파일 없음", "MegaUp 페이지가 '파일 없음'이라고 표시했습니다",
     "다른 다운로드 링크를 사용하세요. (재시도해도 같은 결과)",
     KIND_DEAD, True),
    ("datanodes 파일 없음", "DataNodes 페이지가 '파일 없음'이라고 표시했습니다",
     "다른 다운로드 링크를 사용하세요. (재시도해도 같은 결과)",
     KIND_DEAD, True),
    ("gofile 파일 없음", "GoFile이 '파일 없음'이라고 응답했습니다",
     "다른 다운로드 링크를 사용하세요. (재시도해도 같은 결과)",
     KIND_DEAD, True),
    ("mega 파일 없음", "MEGA가 '파일 없음'이라고 응답했습니다",
     "다른 다운로드 링크를 사용하세요. (재시도해도 같은 결과)",
     KIND_DEAD, True),
    ("파일 없음 또는 삭제됨",
     "호스터가 '파일 없음'이라고 응답했습니다",
     "다른 미러를 사용하세요. 자동 재시도하지 않습니다.",
     KIND_DEAD, True),
    ("파일명(확장자)을 확인할 수 없",
     "다운로드 응답에서 파일명을 확인하지 못했습니다",
     "파서와 응답 정보를 확인해야 합니다. 원본을 보존하며 자동 반복하지 않습니다.",
     KIND_BROWSER_PARSE, False),

    # --- this network breaks only TLS to this host (SNI filter) ---
    # :443 TLS handshake is cut (WRONG_VERSION_NUMBER) while :80 answers the
    # real host normally and no block page exists — an ISP/router DPI filter
    # reading the ClientHello's SNI. Same family as 네트워크차단페이지: the
    # line itself is the blocker, so a direct retry on it can never succeed.
    ("회선sni차단의심",
     "이 회선(공유기/ISP)에서 이 도메인의 TLS(443) 연결만 차단되고 있습니다",
     "같은 회선에서 재시도하면 계속 실패합니다. 이 항목을 프록시(USE_PROXY)로 받거나 "
     "VPN 회선에서 시도하세요.",
     KIND_PROXY_BLOCKED, True),

    # --- special-hoster download node unreachable (per-node / port issue) ---
    # datanodes pins a file to one storage node; some nodes serve on a
    # non-standard port (e.g. :8443). If that node/port is unreachable from this
    # network the connect times out. Re-resolving hands back the same node, so the
    # message names the exact host:port and the likely port-block cause. Transient
    # (auto-retries) — recoverable if the node recovers or the port is opened.
    ("다운로드노드연결실패",
     "다운로드 노드에 연결할 수 없습니다 (노드 일시 장애 또는 비표준 포트 차단 가능)",
     "이 파일이 배정된 노드(주소가 메시지에 표시됨)에 연결이 안 됩니다. 노드가 일시적으로 죽었거나, "
     "비표준 포트(예: 8443)가 공유기/방화벽/ISP에서 막혔을 수 있습니다. 잠시 후 자동 재시도되며, "
     "계속 실패하면 해당 포트 아웃바운드를 허용하거나 VPN/프록시를 사용하세요.",
     KIND_TRANSIENT, False),

    # --- this network intercepted the request ---
    # A router web filter (ASUS AiProtection 등) or an ISP block answers with its
    # own notice page, which looks exactly like a captcha page from here. Saying
    # "Cloudflare" there sends the user to wait out something that will never
    # clear: the block is on their own line, and only they can lift it.
    ("네트워크차단페이지",
     "공유기/ISP 의 차단 필터가 이 호스트를 가로챘습니다 (호스터가 준 응답이 아닙니다)",
     "공유기 웹필터(AiProtection 등)나 DNS 차단에서 해당 도메인을 허용하거나, "
     "설정에서 프록시/VPN 모드로 받으세요. 같은 회선에서 재시도하면 계속 같은 결과입니다.",
     KIND_PROXY_BLOCKED, True),

    # --- auth_required: guest slots / registered-user only ---
    ("zippyshare 서비스가 종료",
     "Zippyshare 서비스가 종료되었습니다",
     "무료 다운로드를 제공하지 않는 서비스입니다. 다른 미러를 사용하세요. 원본 링크는 보존합니다.",
     KIND_BLOCKED, False),
    ("letsupload 현재 도메인이",
     "LetsUpload 도메인이 현재 파일 서비스를 제공하지 않습니다",
     "도메인 판매 페이지로 이동하므로 다운로드할 수 없습니다. 다른 미러를 사용하세요. 원본은 보존합니다.",
     KIND_BLOCKED, False),
    ("gofile 웹 세션과 파일 전송은",
     "GoFile 파싱과 전송의 연결 경로가 일치하지 않습니다",
     "같은 직접 연결로 처리해야 합니다. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("gofile 웹 페이지가",
     "GoFile 웹 페이지의 다운로드 처리가 완료되지 않았습니다",
     "수신한 페이지를 확인해 파서를 수정해야 합니다. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("google drive 다운로드 한도 초과",
     "Google Drive 다운로드 한도에 걸렸습니다",
     "해당 호스트 요청을 멈췄습니다. 다른 미러를 사용하세요. 자동 재시도하지 않습니다.",
     KIND_RATE_LIMITED, False),
    ("google drive 파일 접근 권한 또는 로그인",
     "Google Drive 파일에 접근 권한이 필요합니다",
     "공개 파일 링크 또는 다른 미러를 사용하세요. 자동 재시도하지 않습니다.",
     KIND_AUTH_REQUIRED, False),
    ("gofile 웹 경로에서 프리미엄 권한",
     "GoFile 웹 다운로드가 프리미엄 권한을 요구했습니다",
     "무료 경로로 진행할 수 없습니다. 다른 미러를 사용하세요. 자동 재시도하지 않습니다.",
     KIND_AUTH_REQUIRED, False),
    ("gofile 웹 경로에서 파일 접근 권한",
     "GoFile 파일 접근 권한이 필요합니다",
     "공개 접근이 허용된 다른 미러를 사용하세요. 자동 재시도하지 않습니다.",
     KIND_AUTH_REQUIRED, False),
    ("rapidgator 무료 모드는 500 mb 초과",
     "Rapidgator 무료 모드 제한으로 이 파일을 받을 수 없습니다",
     "Rapidgator 프리미엄 계정/쿠키 지원이 추가되기 전에는 다른 미러를 사용하세요.",
     KIND_AUTH_REQUIRED, True),
    ("gofile은 콘텐츠 권한",
     "Gofile 콘텐츠 권한 또는 프리미엄 정책에 막혔습니다",
     "공개 권한이 있는 링크인지 확인하거나 다른 미러를 사용하세요.",
     KIND_AUTH_REQUIRED, True),
    ("gofile 목록 조회 차단",
     "Gofile 이 이 서버(데이터센터) IP 의 목록 조회를 차단했습니다",
     "가정용 IP(NAS 등)에서 실행하거나 residential 프록시를 사용하면 통과합니다. (다운로드 자체는 IP 무관)",
     KIND_PROXY_BLOCKED, True),
    ("gofile 웹 인증 토큰 거부",
     "Gofile가 웹 인증 토큰을 거부했습니다",
     "호스터가 토큰 방식을 변경했을 수 있습니다. 자동 재시도하지 않습니다. 최신 버전을 확인하세요.",
     KIND_BLOCKED, True),
    ("gofile 무료 조회 속도 제한",
     "Gofile 무료 조회 한도에 걸렸습니다",
     "추가 요청을 멈췄습니다. 잠시 후 수동으로 다시 시도하세요.",
     KIND_BLOCKED, True),
    ("게스트 슬롯이 가득",
     "1fichier 가 무료 게스트 슬롯 부족으로 다운로드를 거부했습니다",
     "설정에서 1fichier 무료 계정으로 로그인하면 즉시 다운로드 가능합니다. "
     "(계정이 없으면 https://1fichier.com/register.pl 에서 무료 가입 후 사용하세요.)",
     KIND_AUTH_REQUIRED, True),

    # --- proxy_blocked: VPS/VPN body marker ---
    ("1fichier 차단: vps/vpn",
     "이 서버 IP 가 1fichier 의 VPS/VPN 차단 목록에 있어 접근이 거부됩니다",
     "주거용 인터넷에서 직접 시도하거나, 설정에서 다른 프록시를 켜고 다시 시도하세요.",
     KIND_PROXY_BLOCKED, True),
    ("professional infrastructure detected",
     "VPS/VPN IP 가 1fichier 에 의해 차단되었습니다",
     "주거용 회선 또는 다른 프록시로 시도하세요.",
     KIND_PROXY_BLOCKED, True),

    # --- rate_limited: explicit wait/quota messages ---
    ("mega 대역폭 한도", "MEGA 대역폭 한도(IP당)에 걸렸습니다",
     "잠시 후 다시 시도하세요. (대용량/연속 다운로드 시 IP 단위로 제한됩니다)",
     KIND_RATE_LIMITED, True),
    ("mega 일시 오류", "MEGA 가 일시적으로 응답하지 않습니다",
     "잠시 후 자동으로 다시 시도합니다.",
     KIND_TRANSIENT, False),
    ("1fichier 차단: 무료 다운로드 한도 초과",
     "1fichier 무료 다운로드 한도에 걸렸습니다",
     "프록시 모드를 켜거나 한도가 풀릴 때까지 기다리세요.",
     KIND_RATE_LIMITED, True),
    ("1fichier 차단: 무료 다운로드 슬롯 혼잡",
     "1fichier 무료 다운로드 슬롯이 모두 사용 중입니다",
     "자동 재시도하지 않습니다. 슬롯이 빈 뒤 수동으로 다시 시도하세요.",
     KIND_SLOT_BUSY, True),
    ("1fichier 차단: 일일 무료 다운로드 한도 초과",
     "1fichier 일일 무료 다운로드 한도를 모두 사용했습니다",
     "1fichier 는 인터넷 주소(IP) 하나에 24시간 동안 무료 5개까지만 허용하므로 계정을 늘려도 풀리지 않습니다. 30분마다 확인해 자리가 나면 자동으로 다시 시도합니다.",
     KIND_DAILY_QUOTA, True),
    ("limite", "1fichier 무료 다운로드 한도에 걸렸습니다",
     "프록시 모드를 켜거나 한도가 풀릴 때까지 기다리세요.",
     KIND_RATE_LIMITED, True),
    ("limited to 1 download",
     "1fichier 무료 다운로드 한도에 걸렸습니다",
     "프록시 모드를 켜거나 한도가 풀릴 때까지 기다리세요.",
     KIND_RATE_LIMITED, True),
    ("limit", "1fichier 무료 다운로드 한도에 걸렸습니다",
     "프록시 모드를 켜거나 한도가 풀릴 때까지 기다리세요.",
     KIND_RATE_LIMITED, False),
    ("http 429", "호스트의 요청 한도를 초과했습니다",
     "호스트가 안내한 대기시간이 지난 뒤 다시 시도하세요.",
     KIND_RATE_LIMITED, True),
    ("you must wait", "1fichier 가 명시적으로 대기를 요구했습니다",
     "잠시 후 다시 시도하세요.",
     KIND_RATE_LIMITED, True),
    ("대기시간이 너무",
     "1fichier 대기시간이 비정상적으로 길어 중단했습니다 (무료 다운로드 한도 가능성)",
     "잠시 후 다시 시도하거나 설정에서 1fichier 계정으로 로그인하세요.",
     KIND_RATE_LIMITED, True),

    # --- cloudflare ---
    ("1fichier 차단: cloudflare", "Cloudflare 챌린지 우회에 실패했습니다",
     "잠시 후 다시 시도하거나 다른 네트워크/프록시로 시도하세요.",
     KIND_CLOUDFLARE, True),
    ("send.now는 cloudflare", "Send.now Cloudflare 챌린지에 막혔습니다",
     "브라우저 세션/쿠키 지원이 추가되기 전에는 다른 미러를 사용하세요.",
     KIND_CLOUDFLARE, True),
    ("send.now turnstile", "Send.now 사이트 내부 Turnstile 검증이 필요합니다",
     "FlareSolverr 로 Cloudflare 는 통과했지만 내부 캡차는 자동 처리할 수 없습니다. 다른 미러를 사용하세요.",
     KIND_CLOUDFLARE, True),
    # --- browser-fallback session hand-off ---
    # A cookie the browser picked up (usually from a popunder ad domain) that
    # http.cookies refuses to serialise. Retrying works because the cookie set is
    # filtered now, so this must not read as an unclassified failure.
    ("illegal key", "브라우저 세션의 쿠키를 다운로드에 넘기지 못했습니다",
     "'다시 받기' 로 재시도하세요. 반복되면 최신 버전으로 업데이트해주세요.",
     KIND_TRANSIENT, False),

    ("대기열에서 시간이 초과", "같은 사이트의 다른 링크를 처리하는 중이라 순서를 기다립니다",
     "사이트별로 한 번에 하나씩 처리됩니다. 순서가 되면 자동으로 이어서 받습니다.",
     KIND_QUEUED, False),
    ("브라우저 캡차 우회 제한시간", "브라우저 캡차 우회가 제한시간 안에 끝나지 않았습니다",
     "자동 재시도하지 않습니다. 사이트 상태를 확인한 뒤 수동으로 다시 시도하세요.",
     KIND_BROWSER_PARSE, False),

    # --- in-page Turnstile handled by the headful browser fallback ---
    ("turnstile 캡차를 통과하지 못했습니다", "브라우저로도 Turnstile 캡차를 통과하지 못했습니다",
     "잠시 후 다시 시도하세요. 반복되면 해당 호스터가 캡차 난이도를 올린 것일 수 있습니다.",
     KIND_CLOUDFLARE, False),
    ("캡차는 통과했지만", "캡차는 통과했으나 호스터가 다운로드 링크를 발급하지 않았습니다",
     "자동 재시도하지 않습니다. 호스터의 대기시간이나 차단 상태를 확인하세요.",
     KIND_BROWSER_PARSE, False),
    ("다운로드 버튼 처리 후 링크를 받지 못했습니다", "호스터 화면에서 다운로드 링크를 확인하지 못했습니다",
     "광고 이동 또는 호스터 화면 변경으로 버튼이 작동하지 않았을 수 있습니다. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    ("execution context was destroyed", "호스터 페이지 이동 중 브라우저 연결이 끊겼습니다",
     "자동 재시도하지 않습니다. 잠시 후 수동으로 다시 시도하세요.",
     KIND_BROWSER_PARSE, False),
    ("docker 버전에서만 지원됩니다", "이 링크는 브라우저 캡차 우회가 필요해 Docker 버전에서만 받을 수 있습니다",
     "Windows/standalone 빌드에는 브라우저가 포함되어 있지 않습니다. Docker 로 실행하거나 다른 미러를 사용하세요.",
     KIND_BLOCKED, True),
    ("google chrome 이나 microsoft edge", "이 링크를 받으려면 크롬이나 엣지가 필요합니다",
     "Google Chrome 이나 Microsoft Edge 를 설치한 뒤 다시 시도하세요.",
     KIND_BLOCKED, True),
    ("cloudflare", "Cloudflare 챌린지 또는 보안 검사에 막혔습니다",
     "잠시 후 다시 시도하거나 다른 네트워크/프록시로 시도하세요.",
     KIND_CLOUDFLARE, False),

    # --- blocked: other blocks ---
    ("akirabox 버튼의 발급 주소 형식",
     "AkiraBox 다운로드 버튼의 주소 형식을 확인하지 못했습니다",
     "자동 재시도하지 않습니다. 원본 링크는 보존합니다.", KIND_BROWSER_PARSE, False),
    ("akirabox 다운로드가 확인되지 않은 저장 서버",
     "AkiraBox가 보낸 저장 서버 주소를 확인하지 못했습니다",
     "자동 재시도하지 않습니다. 원본 링크는 보존합니다.", KIND_BROWSER_PARSE, False),
    ("akirabox 발급 주소 http",
     "AkiraBox 발급 주소에서 정상적인 저장 서버 이동을 받지 못했습니다",
     "자동 재시도하지 않습니다. 파일 삭제나 영구 차단을 확정하지 않습니다.", KIND_BLOCKED, False),
    ("akirabox storage unavailable",
     "AkiraBox가 주소를 발급했지만 파일 서버가 다운로드를 거부했습니다 (403). 삭제 여부와 거부 원인은 미확인입니다",
     "자동 재시도하지 않습니다. 정확히 같은 파일의 다른 미러를 사용하세요. 원본 링크는 보존합니다.",
     KIND_BLOCKED, False),
    ("rootz: forbidden",
     "Rootz가 파일 정보 요청을 거부했습니다",
     "같은 링크를 자동으로 다시 조회하지 않습니다. 브라우저에서 링크 상태를 확인하거나 다른 미러를 사용하세요.",
     KIND_BLOCKED, True),
    ("rootz: http 403",
     "Rootz가 파일 정보 요청을 거부했습니다",
     "같은 링크를 자동으로 다시 조회하지 않습니다. 제한이 풀린 뒤 수동으로 확인하세요.",
     KIND_BLOCKED, True),
    ("rootz: 다운로드 주소 확인 실패 (403)",
     "Rootz가 다운로드 주소 요청을 거부했습니다",
     "같은 링크를 자동으로 다시 조회하지 않습니다. 브라우저에서 링크 상태를 확인하거나 다른 미러를 사용하세요.",
     KIND_BLOCKED, True),
    ("rootz: 파일이 비활성 상태입니다 (deleted)",
     "Rootz API가 파일 상태를 'deleted'로 응답했습니다",
     "다른 미러를 사용하세요. 삭제된 파일은 재시도해도 복구되지 않습니다.",
     KIND_DEAD, True),
    ("rootz: 파일이 비활성 상태입니다",
     "Rootz 파일이 비활성 상태입니다",
     "다른 미러를 사용하세요. 이 링크는 자동으로 재시도하지 않습니다.",
     KIND_BLOCKED, True),
    ("rootz: 비밀번호가 필요한 파일입니다",
     "Rootz 파일에 비밀번호가 필요합니다",
     "현재 Rootz 비밀번호 링크를 처리할 수 없습니다. 다른 미러를 사용하세요.",
     KIND_AUTH_REQUIRED, True),
    ("rootz: 무료 다운로드 대기 또는 제한 중입니다",
     "Rootz가 무료 다운로드를 제한하고 있습니다",
     "반복 요청을 멈췄습니다. 제한이 해제된 뒤 수동으로 다시 받으세요.",
     KIND_BLOCKED, True),
    ("rootz:",
     "Rootz에서 다운로드 주소를 확인하지 못했습니다",
     "같은 파싱을 자동 반복하지 않습니다. 브라우저에서 링크 상태를 확인하거나 다른 미러를 사용하세요.",
     KIND_BROWSER_PARSE, False),
    ("1fichier 폼 제출 거부",
     "1fichier 가 폼 제출을 거부하고 홈페이지를 반환했습니다",
     "통신사 CGNAT/공유 IP 가 비주거용으로 분류된 경우가 많습니다. "
     "프록시 모드를 켜거나 1fichier 계정 로그인으로 시도하세요.",
     KIND_BLOCKED, False),
    ("다운로드 폼", "호스터 응답에서 다운로드 폼을 찾지 못했습니다 (페이지 구조/응답 원인 미확인)",
     "페이지 구조 변경, 불완전 응답, 보안 검증 중 어느 원인인지 확인되지 않았습니다. 반복되면 원문 응답과 함께 issue 를 등록해주세요.",
     KIND_UNKNOWN, False),
    ("send.now 다운로드 링크를 찾을 수 없음",
     "Send.now 페이지에서 다운로드 링크를 확인하지 못했습니다",
     "호스터 화면이나 응답이 바뀌었을 수 있습니다. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    # Every hoster raises "<Host> 다운로드 링크를 찾을 수 없음", so the summary must stay
    # host-agnostic — the raw message already names the host in parentheses.
    ("다운로드 링크를 찾을 수 없음", "호스터 응답에서 다운로드 링크를 추출하지 못했습니다 (원인 미확인)",
     "페이지 구조 또는 응답이 바뀌었을 수 있습니다. 자동 재시도하지 않습니다.",
     KIND_BROWSER_PARSE, False),
    # A page-load failure that carries an explicit HTTP status must defer to the
    # status code: 404/410 are link-expiry/session-loss (transient), NOT a dead
    # URL. These specific rules precede the generic "페이지 로드 실패" catch below
    # so a 404 isn't mislabeled as "check the URL / blocked".
    ("페이지 로드 실패: http 404",
     "호스터 페이지가 404 를 반환했습니다 (링크 만료 / 일시 세션 손실 / 파일 삭제 가능성)",
     "다시 시도해주세요. 반복되면 '전체 링크 검수' 로 진짜 죽었는지 확인하세요.",
     KIND_TRANSIENT, False),
    ("페이지 로드 실패: http 410",
     "호스터 페이지가 410 (Gone) 을 반환했습니다 (링크 만료 / 일시 세션 손실 가능성)",
     "다시 시도해주세요. 반복되면 '전체 링크 검수' 로 확인하세요.",
     KIND_TRANSIENT, False),
    ("페이지 로드 실패: http 503",
     "호스터 서버가 일시적으로 점검 중입니다 (페이지 로드 503)",
     "잠시 후 다시 시도하세요.",
     KIND_TRANSIENT, False),
    ("페이지 로드 실패", "호스터 페이지를 가져오지 못했습니다",
     "URL 이 올바른지, 파일이 살아있는지 확인하세요.",
     KIND_BLOCKED, False),
    ("모든 프록시 시도 실패", "사용 가능한 프록시가 모두 실패했습니다",
     "프록시 목록을 새로고침하거나 로컬 모드로 시도하세요.",
     KIND_BLOCKED, False),
    ("호스팅 최종 링크가 파일 대신 html",
     "호스팅 사이트가 파일 대신 HTML/보안 확인 페이지를 반환했습니다",
     "브라우저 확인 또는 Cloudflare 챌린지가 걸린 상태입니다. 다른 미러를 사용하거나 브라우저 세션 지원이 필요합니다.",
     KIND_CLOUDFLARE, False),
    ("http 403", "호스팅 서버가 접근을 거부했습니다",
     "파일 권한 또는 서버 제한을 확인하세요. 원인을 확인하기 전 자동 재시도하지 않습니다.",
     KIND_BLOCKED, False),

    # --- transient: one-off HTTP/network (a lone observation cannot confirm dead) ---
    # Key change: HTTP 404/410 / Not Found / Gone are transient. A true dead is
    # caught only by the body-marker rules above.
    ("http 404", "응답이 404 였습니다 (링크 만료 / 일시 세션 손실 / 파일 삭제 가능성)",
     "다시 시도해주세요. 반복되면 '전체 링크 검수' 로 진짜 죽었는지 확인.",
     KIND_TRANSIENT, False),
    ("not found", "응답이 404 였습니다",
     "다시 시도해주세요. 반복되면 '전체 링크 검수' 로 확인.",
     KIND_TRANSIENT, False),
    ("http 410", "응답이 410 (Gone) 이었습니다",
     "다시 시도해주세요. 반복되면 '전체 링크 검수' 로 확인.",
     KIND_TRANSIENT, False),
    ("gone", "응답이 410 (Gone) 이었습니다",
     "다시 시도해주세요. 반복되면 '전체 링크 검수' 로 확인.",
     KIND_TRANSIENT, False),
    # 416 = the .part is at or past the end of the resource. The download path
    # now reads the real length out of the response and either finalizes the
    # file or re-downloads it, so this only surfaces when that retry also fails.
    ("http 416", "이어받기 지점이 파일 끝을 넘어섰습니다",
     "받아둔 조각을 버리고 처음부터 다시 받습니다. 반복되면 로그를 확인해 주세요.",
     KIND_TRANSIENT, False),
    ("range not satisfiable", "이어받기 지점이 파일 끝을 넘어섰습니다",
     "받아둔 조각을 버리고 처음부터 다시 받습니다. 반복되면 로그를 확인해 주세요.",
     KIND_TRANSIENT, False),
    ("http 502", "호스터 서버가 일시적으로 응답하지 않습니다",
     "잠시 후 다시 시도하세요.",
     KIND_TRANSIENT, False),
    ("http 503", "호스터 서버가 일시적으로 점검 중입니다",
     "잠시 후 다시 시도하세요.",
     KIND_TRANSIENT, False),
    ("http 504", "게이트웨이 타임아웃이 발생했습니다",
     "네트워크가 불안정한 경우입니다. 잠시 후 다시 시도하세요.",
     KIND_TRANSIENT, False),
    # Mid-transfer drop: connection established and bytes flowed, but it was cut
    # before Content-Length was met (flaky node / CDN reset). Resumable via Range.
    ("payload is not completed", "다운로드 중 연결이 끊겨 파일을 다 받지 못했습니다",
     "받아둔 부분은 보존합니다. 원인을 확인한 뒤 수동으로 다시 시작하면 서버의 지원 여부에 따라 이어받기를 시도합니다.",
     KIND_TRANSIENT, False),
    ("전송이 중간에 끊겼습니다", "다운로드 중 연결이 끊겨 파일을 다 받지 못했습니다",
     "받아둔 부분은 보존하고 이어받습니다.",
     KIND_TRANSIENT, False),
    ("server disconnected", "호스터 서버가 연결을 끊었습니다",
     "잠시 후 다시 시도하세요. 받아둔 부분은 보존합니다.",
     KIND_TRANSIENT, False),
    ("not enough data to satisfy content length", "다운로드 중 연결이 끊겨 파일을 다 받지 못했습니다",
     "받아둔 부분은 보존합니다. 원인을 확인한 뒤 수동으로 다시 시작하면 서버의 지원 여부에 따라 이어받기를 시도합니다.",
     KIND_TRANSIENT, False),
    ("incomplete read", "다운로드 중 연결이 끊겨 파일을 다 받지 못했습니다",
     "받아둔 부분은 보존합니다. 원인을 확인한 뒤 수동으로 다시 시작하면 서버의 지원 여부에 따라 이어받기를 시도합니다.",
     KIND_TRANSIENT, False),
    ("timeout", "응답 대기 시간이 초과되었습니다",
     "네트워크 상태를 확인하거나 프록시를 변경해 다시 시도하세요.",
     KIND_TRANSIENT, False),
    ("connection reset", "연결이 강제로 끊겼습니다",
     "네트워크 상태를 확인하고 다시 시도하세요.",
     KIND_TRANSIENT, False),
    ("connection refused", "호스터 서버가 연결을 거부했습니다",
     "잠시 후 다시 시도하거나 프록시를 변경하세요.",
     KIND_TRANSIENT, False),
    ("name or service not known", "DNS 조회에 실패했습니다",
     "인터넷 연결 또는 DNS 설정을 확인하세요.",
     KIND_TRANSIENT, False),
    ("ssl", "SSL/TLS 핸드셰이크에 실패했습니다",
     "시스템 시간과 인증서 설정을 확인하세요.",
     KIND_TRANSIENT, False),
    ("multiup 페이지 조회 실패",
     "MultiUp 페이지를 읽지 못했습니다",
     "네트워크와 사이트 상태를 확인한 뒤 수동으로 다시 시도하세요.",
     KIND_BROWSER_PARSE, False),
    ("multiup 미러 목록 조회 실패",
     "MultiUp 미러 목록을 읽지 못했습니다",
     "네트워크와 사이트 상태를 확인한 뒤 수동으로 다시 시도하세요.",
     KIND_BROWSER_PARSE, False),
)


# Extract retry_after in seconds from bodies like "you must wait N seconds" / "wait N min".
_WAIT_PATTERNS = (
    re.compile(r"you must wait\s+(\d+)\s*minute", re.IGNORECASE),
    re.compile(r"wait\s+(\d+)\s*minute", re.IGNORECASE),
    re.compile(r"(\d+)\s*분\s*(?:후|뒤|기다)", re.IGNORECASE),
)


def _extract_retry_after(text: str) -> Optional[int]:
    """Extract the explicit wait time (seconds) from the body. None if absent."""
    if not text:
        return None
    lowered = text.lower()
    for pat in _WAIT_PATTERNS:
        m = pat.search(lowered)
        if m:
            try:
                return int(m.group(1)) * 60
            except ValueError:
                continue
    # cases like "you must wait 30 seconds"
    m = re.search(r"you must wait\s+(\d+)\s*second", lowered)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            return None
    return None


def _slot_busy_message(stage: str, language: str, will_retry: bool) -> str:
    """1fichier busy slots: wait for one, then hand back after the waits run out."""
    if language == "en":
        label = {"파싱": "Parsing", "다운로드": "Download"}.get(stage, stage)
        action = (
            "The 1fichier queue waits for a free slot and retries automatically."
            if will_retry else
            "Automatic retry has stopped after several waits. Try again later."
        )
        return f"[{label} failed] All 1fichier free download slots are in use.\nAction: {action}"
    action = (
        "슬롯이 비기를 기다렸다가 자동으로 다시 시도합니다. 그동안 1fichier 대기열도 함께 기다립니다."
        if will_retry else
        "여러 번 기다렸지만 슬롯이 나지 않아 자동 재시도를 멈췄습니다. 나중에 '다시 받기'를 누르세요."
    )
    return f"[{stage} 실패] 1fichier 무료 다운로드 슬롯이 모두 사용 중입니다.\n조치: {action}"


def classify_error(stage: str, raw_message: str) -> ClassifiedError:
    """Classify a raw error message into a user-friendly form."""
    text = (raw_message or "").lower()
    retry_after = _extract_retry_after(raw_message or "")
    if "삭제 여부 미확인" in text:
        # Say what the host actually answered. "접근 불가 응답" hides whether the
        # page declared the file gone or merely returned an HTTP status.
        host = (raw_message or "").split(" 파일 없음 또는 삭제됨")[0].strip() if "파일 없음 또는 삭제됨" in text else ""
        if host and len(host) <= 30:
            return ClassifiedError(stage=stage, summary=f"{host} 페이지가 '파일 없음'이라고 표시했습니다",
                                   action="같은 파일의 다른 미러를 사용하세요. 이 링크는 지우지 않고 남겨둡니다.",
                                   raw=raw_message, kind=KIND_SOURCE_UNCONFIRMED, definitive=False)
        status = re.search(r"^(.*?)\s*호스터 페이지 http (\d{3})", text)
        if status:
            label = (raw_message or "")[:len(status.group(1))].strip() or "호스터"
            return ClassifiedError(stage=stage, summary=f"{label} 페이지가 HTTP {status.group(2)}를 반환했습니다",
                                   action="브라우저에서 링크를 열어 파일이 있는지 확인하세요. 링크는 지우지 않고 남겨둡니다.",
                                   raw=raw_message, kind=KIND_SOURCE_UNCONFIRMED, definitive=False)
        return ClassifiedError(stage=stage, summary="파일 접근 불가 응답을 받았습니다 (삭제 여부 미확인)",
                               action="원본 링크를 보존합니다. 확인 후 수동으로 다시 시도하세요.",
                               raw=raw_message, kind=KIND_SOURCE_UNCONFIRMED, definitive=False)
    if "terabox 공유 요청 실패" in text or "terabox 공유 페이지 요청 실패" in text:
        return ClassifiedError(stage=stage, summary="TeraBox 서버에 연결하지 못했습니다",
                               action="잠시 후 자동으로 다시 시도합니다.",
                               raw=raw_message, kind=KIND_TRANSIENT, definitive=False)
    if "terabox 공유 암호" in text:
        return ClassifiedError(stage=stage, summary="공유에 추출 코드가 필요하거나 코드가 맞지 않습니다",
                               action="다시 받기를 누르면 코드를 물어봅니다. 주소 뒤에 ?pwd=코드 를 붙여도 됩니다. 자동 반복하지 않습니다.",
                               raw=raw_message, kind=KIND_AUTH_REQUIRED, definitive=True)
    if "terabox 다운로드 인증 세션" in text:
        return ClassifiedError(stage=stage, summary="TeraBox 다운로드 서버가 계정 세션을 확인하지 못했습니다",
                               action="TeraBox 앱에서 QR 로그인을 다시 승인하거나 계정 쿠키(ndus)를 갱신한 뒤 다시 받기를 누르세요.",
                               raw=raw_message, kind=KIND_AUTH_REQUIRED, definitive=True)
    if "terabox 로그인 실패" in text or "terabox qr 로그인 실패" in text:
        return ClassifiedError(stage=stage, summary="TeraBox 계정으로 로그인하지 못했습니다",
                               action="TeraBox 앱에서 QR 로그인을 다시 승인하거나 설정에 계정 쿠키(ndus)를 입력하세요. 자동 반복하지 않습니다.",
                               raw=raw_message, kind=KIND_AUTH_REQUIRED, definitive=True)
    if "terabox가 익명 다운로드 요청을 거절" in text:
        return ClassifiedError(stage=stage, summary="TeraBox가 로그인 없는 다운로드를 거절했습니다",
                               action="설정에 TeraBox 계정 쿠키(ndus)를 넣은 뒤 다시 시도하세요. 자동 반복하지 않습니다.",
                               raw=raw_message, kind=KIND_AUTH_REQUIRED, definitive=True)
    if ("다운로드에 사람 확인" in text or "컨테이너의 사람 확인" in text
            or "terabox 공유 파일 다운로드에 로그인" in text):
        return ClassifiedError(stage=stage, summary="다운로드에 사람 확인 또는 로그인이 필요합니다",
                               action="사이트에서 확인 후 다시 시도하세요. 자동 반복하지 않습니다.",
                               raw=raw_message, kind=KIND_AUTH_REQUIRED, definitive=True)
    if text.startswith("전용 파서:") or text.startswith("datavaults 파일 다운로드 주소") or text.startswith("datavaults 다운로드 폼") or "링크 컨테이너" in text:
        return ClassifiedError(stage=stage, summary="중간 페이지에서 파일 주소를 확인하지 못했습니다",
                               action="링크와 페이지 구조를 확인하세요. 자동 반복하지 않습니다.",
                               raw=raw_message, kind=KIND_BROWSER_PARSE, definitive=True)
    from core.host_policy import is_single_download_refusal
    if is_single_download_refusal(raw_message):
        return ClassifiedError(
            stage=stage, summary="이 호스트는 한 번에 파일 하나만 다운로드할 수 있습니다",
            action="진행 중인 다운로드가 끝나고 대기시간이 지난 뒤 다시 시도하세요.",
            raw=raw_message, kind=KIND_RATE_LIMITED, definitive=True,
            retry_after_seconds=retry_after,
        )
    for keyword, summary, action, kind, definitive in _RULES:
        if keyword in text:
            # A page marker or one API state is an observation, not authority
            # to remove a user's link or prohibit their manual selection.
            if kind == KIND_DEAD:
                # Name what the host said; the kind below is what keeps the
                # link from being treated as confirmed deleted.
                return ClassifiedError(
                    stage=stage, summary=summary,
                    action="링크를 제외하지 않습니다. 원인을 확인한 뒤 수동으로 선택하거나 다른 다운로드 링크를 사용하세요. 자동 반복하지 않습니다.",
                    raw=raw_message, kind=KIND_SOURCE_UNCONFIRMED, definitive=False,
                )
            return ClassifiedError(
                stage=stage, summary=summary, action=action,
                raw=raw_message, kind=kind, definitive=definitive,
                retry_after_seconds=retry_after,
            )

    if "google drive 다운로드 한도 초과" in text:
        return ClassifiedError(stage=stage, summary="Google Drive 다운로드 한도를 초과했습니다",
                               action="호스트 대기시간을 존중합니다. 원본을 보존하며 즉시 반복하지 않습니다.",
                               raw=raw_message, kind=KIND_RATE_LIMITED, definitive=False)
    if (text.startswith("google drive ") or "호스터 페이지 http" in text or "자동 반복 없음" in text
            or "자동 재제출 없음" in text or "자동 반복하지 않습니다" in text
            or "원본 보존" in text):
        return ClassifiedError(stage=stage, summary="호스터 페이지 요청을 완료하지 못했습니다",
                               action="응답을 확인하세요. 자동 반복하지 않습니다.",
                               raw=raw_message, kind=KIND_BROWSER_PARSE, definitive=False)
    return ClassifiedError(
        stage=stage,
        summary="원인을 자동으로 분류하지 못했습니다",
        action="다시 받기 버튼으로 재시도하세요. 반복되면 로그를 확인해 주세요.",
        raw=raw_message,
        kind=KIND_UNKNOWN,
        definitive=False,
        retry_after_seconds=retry_after,
    )


def format_error(stage: str, raw_message: Optional[str]) -> str:
    """Shortcut that calls ``classify_error`` then ``to_user_message`` in one step."""
    return classify_error(stage, raw_message or "").to_user_message()


def classify_failure_text(error_text: Optional[str]) -> str:
    """Extract only the kind from the ``error`` body stored in the DB.

    Used as a fallback for pre-migration records whose ``failure_kind`` column is
    NULL. New code should reference the column first.
    """
    if not error_text:
        return KIND_UNKNOWN
    return classify_error("", error_text).kind


def is_terminal_failure(error_text: Optional[str]) -> bool:
    """Decide whether the failure won't change on retry (text-based fallback)."""
    return classify_failure_text(error_text) == KIND_DEAD


def is_auth_required_failure(error_text: Optional[str]) -> bool:
    """A failure that can only pass with a 1fichier account login (text-based fallback)."""
    return classify_failure_text(error_text) == KIND_AUTH_REQUIRED


# ---------------------------------------------------------------------------
# Failure-application helpers
# ---------------------------------------------------------------------------

# Whether a kind is permanently pinned (retry-blocked) — the fact that
# `next_retry_at` is None is itself a signal, but an explicit helper reads
# better at the call site.
TERMINAL_KINDS = frozenset({KIND_DEAD, KIND_AUTH_REQUIRED, "unknown_terminal"})


def _with_jitter(seconds: float) -> timedelta:
    """Spread a wait so simultaneous failures do not retry in lockstep."""
    spread = seconds * _JITTER_RATIO
    return timedelta(seconds=seconds + random.uniform(0, spread))


# 1fichier's free quota is about five files per IP over a rolling 24 hours, not
# per calendar day. On 2026-10-12 the queue was refused at 08:10 KST after only
# two files that morning, because three of the previous day's were still inside
# the window, and both a guest and a logged-in page load were clear again by
# 13:40. Waiting for a fixed reset loses most of a day, so check again soon: the
# guest page already shows the quota, so a refused check costs one page load
# and spends nothing.
FICHIER_QUOTA_RECHECK = timedelta(minutes=30)


def next_fichier_quota_check(now: Optional[datetime] = None) -> datetime:
    """When to look at a spent 1fichier quota again, as naive local time."""
    return (now or datetime.now()) + FICHIER_QUOTA_RECHECK


FICHIER_QUOTA_WINDOW = timedelta(hours=24)


def fichier_quota_frees_at(started, now: Optional[datetime] = None) -> Optional[datetime]:
    """When the oldest 1fichier download we started inside the window ages out.

    1fichier never says when a spent quota frees. It counts free downloads per
    IP over a rolling 24 hours, and our own history is the part of that count we
    can see, so the oldest of those leaving the window is the expected time.
    Anything else on the same IP counts too, which is why the queue keeps its
    cheap periodic check instead of waiting for this time. ``None`` when we have
    started nothing inside the window.
    """
    now = now or datetime.now()
    inside = [t for t in started if t and now - t < FICHIER_QUOTA_WINDOW]
    return min(inside) + FICHIER_QUOTA_WINDOW if inside else None


def _compute_next_retry_at(kind: str, attempt_count: int,
                           retry_after_seconds: Optional[int]) -> Optional[datetime]:
    """Compute the next retry-allowed time from ``kind`` + past attempt count.

    None means no automatic retry (a manual or external trigger is required).
    """
    now = datetime.now()
    if kind in TERMINAL_KINDS:
        return None

    # Stop auto-retrying once the per-kind ceiling is reached so a recoverable
    # failure can't loop forever (e.g. proxy_blocked every 30s indefinitely).
    cap = _MAX_AUTO_RETRY_ATTEMPTS.get(kind)
    if cap is not None and attempt_count >= cap:
        return None

    if kind == KIND_QUEUED:
        # Short, jittered, and uncapped above — the queue drains on its own, so
        # giving up here would lose a link for no reason.
        return now + timedelta(seconds=45 + random.randint(0, 30))

    if kind == KIND_DAILY_QUOTA:
        # A quota frees one slot at a time as old downloads leave the window,
        # so the link is checked again soon and never given up on.
        return next_fichier_quota_check(now)

    if kind == KIND_SLOT_BUSY:
        # Do not turn a crowded free tier into a tight request loop. The host
        # cooldown recorded for the queue is at least an hour, so start there.
        return now + _with_jitter(min(3600 * (2 ** max(0, attempt_count - 1)), 14400))

    if kind == KIND_RATE_LIMITED:
        # If 1fichier specified a wait time, use it + a 60s margin.
        # Otherwise 600s (10 minutes).
        wait = (retry_after_seconds or 600) + 60
        return now + _with_jitter(wait)

    if kind == KIND_CLOUDFLARE:
        return now + _with_jitter(300)

    if kind == KIND_PROXY_BLOCKED:
        # A different proxy IP may pass, so this stays the shortest wait — but it
        # still grows. A flat 30s repeated eight times is a hammer on whichever
        # host refused us, whatever IP it arrives from.
        return now + _with_jitter(60 * max(1, attempt_count))

    if kind == KIND_BLOCKED:
        # This kind *means* the host is refusing us. Backing off by a flat two
        # minutes and trying again five times is how a temporary refusal becomes
        # a permanent one.
        return now + _with_jitter(600 * max(1, attempt_count))

    if kind == KIND_TRANSIENT:
        idx = min(max(attempt_count - 1, 0), _TRANSIENT_MAX_ATTEMPTS - 1)
        return now + _with_jitter(_TRANSIENT_BACKOFF[idx])

    if kind == KIND_UNKNOWN:
        if attempt_count >= _UNKNOWN_MAX_ATTEMPTS:
            return None  # quarantine (caller promotes kind to 'unknown_terminal')
        return now + _with_jitter(180 * attempt_count)

    return None


def auto_retry_limit(kind: Optional[str]) -> Optional[int]:
    """Maximum total attempts for a failure kind, or ``None`` if uncapped.

    The count includes the request that just failed. For example, a limit of 3
    means the initial request plus at most two automatic retries.
    """
    if kind == KIND_UNKNOWN:
        return _UNKNOWN_MAX_ATTEMPTS
    return _MAX_AUTO_RETRY_ATTEMPTS.get(kind)


def auto_retry_budget_exhausted(kind: Optional[str], attempt_count: int) -> bool:
    """Whether a persisted retry schedule is invalid under today's policy."""
    limit = auto_retry_limit(kind)
    return limit is not None and (attempt_count or 0) >= limit


def _load_attempts(attempts_json: Optional[str]) -> List[dict]:
    if not attempts_json:
        return []
    try:
        parsed = json.loads(attempts_json)
        if isinstance(parsed, list):
            return parsed
    except (ValueError, TypeError):
        pass
    return []


def _dump_attempts(attempts: List[dict]) -> str:
    return json.dumps(attempts[-_ATTEMPTS_RING_SIZE:], ensure_ascii=False)


@dataclass(frozen=True)
class FailureVerdict:
    """Result of ``apply_failure_to_request`` — the caller exposes it directly via SSE etc."""
    user_message: str
    kind: str
    next_retry_at: Optional[datetime]
    attempt_count: int
    definitive: bool


_DUPLICATE_APPLY_WINDOW_SEC = 10  # treat the same raw re-arriving within 10s as a duplicate call


def apply_failure_to_request(
    req,
    stage: str,
    raw_error: str,
    proxy_addr: Optional[str] = None,
    language: Optional[str] = None,
) -> FailureVerdict:
    """Perform all follow-up handling for a single failure (classification,
    attempts ring buffer, next_retry_at, error text) at once and update the
    relevant columns on ``req``. ``db.commit()`` is the caller's responsibility.

    Dead promotion policy:
    - If this classification is a DEAD/AUTH_REQUIRED with ``definitive=True``, pin
      it immediately.
    - Otherwise, if the last 2 of the accumulated attempts are all the same
      non-transient kind and at least one of them was ``definitive=True``, pin
      that kind.
    - Normally, keep the classification result as-is.

    Duplicate-call guard:
    - In a handler chain (e.g. ``_download_file_directly`` raises and
      ``_download_with_proxy_async`` catches it), if the same ``raw_error``
      arrives twice within 10s, only the verdict is reconstructed from the last
      attempts entry and returned — no column/ring-buffer change.
    """
    classified = classify_error(stage, raw_error or "")
    if language is None:
        from core.config import get_config
        language = get_config().get("language") or "ko"
    now = datetime.now()
    raw_truncated = (raw_error or "")[:500]

    # Duplicate-call guard — skip if the previous attempt has the same raw and the time gap is short.
    prior_attempts = _load_attempts(getattr(req, "attempts_json", None))
    if prior_attempts:
        last = prior_attempts[-1]
        try:
            last_ts = datetime.fromisoformat(last.get("ts", ""))
        except (ValueError, TypeError):
            last_ts = None
        if (
            last_ts is not None
            and last.get("raw") == raw_truncated
            and (now - last_ts).total_seconds() < _DUPLICATE_APPLY_WINDOW_SEC
        ):
            return FailureVerdict(
                user_message=req.error or classified.to_user_message(language),
                kind=getattr(req, "failure_kind", None) or classified.kind,
                next_retry_at=getattr(req, "next_retry_at", None),
                attempt_count=getattr(req, "attempt_count", 0) or 0,
                definitive=classified.definitive,
            )

    # Update the attempts_json ring buffer
    attempts = list(prior_attempts)
    attempts.append({
        "ts": now.isoformat(),
        "stage": stage,
        "kind": classified.kind,
        "definitive": classified.definitive,
        "raw": raw_truncated,
        "proxy": proxy_addr,
    })
    attempts = attempts[-_ATTEMPTS_RING_SIZE:]

    # Waiting in a queue is scheduling, not failing: leave the retry budget alone
    # so a long queue cannot exhaust the attempts a real failure would need.
    previous_count = getattr(req, "attempt_count", 0) or 0
    attempt_count = previous_count if classified.kind == KIND_QUEUED else previous_count + 1

    # Decide on Dead promotion
    kind = classified.kind
    if not classified.definitive and kind not in (KIND_DEAD, KIND_AUTH_REQUIRED):
        # Do not pin from a single observation — check consistency of the previous attempt(s).
        recent = attempts[-2:]
        if len(recent) == 2 and recent[0]["kind"] == recent[1]["kind"]:
            agreed_kind = recent[0]["kind"]
            had_definitive = any(a.get("definitive") for a in recent)
            if had_definitive and agreed_kind in (KIND_DEAD, KIND_AUTH_REQUIRED):
                kind = agreed_kind

    # Quarantine accumulated unknowns
    if kind == KIND_UNKNOWN and attempt_count >= _UNKNOWN_MAX_ATTEMPTS:
        kind = "unknown_terminal"

    next_retry_at = _compute_next_retry_at(
        kind, attempt_count, classified.retry_after_seconds
    )

    user_message = classified.to_user_message(language)
    if kind == KIND_SLOT_BUSY and language in {"ko", "en"}:
        user_message = _slot_busy_message(
            classified.stage, language, will_retry=next_retry_at is not None
        )
    # When a recoverable failure has used up its auto-retry budget, the action
    # text above still implies "auto-retry soon" — append a note so the user
    # knows the loop has stopped and a manual retry is now required.
    if (next_retry_at is None and kind in {KIND_DAILY_QUOTA, KIND_RATE_LIMITED, KIND_TRANSIENT, KIND_UNKNOWN, "unknown_terminal", KIND_SLOT_BUSY}
            and not (kind == KIND_SLOT_BUSY and language in {"ko", "en"})):
        # The normal message for these kinds can mention waiting/automatic
        # retries. Once the budget is gone, add a locale-specific manual action.
        user_message += "\n" + _failure_phrase(language, "failure_action_manual")
    elif next_retry_at is None and kind in {KIND_BROWSER_PARSE, *_NO_AUTOMATIC_RETRY_KINDS}:
        manual = _failure_phrase(language, "failure_action_manual")
        if language == "ko":
            already_explained = "자동 재시도하지 않습니다" in user_message or "자동 반복하지 않습니다" in user_message
        elif language == "en":
            already_explained = "Automatic retry is disabled" in user_message
        else:
            already_explained = manual in user_message
        if not already_explained:
            user_message += "\n" + manual

    # Reflect to columns (compat: setattr stays safe even where new columns are absent from the model)
    req.error = user_message
    if hasattr(req, "failure_kind"):
        req.failure_kind = kind
    if hasattr(req, "attempt_count"):
        req.attempt_count = attempt_count
    if hasattr(req, "next_retry_at"):
        req.next_retry_at = next_retry_at
    if hasattr(req, "attempts_json"):
        req.attempts_json = _dump_attempts(attempts)

    return FailureVerdict(
        user_message=user_message,
        kind=kind,
        next_retry_at=next_retry_at,
        attempt_count=attempt_count,
        definitive=classified.definitive,
    )


def is_retry_blocked_now(req, has_credentials: bool, *, has_terabox_cookie: bool = False) -> Optional[str]:
    """Reason to skip ``req`` on a batch/single retry — None if there is none.

    Looks at the persistent columns (``failure_kind`` / ``next_retry_at``) first,
    and falls back to text-based detection if absent. Return values:
      - "dead": permanent failure. Always blocked.
      - "auth_required": account not configured.
      - "cooldown": the next retry time has not arrived yet.
      - None: retry is possible.
    """
    kind = getattr(req, "failure_kind", None)
    next_retry = getattr(req, "next_retry_at", None)
    # ``has_credentials`` describes only the configured 1fichier account. It
    # cannot clear a DataVault human captcha, Rootz password, GoFile permission,
    # or a Rapidgator premium requirement.
    source = getattr(req, "original_url", None) or getattr(req, "url", None) or ""
    host = host_key_for_url(source)
    auth_available = (
        (has_credentials and host == "1fichier.com")
        or (has_terabox_cookie and host == "teraboxapp.com")
    )

    if not kind:
        # Pre-migration record — fall back to text
        err = req.error or ""
        text_kind = classify_failure_text(err)
        if text_kind == KIND_DEAD:
            return "dead"
        if text_kind == KIND_AUTH_REQUIRED and not auth_available:
            return "auth_required"
        return None

    # Historical dead/unknown pins can be mistaken deletion diagnoses. Keep
    # automatic retries off, but permit an explicit user-selected request.
    if kind == KIND_DEAD or kind == "unknown_terminal":
        return None
    if kind == KIND_AUTH_REQUIRED and not auth_available:
        return "auth_required"
    if next_retry and next_retry > datetime.now():
        return "cooldown"
    return None
