import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:ocproxy/app.dart';
import 'package:ocproxy/home.dart';
import 'package:ocproxy/plat.dart';
import 'package:ocproxy/ui.dart';

/// 정해 둔 대로 답하는 서버입니다.
class Server {
  Server(this.http) {
    http.listen((r) async {
      final a = (answers[r.uri.path] ?? (_) => (200, '{}'))(r);
      if (a == null) return; // 대답하지 않는 서버
      r.response
        ..statusCode = a.$1
        ..headers.contentType = ContentType.json
        ..write(a.$2);
      await r.response.close();
    });
  }
  static Future<Server> start() async => Server(await HttpServer.bind(InternetAddress.loopbackIPv4, 0));
  final HttpServer http;
  final answers = <String, (int, String)? Function(HttpRequest)>{};
  String get url => 'http://127.0.0.1:${http.port}';
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  HttpOverrides.global = null;
  late Server server;
  late App app;

  setUp(() async {
    server = await Server.start();
    app = App();
    await Future<void>.delayed(const Duration(milliseconds: 20));
    app.base = server.url;
  });
  tearDown(() async {
    app.dispose();
    await server.http.close(force: true);
  });

  test('서버가 이상하게 답해도 글이 든 오류만 나온다', () async {
    server.answers['/broken'] = (_) => (200, '{"a": ');
    server.answers['/no'] = (_) => (500, '{"detail": "안 됩니다"}');
    await expectLater(app.call('GET', '/broken'), throwsA(isA<ApiError>()));
    await expectLater(app.call('GET', '/no'), throwsA(isA<ApiError>().having((e) => e.text, 'text', '안 됩니다')));
    await server.http.close(force: true);
    await expectLater(app.call('GET', '/x'), throwsA(isA<Offline>()));
  });

  test('누른 동작이 어떤 오류로 끝나도 알림이 뜬다', () async {
    for (final bad in [() => throw StateError('x'), () => throw const FormatException(), () => throw ApiError('까닭'), () => (null as dynamic).foo()]) {
      app.toast = null;
      expect(await app.run(() async => bad()), false);
      expect(app.toast?.kind, 'fail');
    }
  });

  test('목록이 깨져서 와도 켜지고 까닭을 보여 준다', () async {
    server.answers['/api/auth/status'] = (_) => (200, '{"authentication_enabled": false}');
    server.answers['/api/locales'] = (_) => (200, '{"languages": "x"}');
    await app.boot();
    expect(app.ready, true);
    expect(app.bootError, isNotEmpty);
  });

  test('서버가 늦게 켜지면 스스로 다시 잇는다', () async {
    final port = server.http.port;
    await server.http.close(force: true);
    await app.boot();
    expect(app.bootError, contains('$port'));
    server = Server(await HttpServer.bind(InternetAddress.loopbackIPv4, port));
    server.answers.addAll(_healthy([]));
    await Future<void>.delayed(const Duration(seconds: 11));
    expect(app.bootError, '');
    expect(app.online, true);
  });

  test('잘못된 이벤트 뒤에 온 이벤트도 반영된다', () async {
    server.answers.addAll(_healthy([_row(1, 'a.zip', 'downloading')]));
    await app.boot();
    expect(app.bootError, '');
    for (final raw in ['', '{', '[]', '{"type":"status_update"}', '{"type":"waiting","data":{"id":1}}', '{"type":"batch_status_update","data":3}']) {
      app.onEvent(raw);
    }
    app.onEvent('{"type":"status_update","data":{"id":1,"status":"done"}}');
    expect(app.items.single.st, 'done');
  });

  test('진행률만 바뀐 이벤트는 따로 그리지 않고, 상태가 바뀌면 바로 그린다', () async {
    server.answers.addAll(_healthy([_row(1, 'a.zip', 'downloading')]));
    await app.boot();
    var drawn = 0;
    app.addListener(() => drawn++);
    app.onEvent('{"type":"status_update","data":{"id":1,"status":"downloading","progress":40}}');
    expect(drawn, 0);
    expect(app.units().single.p, 40);
    app.onEvent('{"type":"status_update","data":{"id":1,"status":"done"}}');
    expect(drawn, greaterThan(0));
  });

