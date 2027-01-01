import 'dart:async';
import 'dart:convert';
import 'dart:io';
import 'dart:math';

import 'package:file_selector/file_selector.dart';
import 'package:flutter/services.dart';

import 'engine_error.dart';

/// 설치형인지 알려 줍니다. 설치형만 서버 주소를 고를 수 있습니다.
const installed = true;

/// 이 앱의 자료 폴더입니다. 운영체제가 정한 사용자 자리에 둡니다.
final _home = () {
  final e = Platform.environment;
  return Platform.isWindows
      ? '${e['APPDATA']}\\ocproxy'
      : Platform.isMacOS
          ? '${e['HOME']}/Library/Application Support/ocproxy'
          : '${e['XDG_CONFIG_HOME'] ?? '${e['HOME']}/.config'}/ocproxy';
}();
final _sep = Platform.pathSeparator;
final _file = File('$_home${_sep}app.json');

final Map<String, dynamic> _prefs = _load();

Map<String, dynamic> _load() {
  try {
    final j = _file.existsSync() ? jsonDecode(_file.readAsStringSync()) : null;
    if (j is Map) return {for (final e in j.entries) if (e.value is String) '${e.key}': e.value};
  } on Exception catch (e) {
    // 저장 도중 꺼져 파일이 깨졌거나 읽을 수 없어도 앱은 켜져야 하므로 처음 상태로 시작합니다.
    logError('app.json: $e');
  }
  return {};
}

String? readPref(String k) => _prefs[k] as String?;

/// 파일에 쓰지 못해도 이번 실행 동안은 바뀐 값을 씁니다.
void writePref(String k, String? v) {
  v == null ? _prefs.remove(k) : _prefs[k] = v;
  try {
    _file.parent.createSync(recursive: true);
    final tmp = File('${_file.path}.tmp')..createSync();
    // 로그인 토큰이 들어가므로 다른 사용자가 읽지 못하게 합니다. 윈도우는 사용자 폴더의 권한을 따릅니다.
    if (!Platform.isWindows) Process.runSync('chmod', ['600', tmp.path]);
    tmp.writeAsStringSync(jsonEncode(_prefs), flush: true);
    tmp.renameSync(_file.path);
  } on IOException catch (e) {
    logError('app.json: $e');
  }
}

final _log = File('$_home${_sep}app.log');
String _logged = '';

/// 아무도 처리하지 못한 오류를 앱 자료 폴더의 app.log 에 남깁니다. 되풀이되는 같은 오류는 한 번만 적습니다.
void logError(Object error, [StackTrace? stack]) {
  final text = '$error\n${stack ?? ''}';
  if (text == _logged) return;
  _logged = text;
  stderr.writeln(text);
  try {
    _log.parent.createSync(recursive: true);
    if (_log.existsSync() && _log.lengthSync() > 1 << 20) _log.renameSync('${_log.path}.old');
    _log.writeAsStringSync('${DateTime.now().toIso8601String()} $text\n', mode: FileMode.append);
  } on FileSystemException {
    // 기록을 남길 자리가 없습니다. 기록 때문에 앱이 멈추면 안 됩니다.
  }
}

/// 고른 서버 주소입니다. 아직 고르지 않았으면 빈 글자입니다.
String apiOrigin() => readPref('server') ?? '';
String? readToken() => readPref('token');
void writeToken(String? t) => writePref('token', t);

/// 앱이 스스로 복사한 글자입니다. 클립보드 감지가 이것을 새 링크로 보지 않게 합니다.
String lastCopied = '';

void copyText(String t) => Clipboard.setData(ClipboardData(text: lastCopied = t));

Future<String?> pasteText() async => (await Clipboard.getData(Clipboard.kTextPlain))?.text ?? '';

void setTitle(String t) {}

/// 운영체제의 프로그램을 부르고, 되지 않으면 [why] 를 돌려줍니다.
Future<String?> launch(List<String> c, String why) async {
  try {
    final r = await Process.run(c.first, c.sublist(1)).timeout(const Duration(seconds: 10));
    // 윈도우의 explorer 는 제대로 열고도 1 을 돌려줍니다.
    if (r.exitCode == 0 || c.first == 'explorer') return null;
    logError('${c.first}: ${r.exitCode} ${r.stderr}');
  } on TimeoutException {
    // 부른 프로그램이 켜진 채로 있는 것이라 잘 열린 것입니다.
    return null;
  } on Exception catch (e) {
    logError('${c.first}: $e');
  }
  return why;
}

Future<String?> openUrl(String url) =>
    launch(Platform.isWindows ? ['rundll32', 'url.dll,FileProtocolHandler', url] : [Platform.isMacOS ? 'open' : 'xdg-open', url], '브라우저를 열지 못했습니다.');

