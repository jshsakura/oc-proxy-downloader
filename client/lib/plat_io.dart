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
  if (!_file.existsSync()) return {};
  try {
    return jsonDecode(_file.readAsStringSync()) as Map<String, dynamic>;
  } on FormatException {
    // 저장 도중 꺼져 파일이 깨지면 앱이 켜지지 않으므로 처음 상태로 시작합니다.
    return {};
  }
}

String? readPref(String k) => _prefs[k] as String?;

void writePref(String k, String? v) {
  v == null ? _prefs.remove(k) : _prefs[k] = v;
  _file.parent.createSync(recursive: true);
  final tmp = File('${_file.path}.tmp')..createSync();
  // 로그인 토큰이 들어가므로 다른 사용자가 읽지 못하게 합니다. 윈도우는 사용자 폴더의 권한을 따릅니다.
  if (!Platform.isWindows) Process.runSync('chmod', ['600', tmp.path]);
  tmp.writeAsStringSync(jsonEncode(_prefs), flush: true);
  tmp.renameSync(_file.path);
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

void openUrl(String url) {
  if (Platform.isWindows) {
    Process.run('rundll32', ['url.dll,FileProtocolHandler', url]);
  } else {
    Process.run(Platform.isMacOS ? 'open' : 'xdg-open', [url]);
  }
}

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
  Directory(_home).createSync(recursive: true);
  final note = File('$_home${_sep}single');
  final f = await File('$_home${_sep}lock').open(mode: FileMode.append);
  try {
    _lock = await f.lock(FileLock.exclusive);
  } on FileSystemException {
    await f.close();
    if (!note.existsSync()) return false;
    final parts = note.readAsStringSync().split(' ');
    try {
      final s = await Socket.connect(InternetAddress.loopbackIPv4, int.parse(parts.first), timeout: const Duration(seconds: 3));
      s.write(parts.last);
      await s.close();
    } on SocketException {
      // 먼저 켜진 앱이 막 꺼지는 중입니다.
    }
    return false;
  }
  final server = await ServerSocket.bind(InternetAddress.loopbackIPv4, 0);
  final key = _secret();
  note.writeAsStringSync('${server.port} $key', flush: true);
  server.listen((s) async {
    // 아무 프로그램이나 창을 부르지 못하게 파일에 적은 값과 맞춰 봅니다.
    final got = await s.cast<List<int>>().transform(utf8.decoder).join().timeout(const Duration(seconds: 3), onTimeout: () => '');
    s.destroy();
    if (got == key && _lock != null) onSecondLaunch?.call();
  });
  return true;
}

final _rnd = Random.secure();
String _secret() => List.generate(32, (_) => _rnd.nextInt(256).toRadixString(16).padLeft(2, '0')).join();

/// 엔진을 켜고 주소와 이번 실행에만 쓰는 비밀번호를 돌려줍니다.
///
/// 이 PC 에서만 닿는 주소에 열고, 다른 프로그램이나 웹 페이지가 쓰지 못하게 비밀번호를 겁니다.
/// 엔진은 앱이 쥔 stdin 이 닫히면 스스로 꺼지므로 앱이 죽어도 남지 않습니다.
Future<({String url, String password})> startEngine(void Function() onExit) async {
  final data = Directory('$_home${_sep}engine')..createSync(recursive: true);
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
  final log = File('${data.path}${_sep}engine.log').openWrite();
  p.stdout.listen(log.add);
  p.stderr.listen(log.add);
  var dead = false;
  unawaited(p.exitCode.then((_) {
    dead = true;
    log.close();
    if (identical(_running, p)) {
      _running = null;
      onExit();
    }
  }));
  final url = 'http://127.0.0.1:$port', http = HttpClient(), limit = DateTime.now().add(const Duration(seconds: 90));
  while (!dead && DateTime.now().isBefore(limit)) {
    try {
      final res = await (await http.getUrl(Uri.parse('$url/api/auth/status'))).close();
      await res.drain<void>();
      if (res.statusCode == 200) {
        http.close();
        return (url: url, password: password);
      }
    } on SocketException {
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
  await p.stdin.close();
  await p.exitCode.timeout(const Duration(seconds: 10), onTimeout: () {
    p.kill();
    return -1;
  });
}

Future<String?> pickFolder() => getDirectoryPath();

/// 받은 파일을 기본 프로그램으로 엽니다.
void openFile(String path) => Platform.isWindows ? Process.run('explorer', [path]) : Process.run(Platform.isMacOS ? 'open' : 'xdg-open', [path]);

/// 받은 파일을 탐색기나 파인더에서 보여 줍니다.
void reveal(String path) {
  if (Platform.isWindows) {
    Process.run('explorer', ['/select,', path]);
  } else if (Platform.isMacOS) {
    Process.run('open', ['-R', path]);
  } else {
    Process.run('xdg-open', [File(path).parent.path]);
  }
}

/// 실시간 이벤트를 한 건씩 흘려보냅니다. 끊기면 3초 뒤에 다시 잇습니다.
Stream<String> events(String url) async* {
  final client = HttpClient();
  while (true) {
    try {
      final res = await (await client.getUrl(Uri.parse(url))).close();
      await for (final line in res.transform(utf8.decoder).transform(const LineSplitter())) {
        if (line.startsWith('data: ')) yield line.substring(6);
      }
    } on IOException {
      // 서버가 아직 안 떴거나 연결이 끊긴 경우입니다. 아래에서 기다렸다가 다시 잇습니다.
    }
    await Future<void>.delayed(const Duration(seconds: 3));
  }
}