  testWidgets('표의 줄은 값이 바뀌면 새로 그려진다', (t) async {
    t.view.physicalSize = const Size(1280, 800);
    t.view.devicePixelRatio = 1;
    await t.runAsync(() async {
      server.answers.addAll(_healthy([_row(1, 'a.zip', 'stopped'), _row(2, 'b.zip', 'stopped')]));
      await app.boot();
    });
    await t.pumpWidget(MaterialApp(home: Scaffold(body: ListenableBuilder(listenable: app, builder: (_, _) => Home(app: app)))));
    Future<void> see(void Function() f, Finder what, int n) async {
      f();
      await t.pump();
      expect(what, findsNWidgets(n));
    }

    await see(() => app.onEvent('{"type":"filename_update","data":{"id":2,"filename":"new.zip"}}'), find.text('new.zip', findRichText: true), 1);
    await see(() => app.set(() => app.words = {...app.words, 'download_stopped': '멈춤'}), find.text('멈춤'), 2);
    await see(() => app.onEvent('{"type":"status_update","data":{"id":1,"status":"downloading"}}'), find.byType(Spin), 1);
    await see(() => app.onEvent('{"type":"status_update","data":{"id":1,"status":"done"}}'), find.byType(Spin), 0);
    await t.pumpWidget(const SizedBox());
    // 이벤트가 걸어 둔 시계를 시험이 끝나기 전에 치웁니다.
    app.dispose();
    app = await t.runAsync(() async => App()) as App;
  });

  test('없는 파일을 열면 까닭이 돌아온다', () async {
    expect(await openFile('/no/such/file'), isNotNull);
    expect(await reveal('/no/such/file'), isNotNull);
    expect(await launch(['no-such-program-x'], '까닭'), '까닭');
  });

  test('파일이 오천 개여도 바뀐 줄만 다시 만든다', () async {
    server.answers.addAll(_healthy([for (var i = 1; i <= 20; i++) _row(i, 'now.$i.bin', 'downloading')], [for (var i = 21; i <= 5000; i++) _row(i, i.isEven ? 'Some.Long.File.Name.2026.$i.part${i % 9}.rar' : 'Another long name without parts $i.mkv', 'done')]));
    await app.boot();
    expect(app.items.length, 5000);
    app.units();
    final w = Stopwatch()..start();
    for (var n = 0; n < 50; n++) {
      app.onEvent('{"type":"status_update","data":{"id":${n % 20 + 1},"status":"downloading","progress":$n}}');
      app.units();
    }
    w.stop();
    // 다시 쓴 줄에도 바뀐 값이 들어 있어야 합니다.
    expect(app.units().firstWhere((u) => u.id == '10').p, 49);
    app.onEvent('{"type":"status_update","data":{"id":22,"status":"failed"}}');
    expect(app.units().firstWhere((u) => u.kids.any((i) => i.id == 22)).st, 'fail');
    debugPrint('이벤트 한 건에 ${(w.elapsedMicroseconds / 50000).toStringAsFixed(2)} ms');
    // 시간은 기계마다 다르므로, 바뀌지 않은 줄을 다시 만들지 않는지로 확인합니다.
    final before = {...app.units()};
    app.onEvent('{"type":"status_update","data":{"id":1,"status":"downloading","progress":77}}');
    expect(app.units().where((u) => !before.contains(u)).map((u) => u.id), ['1']);
  });
}

Map<String, dynamic> _row(int id, String name, String st) => {'id': id, 'file_name': name, 'status': st, 'url': 'https://example.com/$id', 'requested_at': '2026-12-31T10:00:00'};

Map<String, (int, String)? Function(HttpRequest)> _healthy(List<Map<String, dynamic>> working, [List<Map<String, dynamic>> done = const []]) {
  (int, String)? Function(HttpRequest) j(Object o) => (_) => (200, jsonEncode(o));
  return {
    '/api/auth/status': j({'authentication_enabled': false}),
    '/api/locales': j({'languages': [{'code': 'ko', 'name': '한국어'}]}),
    '/api/locales/en.json': j({}),
    '/api/locales/ko.json': j({}),
    '/api/settings': j({'language': 'ko', 'theme': 'dark'}),
    '/api/downloads/working': j({'downloads': working, 'total_pages': 1}),
    '/api/downloads/completed': j({'downloads': done, 'total_pages': 1, 'total_count': done.length}),
    '/api/proxies/': j({'proxies': []}),
    '/api/proxies/available': j({'available': false}),
    '/api/hosters': j({'domains': []}),
    '/api/events': (_) => null,
  };
}