/// 앱과 함께 설치된 다운로드 엔진입니다. 서버에서 도는 것과 같은 프로그램입니다.
final _engine = () {
  final here = File(Platform.resolvedExecutable).parent;
  final dir = Platform.isMacOS ? '${here.parent.path}/Resources/engine' : '${here.path}${_sep}engine';
  return File('$dir${_sep}ocproxy-engine${Platform.isWindows ? '.exe' : ''}');
}();

final hasEngine = _engine.existsSync();

String appHome() => _home;

Process? _running;

/// 앱이 켜져 있는 동안 쥐고 있어야 합니다. 놓으면 잠금이 풀립니다.
RandomAccessFile? _lock;

/// 앱을 또 켜면 먼저 켜진 앱에서 불립니다.
void Function()? onSecondLaunch;

/// 이 앱이 처음 켜진 것이면 true 입니다. 이미 켜져 있으면 그 앱에 창을 보여 달라고 알립니다.
Future<bool> claimSingle() async {
  final note = File('$_home${_sep}single');
  final RandomAccessFile f;
  try {
    Directory(_home).createSync(recursive: true);
    f = await File('$_home${_sep}lock').open(mode: FileMode.append);
  } on FileSystemException catch (e) {
    // 자료 폴더에 쓸 수 없습니다. 창을 띄워야 까닭을 알릴 수 있습니다.
    logError('lock: $e');
    return true;
  }
  try {
    _lock = await f.lock(FileLock.exclusive);
  } on FileSystemException {
    await f.close();
    try {
      final parts = note.readAsStringSync().split(' ');
      final s = await Socket.connect(InternetAddress.loopbackIPv4, int.parse(parts.first), timeout: const Duration(seconds: 3));
      s.write(parts.last);
      await s.close();
    } on Exception {
      // 먼저 켜진 앱이 막 켜지거나 꺼지는 중입니다.
    }
    return false;
  }
  try {
    final server = await ServerSocket.bind(InternetAddress.loopbackIPv4, 0);
    final key = _secret();
    note.writeAsStringSync('${server.port} $key', flush: true);
    server.listen((s) async {
      // 아무 프로그램이나 창을 부르지 못하게 파일에 적은 값과 맞춰 봅니다.
      var got = '';
      try {
        got = await s.cast<List<int>>().transform(const Utf8Decoder(allowMalformed: true)).join().timeout(const Duration(seconds: 3));
      } on Exception {
        // 말을 걸다 만 프로그램입니다.
      }
      s.destroy();
      if (got == key && _lock != null) onSecondLaunch?.call();
    });
  } on IOException catch (e) {
    // 앱을 또 켰을 때 창을 불러오지 못할 뿐 나머지는 그대로 됩니다.
    logError('single: $e');
  }
  return true;
}

final _rnd = Random.secure();
String _secret() => List.generate(32, (_) => _rnd.nextInt(256).toRadixString(16).padLeft(2, '0')).join();

/// 엔진을 켜고 주소와 이번 실행에만 쓰는 비밀번호를 돌려줍니다.
///
/// 이 PC 에서만 닿는 주소에 열고, 다른 프로그램이나 웹 페이지가 쓰지 못하게 비밀번호를 겁니다.
/// 엔진은 앱이 쥔 stdin 이 닫히면 스스로 꺼지므로 앱이 죽어도 남지 않습니다.
Future<({String url, String password})> startEngine(void Function() onExit) async {
  try {
    return await _startEngine(onExit);
  } on ProcessException catch (e) {
    logError('engine: $e');
    throw const EngineError('다운로드 엔진을 실행하지 못했습니다. 백신이 막았는지 확인하거나 앱을 다시 설치하세요.');
  } on FileSystemException catch (e) {
    logError('engine: $e');
    throw const EngineError('앱 자료 폴더에 쓸 수 없습니다. 디스크 공간과 폴더 권한을 확인하세요.');
  } on IOException catch (e) {
    logError('engine: $e');
    throw const EngineError('다운로드 엔진을 켜지 못했습니다.');
  }
}

/// 엔진이 남긴 기록입니다. 엔진이 꺼진 까닭을 볼 수 있게 바로 앞 실행의 것도 둡니다.
File _engineLog([String tail = '']) => File('$_home${_sep}engine${_sep}engine$tail.log');
Future<String?> revealLog() => reveal(_engineLog().path);

