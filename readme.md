# 🚀 OC Proxy Downloader

![Project Banner](https://raw.githubusercontent.com/jshsakura/oc-proxy-downloader/main/docs/banner.png)

**1fichier · MEGA · file-host download manager — proxy-based, runs as a Docker container or a Windows app**

A FastAPI + Svelte web app that resolves file-host links, queues downloads, and shows their status.

## ✨ Key Features

- 🚀 **1fichier Optimized**: Wait time detection and cooldown management. A spent daily quota is re-checked every 30 minutes, queued rows show their place in line and when it should free, and a busy slot pauses only that queue
- 🔐 **MEGA Support**: Public-link download with client-side AES decryption (filename, size, progress)
- 🧩 **Host-specific link resolution**: DataNodes, MegaUp, MediaFire, Pixeldrain, Bunkr, AkiraBox, VikingFile, Rootz, MixDrop, Rapidgator, and more ([full list of supported links](#-supported-links), limits below)
- 🔗 **Link containers**: MultiUp, FileCrypt, Linkcuy and OUO are unwrapped to the real file host. MultiUp mirrors are picked by MultiUp's own check and the next mirror is tried when one fails
- 🗂️ **Several links for one file**: register a file with more than one link; when one is stuck the downloader moves on to the next
- 🔄 **Smart Proxy**: Auto-rotation, failure detection, mixed local/proxy downloads
- 📊 **Real-time Monitoring**: SSE-based real-time status updates and progress display
- 🎯 **Concurrent Download Limits**: 8 global and 3 per host by default; one free 1fichier transfer per egress
- 📱 **Telegram Notifications**: Download completion/failure notification support
- 🌙 **Theme Support**: 11 themes (Light, Dark, Dracula, Nord, Solarized, Monokai, Ocean, Rose, Neon, Forest, Sunset) plus follow-the-system
- 🏷️ **Failures named by what you can do**: a failed row says whether the file is gone, needs your verification, needs a wait, or was refused by the host (see below)
- 🌐 **Multilingual**: 18 bundled UI languages
- 📱 **Responsive UI**: Mobile/Desktop optimized
- 🛡️ **Optional Authentication**: JWT-based security (optional)

## 🐳 Runtime (Docker is the target)

**This project is built for Docker.** Some hosts gate their downloads behind a
Cloudflare Turnstile widget embedded in the page, and clearing it takes a **real
browser** — headless never gets a token, so Chromium has to run against a virtual
display (Xvfb). Both ship **only in the Docker image**.

Running with `docker compose` brings **FlareSolverr up alongside the app**. There is
nothing to install or configure: the app reaches it by service name
(`http://flaresolverr:8191`).

```bash
docker compose up -d      # app + FlareSolverr together
```

> Installing the containers **separately** — TrueNAS or Synology apps, for instance —
> means service-name DNS does not resolve. Set **Settings → FlareSolverr URL** to
> `http://<host IP>:<published port>` instead.

The Windows executable **bundles no browser**, to stay a single portable file. Hosts
marked ❌ below are unsupported there, and adding such a link reports that right away.

## 🌩️ Host support

The [host parsing and failure matrix](docs/HOSTER_CASES.md) lists the current cases and retry policy.

| Host | Requires | Windows app |
|------|----------|-------------|
| 1fichier, MEGA | nothing | ✅ Works |
| Pixeldrain | nothing (public API) | ✅ Works |
| GoFile | The current guest website session; no registration/API key | Docker browser required for this flow |
| MediaFire | FlareSolverr when Cloudflare-challenged | 🟡 Works unless challenged |
| MegaUp | FlareSolverr (always) | ❌ Needs an external FlareSolverr |
| Buzzheavier | FlareSolverr (the file page is always behind Cloudflare) | ❌ Needs an external FlareSolverr |
| Bunkr | FlareSolverr when challenged | 🟡 Encrypted-CDN links may not resolve |
| **DataNodes** | **a browser (Turnstile captcha)** | ❌ **Docker only** |
| Send.now / Send.cm | Actual download forms in the normal browser session | Docker browser required for this flow |
| **AkiraBox** (`akirabox.com`, `akirabox.to`) | **Browser to issue a short-lived download URL** | ❌ **Docker only** |
| **VikingFile** (`vikingfile.com`, `vik1ngfile.site`, `vik1ngf1le.online`, `vikingf1le.us.to`) | **Browser and Turnstile captcha** | ❌ **Docker only** |
| **Rootz** (`rootz.so`) | **Browser to verify metadata and resolve the file URL** | ❌ **Docker only** |
| MixDrop | Nothing for the file page; a missing-file page is recognised right away instead of waiting for its button | Not verified |
| **Rapidgator** | **Browser and captcha; free tier is 500 MB per file, one file, one per 120 minutes** | ❌ **Docker only** |
| MultiUp | Mirror list lookup, then the chosen mirror's own flow | Depends on the mirror |
| OUO (`ouo.io`, `ouo.press`) | Resolved over plain HTTP first; a browser click is only the fallback | Works unless the fallback is needed |
| DataVaults | Follow actual free-download forms once each | Stop on human verification; no blanket host block |
| FileCrypt / Linkcuy | Extract public destinations or follow site navigation | FileCrypt: passes the security check and hands over a single file's real mirror (MediaFire, Google Drive, ...); several files need a manual choice |
| TeraBox (`/s/1…` share links) | Nothing. Resolved over the site's web API, no browser. A share with several files becomes one row per file, up to 200; add `?pwd=` for a password-protected share | 🟡 Add an ndus account cookie in Settings: it picks the fastest download server (measured 54 MiB/s against 0.08 MiB/s without, on a free account) and avoids anonymous refusals. QR sign-in needs the scanner inside the TeraBox app, not the phone's camera, and is not yet confirmed on a real phone |
| MomeryBox | Redirects to TeraBox; the example link prompts for login on download | ❌ Automated downloads unsupported |

### 🔗 Supported links

Registered does not mean proven. [HOSTER_CASES.md](docs/HOSTER_CASES.md) records which hosts were seen completing a real transfer; the lists below are what the downloader recognises.

**File hosts**

| Host | Domains |
|------|---------|
| 1fichier | `1fichier.com` |
| MEGA | `mega.nz` (public links, client-side decryption) |
| Pixeldrain | `pixeldrain.com` |
| GoFile | `gofile.io` |
| MediaFire | `mediafire.com` |
| MegaUp | `megaup.net` |
| Buzzheavier | `buzzheavier.com`, `bzzhr.co`, `bhvr.cc` |
| DataNodes | `datanodes.to` |
| Send.now / Send.cm | `send.now`, `send.cm`, `tusfiles.com`, `tusfiles.net` |
| AkiraBox | `akirabox.com`, `akirabox.to` |
| VikingFile | `vikingfile.com`, `vik1ngfile.site`, `vik1ngf1le.online`, `vikingf1le.us.to` |
| Rootz | `rootz.so` |
| MixDrop | `mixdrop.ag`, `mixdrop.top`, `mixdrop.co`, `mixdrop.to`, `mixdrop.sx`, `mixdrop.vc`, `mixdrop.ps`, `mixdrop.my`, `mixdrop.sn`, `mixdrop.click`, `mxdrop.top`, `mxdrop.to`, `mxdrop.click` |
| Rapidgator | `rapidgator.net` |
| Bunkr | `bunkr.si`, `.ru`, `.la`, `.is`, `.to`, `.ax`, `.black`, `.cr`, `.fi`, `.pk`, `.ph`, `.sk`, `.ci`, `.ws`, `.site`, `.media`, `bunkrr.su`, `bunkrr.ru` |
| TeraBox | `teraboxapp.com`, `terabox.app`, `terabox.com`, `1024terabox.com`, `1024tera.com`, `nephobox.com`, `terasharelink.com` (public shares, one row per file) |
| Google Drive | `drive.google.com`, `docs.google.com` (a public single file only) |
| DataVaults | `datavaults.co` (stops at human verification) |
| FileKeeper, DooDrive, ClicknUpload, FileRio, FRDL, LetsUpload, BowFile, Uptobox, SolidFiles, BayFiles, Qiwi | `filekeeper.net`, `doodrive.com`, `clicknupload.*` and `clickndownload.org`, `filerio.in`, `frdl.my`, `letsupload.io`, `bowfile.com`, `uptobox.com`, `solidfiles.com`, `bayfiles.com`, `qiwi.gg` |
| Other HTTP links | Any direct file URL. HTML or JSON error pages are rejected before saving |

**Link containers**

| Container | Domains |
|-----------|---------|
| MultiUp | `multiup.io` |
| FileCrypt | `filecrypt.cc`, `filecrypt.co`, `filecrypt.to` |
| Linkcuy | `linkcuy.com` |
| OUO | `ouo.io`, `ouo.press` |
| MomeryBox | `momerybox.com` (redirects to TeraBox) |

`zippyshare.com` is recognised only to report that the service has shut down. Aliases share one queue and one limit with their main domain.

Browser-based link resolution runs **one link at a time per site**. Waiting for a
turn does not consume a failure retry. AkiraBox, VikingFile, and Rootz resolve
their file URL once when the download slot is available; a failed resolution does
not cycle through multiple proxies. GoFile and VikingFile have three overlapping completed
transfers verified on this route. Other and unverified hosts default to one.
The global default is eight; the configured per-host value of three is a ceiling.
Aliases share admission. Slots cover metadata, resolution and the entire transfer.
Retries are conservative: no immediate reparse/reconnect, no automatic retries for
captcha, parsing or access refusal; at most one delayed transient retry after 30 minutes.
HTTP 429 pauses the host queue, respecting `Retry-After`. An explicit single-file
refusal lowers that host's limit to one. Confirmed caps and cooldowns are stored
in SQLite and restored before queue startup, surviving retries and restarts.

> Turnstile and free-download limits vary by host and egress address. A resolved
> link can still be refused by the file server when the transfer begins.

AkiraBox serves files from several storage nodes: `*.akirabox.xyz` and regional
nodes under `*.akirabox.com`. For some files the node refuses a freshly issued
signed URL with `The link is not available at this time.` The downloader reports
that storage refusal and stops automatic retries. Files on another node may still
work, so use another mirror or wait for the host to restore the file.

### Containers and completion rules

A container keeps the original URL and admits a single destination by its actual host.
Several files, parts or mirrors need an explicit choice. HTML or JSON error pages,
missing or empty files and length mismatches never become completed downloads. A single
missing or inactive observation never removes a collected link. When a stream is cut
mid-transfer (reset, TLS record drop), the downloader resumes the same URL from the
`.part` file instead of starting over.

### Failure labels

A failed row is named by what you can do about it, and only a failure the app cannot
explain stays red. The full reason and the next step are in the detail dialog.

| Label | Meaning | What to do |
|-------|---------|------------|
| **File gone** (brown) | The host says the file is missing or the link is dead | Use another mirror; the link is kept, never removed automatically |
| **Needs you** (orange) | A captcha, login or human check is required | Finish it on the site, or use another mirror |
| **Wait needed** (lime) | Free slot busy, rate limit or daily quota | Retry later; a busy 1fichier slot pauses the rest of that queue, and a spent quota is re-checked every 30 minutes |
| **Host refused** (teal) | The host or its storage server refused the transfer | Use another mirror, or retry when the host recovers |
| **Failed** (red) | The app could not classify the error | Check the logs |

A queue paused because a host was busy shows as **stopped**, not failed, and can be
resumed from the row.

![Failure detail](https://github.com/jshsakura/oc-proxy-downloader/blob/main/docs/preview/preview2.png?raw=true)

---

<div align="center">
  <img src="https://github.com/jshsakura/oc-proxy-downloader/blob/main/docs/preview/preview1.png?raw=true" alt="OC Proxy Downloader" style="max-width: 700px; border-radius: 12px; margin-bottom: 1rem;" />
  <br/>
  <a href="https://www.opencourse.kr/1fichier-oc-proxy-downloader/">📚 Detailed Installation Guide</a> | <a href="README_KR.md">🇰🇷 한국어 문서</a>
</div>

---

## 🛠️ Tech Stack

### Backend
- **FastAPI**: High-performance async web framework
- **SQLAlchemy**: ORM and database management
- **SQLite**: Main database
- **aiohttp**: Async HTTP client (download/proxy)
- **SSE**: Server-Sent Events for real-time communication

### Frontend
- **Svelte**: Compile-based reactive framework
- **Vite**: Fast development server and build tool
- **SSE**: Real-time status update reception

### Infrastructure
- **Docker**: Containerized deployment
- **Docker Compose**: Development/production environment management

## 🚀 Installation

### 🐳 Docker Compose Installation (Recommended)

```bash
# 1. Download project
curl -O https://raw.githubusercontent.com/jshsakura/oc-proxy-downloader/main/docker-compose.yml

# 2. Create directories
mkdir -p downloads backend/config

# 3. Run
docker compose up -d
```

### 🪟 Windows Executable

We provide a standalone executable for Windows users:

1. Download the latest Windows version from **[Releases](https://github.com/jshsakura/oc-proxy-downloader/releases)**
2. Run `oc-proxy-downloader-windows.exe`
3. Access **http://localhost:8000** to use

> **Note**: The Windows executable runs without Docker, but does not include Chromium or Xvfb. Docker-only hosts in the table above are unavailable there.

### 🔧 Docker Compose Configuration Examples

#### General Linux Environment

```yaml
# docker-compose.yml
services:
  oc-proxy-downloader:
    image: jshsakura/oc-proxy-downloader:latest
    container_name: oc-proxy-downloader
    environment:
      - TZ=Asia/Seoul
      - PUID=1000
      - PGID=1000
      # Security (optional)
      # - AUTH_USERNAME=admin
      # - AUTH_PASSWORD=secure123
      # - JWT_SECRET_KEY=your-random-secret-key
    volumes:
      - ./downloads:/downloads
      - ./backend/config:/config
    ports:
      - "8000:8000"
    restart: unless-stopped
```

#### Synology NAS Environment

```yaml
# docker-compose.yml (Synology)
services:
  oc-proxy-downloader:
    image: jshsakura/oc-proxy-downloader:latest
    container_name: oc-proxy-downloader
    environment:
      - TZ=Asia/Seoul
      - PUID=1026    # Synology user ID (check with id command)
      - PGID=100     # Synology users group ID
      # Security (optional)
      # - AUTH_USERNAME=admin
      # - AUTH_PASSWORD=secure123
      # - JWT_SECRET_KEY=your-random-secret-key
    volumes:
      - /volume1/docker/oc-proxy/downloads:/downloads
      - /volume1/docker/oc-proxy/config:/config
    ports:
      - "8000:8000"
    restart: unless-stopped
```

> **Synology Users Note**: SSH into your NAS and use the `id` command to check your PUID

## ⚙️ Environment Variables

### Basic Configuration
| Variable | Default | Description |
|----------|---------|-------------|
| `TZ` | `Asia/Seoul` (Docker image) | System timezone setting |
| `PUID` | `1000` | File owner ID (permission management) |
| `PGID` | `1000` | File group ID (permission management) |

### Security Settings (Optional)
| Variable | Default | Description |
|----------|---------|-------------|
| `AUTH_USERNAME` | - | Web login ID (no auth if not set) |
| `AUTH_PASSWORD` | - | Web login password |
| `JWT_SECRET_KEY` | default | JWT token encryption key (must change in production) |

> **⚠️ Security Warning**: In production, always set `JWT_SECRET_KEY` to a secure random string.

### Advanced Settings (Optional)
| Variable | Default | Description |
|----------|---------|-------------|
| `API_TOKEN` | generated if unset | Server-to-server `/api/*` token (`X-API-Key`) |
| `FLARESOLVERR_URL` | `http://flaresolverr:8191` (Compose) | FlareSolverr endpoint |

Download concurrency is configured in `/config/config.json` or the web settings,
not through environment variables. Defaults: `max_concurrent_downloads=8`,
`max_per_host_downloads=3`.

## 📁 Directory Structure

```
oc-proxy-downloader/
├── downloads/           # Downloaded files storage
├── backend/config/      # Configuration files and database
│   ├── downloads.db    # SQLite database
│   └── config.json     # App configuration file
└── docker-compose.yml  # Docker Compose configuration
```

## 🚀 Usage

1. Access **http://localhost:8000**
2. Add proxies in **Settings** → **Proxy Management** if needed
3. Enter a supported host URL and start the download
4. Monitor **real-time progress** and **proxy status**

## 🔧 Development Environment

```bash
# Clone repository
git clone https://github.com/jshsakura/oc-proxy-downloader.git
cd oc-proxy-downloader

# Run development environment
docker compose up -d --build

# Check logs
docker compose logs -f
```

### Backend Development
```bash
cd backend
python -m venv venv
source venv/bin/activate  # Windows: .\venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

### Frontend Development
```bash
cd frontend
npm install
npm run dev
```

## 📊 Monitoring

```bash
# Check container status
docker ps

# Check resource usage
docker stats oc-proxy-downloader

# Real-time logs
docker compose logs -f

# Health check
curl http://localhost:8000/api/auth/status
```

## 🆘 Troubleshooting

### Container Startup Failure
```bash
# Check logs
docker compose logs oc-proxy-downloader

# Permission issues (Linux/macOS)
sudo chown -R 1000:1000 downloads backend/config
```

### Port Conflicts
```bash
# Change the Compose ports mapping to "8080:8000", then restart
docker compose up -d
```

### Cache Issues
```bash
# Rebuild without cache
docker compose build --no-cache
docker compose up -d
```

## 📞 Support

- 📋 **Report Issues**: [GitHub Issues](https://github.com/jshsakura/oc-proxy-downloader/issues)
- 💬 **Discussions**: [GitHub Discussions](https://github.com/jshsakura/oc-proxy-downloader/discussions)
- 📖 **Detailed Guide**: [Installation Guide](https://www.opencourse.kr/1fichier-oc-proxy-downloader/)
- 🇰🇷 **Korean Documentation**: [README_KR.md](README_KR.md)

## 📄 License

This project is distributed under the MIT License.

---

**⭐ If this project helped you, please give it a Star!**
