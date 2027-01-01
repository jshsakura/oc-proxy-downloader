import os
import sys
from pathlib import Path
import json
import secrets
import shutil
import tempfile
import threading
import time

# Environment-specific config directory setup
# 1. OC_CONFIG_DIR environment variable (set when running standalone)
# 2. CONFIG_PATH environment variable (set in Docker environment)
# 3. Default: backend/config (local development)
if os.environ.get("OC_CONFIG_DIR"):
    CONFIG_DIR = Path(os.environ["OC_CONFIG_DIR"])
    IS_STANDALONE = True
    print(f"[DEBUG] Standalone CONFIG_DIR: {CONFIG_DIR}")
elif os.environ.get("CONFIG_PATH"):
    CONFIG_DIR = Path(os.environ["CONFIG_PATH"])
    IS_STANDALONE = False
    print(f"[DEBUG] Docker CONFIG_DIR: {CONFIG_DIR}")
else:
    CONFIG_DIR = Path(__file__).parent.parent / "config"
    IS_STANDALONE = False
    print(f"[DEBUG] Local CONFIG_DIR: {CONFIG_DIR}")

# Ensure CONFIG_DIR is created
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = CONFIG_DIR / "config.json"
print(f"[DEBUG] CONFIG_FILE path: {CONFIG_FILE}")

def get_default_download_path():
    """Return default download path by environment"""
    if IS_STANDALONE:
        # Standalone: User downloads folder
        # Use standard downloads folder path
        try:
            if sys.platform.startswith('win'):
                # Windows user downloads folder
                home_downloads = str(Path.home() / "Downloads")
                print(f"[DEBUG] Windows download path: {home_downloads}")

                # Create folder if it doesn't exist
                downloads_path = Path(home_downloads)
                downloads_path.mkdir(exist_ok=True)

                return home_downloads
            else:
                # Linux/Mac downloads folder
                home_downloads = str(Path.home() / "Downloads")
                print(f"[DEBUG] Linux/Mac download path: {home_downloads}")

                # Create folder if it doesn't exist
                downloads_path = Path(home_downloads)
                downloads_path.mkdir(exist_ok=True)

                return home_downloads
        except Exception as e:
            # Final fallback: downloads folder in current directory
            fallback_path = str(Path.cwd() / "downloads")
            print(f"[ERROR] Download path setup failed, using fallback: {fallback_path}, error: {e}")
            Path(fallback_path).mkdir(exist_ok=True)
            return fallback_path
    elif os.environ.get("CONFIG_PATH"):
        # Docker environment: /downloads
        return "/downloads"
    else:
        # Local development: downloads folder in project
        project_root = Path(__file__).parent.parent.parent
        return str(project_root / "downloads")

