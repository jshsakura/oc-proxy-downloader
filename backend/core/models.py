from sqlalchemy import Column, Integer, String, DateTime, Text, Boolean, Enum
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import validates
import datetime
import enum

from .site_tags import strip_site_tag


class StatusEnum(str, enum.Enum):
    pending = "pending"
    parsing = "parsing"
    waiting = "waiting"
    proxying = "proxying"
    downloading = "downloading"
    stopped = "stopped"
    done = "done"
    failed = "failed"


Base = declarative_base()


def _serialize_column_value(name, value):
    """Convert a SQLAlchemy column value into a JSON-serializable form.

    Common rules:
    - datetime → ISO8601 string (None preserved)
    - StatusEnum → ``.value`` string
    - status == 'paused' (older DB) → migrated to 'stopped'
    - downloaded_size/total_size of None → 0 (so the UI always receives a number)
    - error is always converted to a string; encoding errors become a placeholder
    """
    if isinstance(value, datetime.datetime):
        return value.isoformat() if value else None
    if isinstance(value, StatusEnum):
        return value.value
    if name == "status" and isinstance(value, str) and value == "paused":
        return "stopped"  # legacy migration
    if name in ("downloaded_size", "total_size") and value is None:
        return 0
    if name == "error" and value:
        try:
            return str(value)
        except (UnicodeDecodeError, UnicodeEncodeError) as e:
            print(f"[LOG] Encoding error for {name}: {e}")
            return "Encoding error"
    return value


class _AsDictMixin:
    """Shared mixin providing ``as_dict()``.

    Consolidates into one place the identical 60-line serialization logic that
    had been copied across the two models DownloadRequest / UserProxy.
    """

    def as_dict(self):
        return {
            c.name: _serialize_column_value(c.name, getattr(self, c.name))
            for c in self.__table__.columns
        }


class DownloadRequest(_AsDictMixin, Base):
    __tablename__ = "download_requests"
    id = Column(Integer, primary_key=True, index=True)
    url = Column(String, nullable=False)
    original_url = Column(String, nullable=True)  # original URL (before parsing)
    file_name = Column(String)
    file_size = Column(String, nullable=True)  # file size (e.g. "6.98 GB")
    status = Column(Enum(StatusEnum), default=StatusEnum.pending)
    requested_at = Column(DateTime, default=datetime.datetime.now)
    started_at = Column(DateTime, nullable=True)  # actual download start time
    finished_at = Column(DateTime, nullable=True)
    error = Column(Text, nullable=True)
    downloaded_size = Column(Integer, default=0)
    total_size = Column(Integer, default=0)
    save_path = Column(String, nullable=True)
    password = Column(String, nullable=True)
    use_proxy = Column(Boolean, default=True)  # whether to use a proxy
    # 사용자가 이 행의 프록시 스위치를 직접 만졌다는 표시. download_route 가
    # auto/vpn/balance 이면 시작할 때마다 앱이 use_proxy 를 다시 정하는데, 그게
    # 사람이 방금 끈 VPN 을 조용히 되켜서 스위치가 장식처럼 보였다. 이 값이
    # True 면 경로 자동 선택은 이 행을 건너뛴다.
    proxy_pinned = Column(Boolean, default=False)

    # Persist the failure classification / retry policy (same values as error_messages.KIND_*)
    # These columns prevent the problems of text re-classification (whose meaning
    # shifts whenever the classification rules change) and of pinning dead from a
    # single observation.
    failure_kind = Column(String, nullable=True, index=True)
    attempt_count = Column(Integer, default=0)
    next_retry_at = Column(DateTime, nullable=True, index=True)
    last_probed_at = Column(DateTime, nullable=True)
    # Ring buffer of the most recent N=5 attempts (JSON array, each element {ts, stage, kind, raw, proxy})
    attempts_json = Column(Text, nullable=True)
    # Alternative links for the same file, next first (JSON array). The row
    # moves to the next one when its link is deleted, unparseable or held.
    mirror_urls = Column(Text, nullable=True)
    # Unpacking a finished archive: waiting (for other volumes), queued, running,
    # done or failed. Kept apart from ``status``: the download itself succeeded.
    extract_state = Column(String, nullable=True)
    extract_note = Column(String, nullable=True)  # the archives.py reason of a failure
    extract_path = Column(String, nullable=True)  # what came out of the archive

    @validates("file_name")
    def _drop_site_tag(self, _key, value):
        """Take the release-site tag off every name, wherever it came from.

        A filename is assigned from a dozen places — the preparse, the hoster
        page, Content-Disposition, the resume path — and a check at each one is
        a check that will be missed the next time a source is added. Normalising
        on the column catches them all, and catches them *before* the name
        reaches disk, so the saved file is clean too, not just the row.
        """
        return strip_site_tag(value) if isinstance(value, str) else value

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # progress is a transient field, not a DB column — it is temporarily set
        # on the instance so it can be included in the SSE broadcast on
        # stop/resume, then read by another request-handling flow.
        self.progress = 0


class UserProxy(_AsDictMixin, Base):
    __tablename__ = "user_proxies"

    id = Column(Integer, primary_key=True, index=True)
    address = Column(String, nullable=False)  # proxy address (URL or IP:PORT)
    proxy_type = Column(String, default="list")  # "list" or "single"
    is_active = Column(Boolean, default=True)  # active state
    added_at = Column(DateTime, default=datetime.datetime.now)
    last_used = Column(DateTime, nullable=True)
    description = Column(String, nullable=True)  # user description


class HostAdmissionState(Base):
    """Confirmed host limits must survive retries, row deletion, and restarts."""
    __tablename__ = "host_admission_state"

    slot_key = Column(String, primary_key=True)  # canonical host@transfer egress
    max_downloads = Column(Integer, nullable=True)  # learned cap, currently 1
    cooldown_until = Column(DateTime, nullable=True)


# Proxy status management table
class ProxyStatus(Base):
    __tablename__ = "proxy_status"
    id = Column(Integer, primary_key=True, autoincrement=True)
    ip = Column(String, nullable=False)
    port = Column(Integer, nullable=False)
    last_used_at = Column(DateTime, nullable=True)
    last_status = Column(String, nullable=True)  # 'success' or 'fail'
    last_failed_at = Column(DateTime, nullable=True)
    success = Column(Boolean, nullable=True)  # added for compatibility
