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

a = Analysis(
    [str(backend_dir / "main.py")],
    pathex=[str(backend_dir)],
    datas=[(str(f), "locales") for f in (backend_dir / "locales").glob("*.json")]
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