DEFAULT_CONFIG = {
    "download_path": get_default_download_path(),
    "theme": "light",
    "language": "ko",
    # FlareSolverr endpoint for Cloudflare-protected hosts (MegaUp/GoFile/etc.).
    # Empty → fall back to the FLARESOLVERR_URL env var, then http://localhost:8191.
    "flaresolverr_url": "",
    # Smart-download concurrency. The global ceiling bounds total simultaneous
    # downloads; the per-host cap keeps a few big files on one host from starving
    # small files on another host (each host gets its own queue). See download_core.
    "max_concurrent_downloads": 8,
    "max_per_host_downloads": 3,
    # Connections one file is fetched over. Used only for plain links and MEGA;
    # hosts that limit free visitors keep a single one. 1 turns it off.
    "connections_per_file": 4,
    # Total download speed in MB/s across every transfer. 0 means no limit.
    "speed_limit_mb": 0,
    # Below this size (MB), the Telegram start notification is suppressed so a
    # small file sends only one (completion) message instead of a near-
    # simultaneous start+complete pair. 0 disables the suppression.
    "telegram_small_file_threshold_mb": 100,
    # Max hoster pages parsed at once (cloudscraper/FlareSolverr are CPU-heavy).
    # Bulk-adding many links queues their parses instead of thrashing the CPU and
    # stalling the API. Applied as the asyncio default thread-pool size at startup.
    "parse_concurrency": 3,
    # Which egress a download leaves through. Host limits (1fichier's max-1, the
    # per-site caps) are enforced per IP by the hoster, so a second egress is a
    # second set of slots rather than a share of the same one.
    #   "manual"  - the app does not choose; the item's own proxy toggle stands
    #               (previous behaviour, and the default)
    #   "direct"  - always the host's own connection, clearing any leftover toggle
    #   "vpn"     - always through the configured single proxy
    #   "auto"    - start direct; on a non-definitive failure retry via the proxy
    #   "balance" - take whichever egress has a free slot, preferring direct
    # "vpn"/"auto"/"balance" need at least one active proxy or they fall back to
    # direct, so turning this on without a proxy configured changes nothing.
    "download_route": "manual",
    # Hosts that will not serve a given egress at all — checked before any route
    # (including "manual") so a per-item toggle cannot aim a download at an
    # egress that cannot work. Measured across the whole download table:
    #
    #   datanodes.to   direct: 1168 done /  2 failed
    #                  vpn:       0 done / 24 failed
    #
    # The captcha SOLVES over the VPN and only the download link is withheld, so
    # each VPN attempt burned a browser captcha — the most expensive, most
    # serialized resource here — and held a host slot, to reach a certain
    # failure. 1fichier is deliberately absent: it works over the VPN (7 done /
    # 2 failed) and its per-IP free-tier throttle is exactly what a second
    # egress is good for.
    #
    # It lives here rather than in code because it was measured against exactly
    # one VPN exit (Surfshark JP). A different exit may work fine, and a hoster
    # can change its mind, so set a host to [] to lift its denial or add your own
    # once you have measured it. {} disables the whole thing.
    "host_egress_deny": {"datanodes.to": ["vpn"]},
    # TeraBox answers some anonymous share downloads with a refusal. The `ndus`
    # cookie of a logged-in account is what the web app sends instead.
    "terabox_ndus": "",
    # Unpack archives once every volume has arrived. Off on a server, where other
    # programs pick the archives up and a second copy only fills the disk.
    "auto_extract": os.environ.get("OC_DESKTOP") == "1",
    # Passwords to try, one per line. Sites use the same one for everything.
    "archive_passwords": "",
    "delete_archives_after_extract": False,
}

# Credentials that must never leave the server in readable form. They grant
# control of a Telegram bot and a 1fichier account, so the settings API returns a
# placeholder and the stored value is kept when that placeholder comes back.
SECRET_CONFIG_KEYS = frozenset({
    "telegram_bot_token",
    "fichier_password",
    # TeraBox's login cookie: it is the account, so it stays server-side too.
    "terabox_ndus",
    # The API token is revealed only through its own dedicated endpoint, never in
    # the general settings payload.
    "api_token",
})
SECRET_PLACEHOLDER = "********"
RETIRED_CONFIG_KEYS = frozenset({"terabox_email", "terabox_password"})


def mask_secrets(config: dict) -> dict:
    """A copy of ``config`` with stored credentials replaced by the placeholder."""
    return {
        key: SECRET_PLACEHOLDER if key in SECRET_CONFIG_KEYS and value else value
        for key, value in config.items()
        if key not in RETIRED_CONFIG_KEYS
    }


def restore_masked_secrets(incoming: dict, stored: dict) -> dict:
    """Put back any credential the client echoed as the placeholder.

    The settings form round-trips whatever it was shown, so without this a save
    from an unchanged form would overwrite the real credential with asterisks.
    """
    return {
        key: stored.get(key, "") if key in SECRET_CONFIG_KEYS and value == SECRET_PLACEHOLDER else value
        for key, value in incoming.items()
        if key not in RETIRED_CONFIG_KEYS
    }


_CONFIG_LOCK = threading.RLock()


def _patiently(action):
    """Windows refuses a file for a moment while a virus scanner holds it."""
    for _ in range(5 if sys.platform == "win32" else 0):
        try:
            return action()
        except PermissionError:
            time.sleep(0.1)
    return action()


def _read_stored() -> dict:
    """What the settings file holds. ValueError when it is not a settings file."""
    stored = json.loads(_patiently(lambda: CONFIG_FILE.read_text(encoding="utf-8")))
    if not isinstance(stored, dict):
        raise ValueError("config.json 이 설정 파일의 모양이 아닙니다")
    return stored


