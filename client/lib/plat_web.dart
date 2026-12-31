import 'dart:async';
import 'dart:js_interop';

import 'package:web/web.dart' as web;

const installed = false;

/// 웹에서는 같은 주소의 서버를 씁니다.
String apiOrigin() => web.window.location.origin;

String? readToken() => web.window.localStorage.getItem('auth_token');

void writeToken(String? t) => t == null ? web.window.localStorage.removeItem('auth_token') : web.window.localStorage.setItem('auth_token', t);

String? readPref(String k) => web.window.localStorage.getItem(k);

void writePref(String k, String? v) => v == null ? web.window.localStorage.removeItem(k) : web.window.localStorage.setItem(k, v);

/// http 로 연 화면에서는 클립보드 API 가 없어 예전 복사 명령을 씁니다.
void copyText(String t) {
  if (web.window.isSecureContext) {
    web.window.navigator.clipboard.writeText(t);
    return;
  }
  final box = web.HTMLTextAreaElement()
    ..value = t
    ..style.position = 'fixed'
    ..style.opacity = '0';
  web.document.body!.append(box);
  box.select();
  web.document.execCommand('copy');
  box.remove();
}

/// 클립보드의 글자입니다. https 가 아니거나 권한이 없으면 null 입니다.
Future<String?> pasteText() async {
  if (!web.window.isSecureContext) return null;
  try {
    return (await web.window.navigator.clipboard.readText().toDart).toDart;
  } catch (_) {
    // 사용자가 권한을 거절하면 브라우저가 DOMException 을 던집니다.
    return null;
  }
}

/// 브라우저 탭의 제목입니다.
void setTitle(String t) => web.document.title = t;

void openUrl(String url) => web.window.open(url, '_blank', 'noopener');

const hasEngine = false;

Future<({String url, String password})> startEngine(void Function() onExit) => throw UnsupportedError('web');

Future<void> stopEngine() async {}

Future<String?> pickFolder() async => null;

void openFile(String path) {}

void reveal(String path) {}

/// 실시간 이벤트를 한 건씩 흘려보냅니다. 끊기면 브라우저가 다시 잇습니다.
Stream<String> events(String url) {
  late web.EventSource es;
  final c = StreamController<String>();
  c.onListen = () {
    es = web.EventSource(url);
    es.onmessage = ((web.MessageEvent e) => c.add((e.data as JSString).toDart)).toJS;
  };
  c.onCancel = () => es.close();
  return c.stream;
}