Future<({String url, String password})> _startEngine(void Function() onExit) async {
  final data = Directory('$_home${_sep}engine')..createSync(recursive: true);
  if (_engineLog().existsSync()) _engineLog().renameSync(_engineLog('.old').path);
  final probe = await ServerSocket.bind(InternetAddress.loopbackIPv4, 0);
  final port = probe.port;
  await probe.close();
  final password = _secret();
  final p = _running = await Process.start(_engine.path, [], workingDirectory: data.path, environment: {
    'OC_DESKTOP': '1',
    'OC_HOST': '127.0.0.1',
    'OC_PORT': '$port',
    'OC_CONFIG_DIR': data.path,
    'AUTH_USERNAME': 'local',
    'AUTH_PASSWORD': password,
    'JWT_SECRET_KEY': _secret(),
    'JWT_EXPIRATION_HOURS': '87600',
    'LOG_LEVEL': 'WARNING',
    // 브라우저로 화면을 따로 열지 않게 합니다.
    'DOCKER_CONTAINER': '1',
  });
  final log = _engineLog().openWrite();
  // 디스크가 차서 기록을 못 남겨도 엔진은 돌아야 합니다.
  unawaited(log.done.then((_) {}, onError: (Object e) => logError('engine.log: $e')));
  unawaited(Future.wait([p.stdout.forEach(log.add), p.stderr.forEach(log.add)]).whenComplete(log.close).then((_) {}, onError: (Object e) => logError('engine.log: $e')));
  var dead = false, up = false;
  unawaited(p.exitCode.then((code) {
    dead = true;
    if (identical(_running, p)) logError('engine exited: $code');
    if (identical(_running, p)) {
      _running = null;
      // 켜지기도 전에 꺼진 것은 아래에서 오류로 알립니다.
      if (up) onExit();
    }
  }));
  final url = 'http://127.0.0.1:$port', http = HttpClient(), limit = DateTime.now().add(const Duration(seconds: 90));
  while (!dead && DateTime.now().isBefore(limit)) {
    try {
      final res = await http.getUrl(Uri.parse('$url/api/auth/status')).then((r) => r.close()).timeout(const Duration(seconds: 5));
      await res.drain<void>();
      if (res.statusCode == 200) {
        http.close();
        up = true;
        return (url: url, password: password);
      }
    } on Exception {
      // 엔진이 아직 준비되지 않았습니다.
    }
    await Future<void>.delayed(const Duration(milliseconds: 200));
  }
  http.close(force: true);
  unawaited(stopEngine());
  throw const EngineError('다운로드 엔진을 켜지 못했습니다.');
}

/// 엔진에 끝내라고 알리고 꺼질 때까지 기다립니다. 10초가 지나면 강제로 끝냅니다.
Future<void> stopEngine() async {
  final p = _running;
  _running = null;
  if (p == null) return;
  try {
    await p.stdin.close();
  } on IOException {
    // 이미 꺼진 엔진입니다.
  }
  await p.exitCode.timeout(const Duration(seconds: 10), onTimeout: () {
    p.kill();
    return -1;
  });
}

/// 대답하지 않는 엔진을 바로 끝냅니다. 앱은 엔진이 스스로 죽은 것과 똑같이 다시 켭니다.
void killEngine() => _running?.kill(ProcessSignal.sigkill);

Future<String?> pickFolder() => getDirectoryPath();

const _gone = '파일이 그 자리에 없습니다. 옮겼거나 지운 파일입니다.';
bool _there(String path) => FileSystemEntity.typeSync(path) != FileSystemEntityType.notFound;

/// 받은 파일을 기본 프로그램으로 엽니다.
Future<String?> openFile(String path) async => !_there(path) ? _gone : launch([Platform.isWindows ? 'explorer' : Platform.isMacOS ? 'open' : 'xdg-open', path], '이 파일을 열 프로그램을 찾지 못했습니다.');

/// 받은 파일을 탐색기나 파인더에서 보여 줍니다. 파일이 없으면 폴더라도 엽니다.
Future<String?> reveal(String path) async {
  final dir = File(path).parent.path, here = _there(path);
  if (!here && !_there(dir)) return _gone;
  final c = Platform.isWindows
      ? ['explorer', if (here) '/select,', here ? path : dir]
      : Platform.isMacOS
          ? ['open', if (here) '-R', here ? path : dir]
          : ['xdg-open', dir];
  return await launch(c, '폴더를 열지 못했습니다.') ?? (here ? null : _gone);
}

/// 실시간 이벤트를 한 건씩 흘려보냅니다. 끊기면 3초 뒤에 다시 잇습니다.
Stream<String> events(String url) async* {
  final client = HttpClient()..connectionTimeout = const Duration(seconds: 15);
  try {
    while (true) {
      try {
        final res = await (await client.getUrl(Uri.parse(url))).close();
        // 서버는 할 말이 없어도 60초마다 신호를 보냅니다. 절전에서 깨면 끊긴 줄 모르고 기다리게 되므로 시간을 잽니다.
        await for (final line in res.transform(const Utf8Decoder(allowMalformed: true)).transform(const LineSplitter()).timeout(const Duration(seconds: 90))) {
          if (line.startsWith('data: ')) yield line.substring(6);
        }
      } on Exception {
        // 서버가 아직 안 떴거나 연결이 끊긴 경우입니다. 아래에서 기다렸다가 다시 잇습니다.
      }
      await Future<void>.delayed(const Duration(seconds: 3));
    }
  } finally {
    client.close(force: true);
  }
}
