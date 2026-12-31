# ocproxy 앱

플러터로 만든 화면이다. 두 가지로 쓴다.

- **설치형(윈도우, 맥, 리눅스)**: 다운로드 엔진을 안에 품고 그 PC 에서 직접 받는다. 서버가 필요 없다.
- **웹**: `flutter build web` 결과를 백엔드와 같은 주소에서 서빙한다.

## 설치형의 구조

앱이 켜지면 `engine/ocproxy-engine` 을 127.0.0.1 의 빈 포트에 띄우고, 이번 실행에만 쓰는 비밀번호로 로그인한다.
엔진은 `backend/` 를 PyInstaller 로 묶은 것이다(`standalone/engine.spec`). 앱이 닫히거나 죽으면 엔진도 꺼진다.

플레어솔버와 캡차용 크로미움 대신 PC 에 깔린 크롬이나 엣지를 쓴다(`backend/core/desktop_browser.py`).
확인이 필요한 호스트에서는 브라우저 창이 잠깐 뜬다.

자료 위치: 윈도우 `%APPDATA%\ocproxy`, 맥 `~/Library/Application Support/ocproxy`, 리눅스 `~/.config/ocproxy`.

## 빌드

`.github/workflows/desktop.yml` 이 세 운영체제의 묶음을 만들고, 실제로 켜서 엔진이 응답하는지 확인한다.

## 설치형에만 있는 기능

`lib/desk_io.dart` 가 운영체제와 이어지는 일을 맡는다. 웹 빌드에서는 `lib/desk_web.dart` 의 빈 구현이 쓰인다.

- 창을 닫아도 트레이에서 계속 받는다. 앱을 또 켜면 먼저 켜진 앱의 창이 나온다.
- 지원하는 사이트의 링크를 복사하거나, 링크가 적힌 파일을 끌어다 놓으면 받을지 묻는다. 맥은 처음에 꺼져 있다.
- 창이 가려져 있으면 완료와 실패를 시스템 알림으로 띄운다.
- 받는 동안 절전을 막고, 다 받으면 앱 끄기, 절전, PC 끄기를 할 수 있다.
- 새 판이 나오면 설정에서 받아 설치한다. 리눅스는 릴리스 페이지를 연다.
- 단축키: 붙여넣어 받기 Ctrl+V, 링크 칸 Ctrl+N, 검색 Ctrl+F, 설정 Ctrl+, , 창 닫기 Ctrl+W (맥은 Command).

리눅스는 실행할 때 `libayatana-appindicator3` 가 필요하다.
