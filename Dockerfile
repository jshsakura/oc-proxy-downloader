# 1단계: Svelte 프론트엔드 빌드
# CI logs in to Docker Hub before Buildx starts, so these pulls are authenticated.
# Public ECR began returning HTTP 429 before the build even reached our code.
FROM --platform=$BUILDPLATFORM docker.io/library/node:20-alpine AS frontend-build
WORKDIR /app/frontend

# 의존성 파일들만 먼저 복사하여 캐싱 최적화
COPY frontend/package*.json ./
RUN npm ci --ignore-scripts

# 소스 코드는 나중에 복사하여 의존성 변경이 없으면 재사용 가능
COPY frontend/ ./
# The grid layout is guarded by tests that read the stylesheet, not a browser —
# cheap enough to run in the image build, and the alternative was finding the
# breakage in a screenshot after deploy.
RUN npm test && npm run build

# 2단계: Python FastAPI 백엔드 + 정적 파일
# Authenticated Docker Hub pull; see the frontend stage note above.
FROM docker.io/library/python:3.11-slim AS backend

# Build arguments for multi-platform
ARG TARGETPLATFORM
ARG BUILDPLATFORM
ARG VERSION=dev

WORKDIR /app

# 시스템 패키지 설치 최적화 (단일 레이어)
# tzdata 필수: python:3.11-slim 에는 zoneinfo 가 없어 TZ=Asia/Seoul 이 해석되지
# 않고 datetime.now() 가 UTC 로 폴백된다. 그러면 requested_at 이 UTC 로 저장되어
# 프론트가 보내는 로컬(KST) 기간 경계와 9시간 어긋나 기간 검색이 깨진다.
RUN apt-get update && apt-get install -y \
    curl \
    tzdata \
    xvfb \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean

# Python 의존성 먼저 설치 (캐싱 최적화)
COPY backend/requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --upgrade pip && \
    pip install -r requirements.txt && \
    pip install beautifulsoup4

# 받은 압축을 푸는 7-Zip. 데비안 패키지는 RAR 을 못 푸는 판이 있어 공식 빌드를 쓴다.
COPY standalone/fetch_7zip.py /tmp/fetch_7zip.py
RUN python /tmp/fetch_7zip.py /opt/7zip && rm /tmp/fetch_7zip.py
ENV OC_7ZIP_DIR=/opt/7zip

# Chromium for the in-page-Turnstile fallback (DataNodes/Send.now). Installed into
# a shared location because the app runs as the unprivileged "appuser", which has
# no access to root's ~/.cache. --with-deps pulls the X/font/NSS libraries Chromium
# needs; Turnstile only issues a token to a headful browser, hence Xvfb above.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN apt-get update \
    && patchright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && apt-get clean \
    && rm -rf /ms-playwright/chromium_headless_shell-* /ms-playwright/ffmpeg-* \
    && chmod -R 755 /ms-playwright

# 백엔드 소스는 의존성 설치 후 복사 (소스 변경 시에만 재빌드)
COPY backend/ ./backend/

# 프론트엔드 빌드 결과 복사
COPY --from=frontend-build /app/frontend/dist ./backend/static

# 필요한 디렉토리 생성
RUN mkdir -p /downloads /config

# 환경변수 기본값
ENV DOWNLOAD_PATH=/downloads \
    CONFIG_PATH=/config \
    PUID=1000 \
    PGID=1000 \
    TZ=Asia/Seoul \
    PYTHONPATH=/app \
    DISPLAY=:99 \
    APP_VERSION=${VERSION}
    # 인증 관련 환경변수 (선택사항)
    # AUTH_USERNAME=admin \
    # AUTH_PASSWORD=your-secure-password \
    # JWT_SECRET_KEY=your-secret-key \
    # JWT_EXPIRATION_HOURS=24

EXPOSE 8000

# 시작 스크립트 생성
RUN echo '#!/bin/bash\n\
set -e\n\
\n\
# 사용자 그룹 생성\n\
if ! getent group appuser > /dev/null 2>&1; then\n\
    addgroup --gid $PGID appuser\n\
fi\n\
\n\
# 사용자 생성\n\
if ! getent passwd appuser > /dev/null 2>&1; then\n\
    adduser --disabled-password --gecos "" --uid $PUID --gid $PGID appuser\n\
fi\n\
\n\
# 디렉토리 권한 설정\n\
mkdir -p $DOWNLOAD_PATH $CONFIG_PATH\n\
chown -R $PUID:$PGID $DOWNLOAD_PATH $CONFIG_PATH\n\
chown -R $PUID:$PGID /app/backend\n\
\n\
# 타임존 설정\n\
export TZ=$TZ\n\
\n\
# Turnstile 캡차 우회용 가상 디스플레이.\n\
# 헤드리스 크로미움에는 Turnstile 이 토큰을 내주지 않으므로 headful 로 띄워야 한다.\n\
# 컨테이너를 재시작하면 /tmp 에 지난 실행의 잠금 파일이 남는다. 그대로 두면 Xvfb 가\n\
# "Server is already active" 로 바로 끝나고 브라우저 호스트가 전부 실패한다.\n\
rm -f "/tmp/.X${DISPLAY#:}-lock" "/tmp/.X11-unix/X${DISPLAY#:}"\n\
Xvfb "$DISPLAY" -screen 0 1280x1200x24 -nolisten tcp &\n\
\n\
# 애플리케이션 실행\n\
# --no-access-log: uvicorn 액세스 로그가 쿼리의 JWT(SSE token)를 평문으로 남긴다.\n\
# 요청 라인은 토큰을 마스킹하는 앱 미들웨어(api/middleware.py)가 이미 찍는다.\n\
cd /app && su appuser -c "DISPLAY=$DISPLAY PLAYWRIGHT_BROWSERS_PATH=$PLAYWRIGHT_BROWSERS_PATH python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --no-access-log"\n\
' > /start.sh && chmod +x /start.sh

CMD ["/start.sh"]
