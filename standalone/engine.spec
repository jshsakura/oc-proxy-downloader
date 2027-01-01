# -*- mode: python ; coding: utf-8 -*-
"""
데스크톱 앱(client/)이 안에 품는 다운로드 엔진.

oc-proxy-downloader.spec 과 다른 점:
- 폴더로 뽑는다(onedir). 단일 파일은 켤 때마다 압축을 풀고 프로세스가 둘이 되어,
  앱이 엔진을 끌 때 자식이 남는다.
- 스벨트 화면을 넣지 않는다. 화면은 플러터 앱이 그린다.
- patchright 의 드라이버(node)를 넣는다. 사용자 PC 의 크롬이나 엣지를 이것으로 움직인다.
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

backend_dir = Path("../backend").resolve()
if not any(Path("7zip").glob("7z*")):
    raise SystemExit("7zip 폴더가 없습니다: python fetch_7zip.py 7zip 을 먼저 실행하세요")

a = Analysis(
    [str(backend_dir / "main.py")],
    pathex=[str(backend_dir)],
    # fetch_7zip.py 가 먼저 받아 둔다. 윈도우의 7z.dll 이 RAR 을 푼다.
    binaries=[(str(f), "7zip") for f in Path("7zip").glob("7z*")],
    datas=[(str(f), "7zip") for f in Path("7zip").glob("License.txt")]
    + [(str(f), "locales") for f in (backend_dir / "locales").glob("*.json")]
    + collect_data_files("patchright")
    + collect_data_files("cloudscraper"),
    hiddenimports=[
        *(m for package in ("api", "core", "services", "utils") for m in collect_submodules(package)),
        "uvicorn.lifespan.on",
        "uvicorn.protocols.http.auto",
        "uvicorn.protocols.websockets.auto",
        "uvicorn.loops.auto",
        "sqlalchemy.dialects.sqlite",
        # passlib 은 이름으로 모듈을 찾아 정적 분석에 잡히지 않는다.
        *collect_submodules("passlib.handlers"),
        "bcrypt",
    ],
    excludes=["tkinter", "matplotlib", "numpy", "scipy"],
)

exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name="ocproxy-engine", console=True)
COLLECT(exe, a.binaries, a.datas, name="engine")
