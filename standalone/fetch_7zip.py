"""7-Zip 공식 실행 파일을 받아 지정한 폴더에 둔다: python fetch_7zip.py DEST

앱과 도커 이미지가 받은 압축을 풀 때 쓴다. 배포판에 든 7z 은 RAR 을 못 푸는 것이
많아 공식 빌드를 판과 해시까지 고정해 가져온다.
"""
import hashlib
import io
import platform
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

BASE = "https://github.com/ip7z/7zip/releases/download/26.07/"
SHA256 = {
    "7z2607-linux-x64.tar.xz": "727abe35ce156da6eb45c369467e2d10ca22939b647fe5c011745d9556a55615",
    "7z2607-linux-arm64.tar.xz": "0258c6db458e72ea7bdcf7537f5ea7a0668b6427dd87858aebec715a31d6149b",
    "7z2607-mac.tar.xz": "c3278c141c50d4dbd3a6e884a88ef25802f1b64bdbdd49ee1525c180c58cf400",
    "7z2607-x64.exe": "8e060d5a418d7f546bfe731676c8eccf7955f529f17b15a33bf4059200c37e49",
    "7zr.exe": "62eaefc9b69b9e9946438f552ba465521988c10611ed5e703e6bbb15747f2beb",
}


def fetch(name: str) -> bytes:
    with urllib.request.urlopen(BASE + name, timeout=60) as reply:
        data = reply.read()
    found = hashlib.sha256(data).hexdigest()
    if found != SHA256[name]:
        sys.exit(f"{name}: 해시가 다릅니다 ({found})")
    return data


def main(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        # 설치 파일은 7z 압축이다. 작은 7zr 로 풀어 실행 파일과 RAR 을 아는 dll 만 꺼낸다.
        for name in ("7zr.exe", "7z2607-x64.exe"):
            (dest / name).write_bytes(fetch(name))
        subprocess.run([str(dest / "7zr.exe"), "e", "-y", f"-o{dest}", str(dest / "7z2607-x64.exe"),
                        "7z.exe", "7z.dll", "License.txt"], check=True)
        for name in ("7zr.exe", "7z2607-x64.exe"):
            (dest / name).unlink()
        return
    if sys.platform == "darwin":
        archive, member = "7z2607-mac.tar.xz", "7zz"
    else:
        arch = "arm64" if platform.machine() in ("aarch64", "arm64") else "x64"
        archive, member = f"7z2607-linux-{arch}.tar.xz", "7zzs"  # 정적 빌드
    with tarfile.open(fileobj=io.BytesIO(fetch(archive))) as tar:
        for source, target in ((member, "7zz"), ("License.txt", "License.txt")):
            (dest / target).write_bytes(tar.extractfile(source).read())
    (dest / "7zz").chmod(0o755)


main(Path(sys.argv[1]))