def _keep_broken_config() -> None:
    """Copy an unreadable settings file aside before a save replaces it."""
    kept = CONFIG_FILE.with_name(f"config.broken-{time.strftime('%Y%m%d-%H%M%S')}.json")
    shutil.copy2(CONFIG_FILE, kept)
    print(f"[ERROR] 읽을 수 없는 설정 파일을 {kept.name} 으로 남겼습니다")


def _atomic_write_json(target_file: Path, payload: dict) -> None:
    target_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{target_file.name}.",
        suffix=".tmp",
        dir=str(target_file.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=4, ensure_ascii=False)
            f.flush()
        _patiently(lambda: os.replace(tmp_path, target_file))
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise


def get_config():
    with _CONFIG_LOCK:
        # Create CONFIG_DIR
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)

        if CONFIG_FILE.exists():
            try:
                stored = _read_stored()
                # Defaults first, stored on top: a config.json written by an older
                # version is missing keys added since, and reading those as None makes
                # new settings look unset in the UI and unusable in code.
                return {
                    key: value for key, value in {**DEFAULT_CONFIG, **stored}.items()
                    if key not in RETIRED_CONFIG_KEYS
                }
            except ValueError:
                print("[ERROR] config.json is corrupted or empty. Using default config in memory without overwriting file.")
                return DEFAULT_CONFIG.copy()
        # If the file is missing, create it with the defaults
        try:
            _atomic_write_json(CONFIG_FILE, DEFAULT_CONFIG)
        except OSError as error:
            print(f"[WARN] 설정 파일을 만들지 못했습니다: {error}")
        return DEFAULT_CONFIG.copy()


def save_config(config, *, merge: bool = True) -> bool:
    """Persist settings, merging into what is already stored by default.

    A partial payload used to replace the whole file: POSTing one key wiped the
    Telegram token, the 1fichier credentials and the paths along with it. The web
    form always sends every field so it never showed there, but any other caller
    (the API token exists precisely so there are others) could destroy the config
    with a single well-formed request. Merging makes a partial write mean
    "change these keys", which is what every caller already assumed.

    Pass merge=False to replace wholesale — only for callers that genuinely hold
    the complete config. False means the file is not writable and nothing was kept.
    """
    with _CONFIG_LOCK:
        try:
            payload = config
            if merge:
                try:
                    payload = {**_read_stored(), **config}
                except FileNotFoundError:
                    payload = config
                except ValueError:
                    _keep_broken_config()
            _atomic_write_json(CONFIG_FILE, {
                key: value for key, value in payload.items()
                if key not in RETIRED_CONFIG_KEYS
            })
        except PermissionError:
            print(f"[WARN] Cannot write to config file: {CONFIG_FILE}")
            print("[WARN] Config changes will not be persisted")
            return False
    return True


API_TOKEN_KEY = "api_token"
_API_TOKEN_BYTES = 32  # 256-bit, urlsafe → ~43 chars


def _generate_api_token() -> str:
    return secrets.token_urlsafe(_API_TOKEN_BYTES)


def get_or_create_api_token() -> str:
    """The stored server-to-server API token, generated and persisted on first use.

    Lives in config.json (not an env var), so it can be shown and rotated from the
    app itself. Returns the same value until regenerated.
    """
    config = get_config()
    token = (config.get(API_TOKEN_KEY) or "").strip()
    if not token:
        token = _generate_api_token()
        config[API_TOKEN_KEY] = token
        save_config(config)
    return token


def regenerate_api_token() -> str:
    """Mint a fresh token and persist it, revoking the previous one."""
    config = get_config()
    token = _generate_api_token()
    config[API_TOKEN_KEY] = token
    save_config(config)
    return token


def resolve_download_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else Path(__file__).parent.parent / path


def get_download_path():
    env_path = os.environ.get("DOWNLOAD_PATH")
    path = Path(env_path) if env_path else resolve_download_path(get_config().get("download_path") or DEFAULT_CONFIG["download_path"])
    path.mkdir(parents=True, exist_ok=True)
    return path
