import 'dart:async';
import 'dart:convert';
import 'dart:ffi' hide Size;
import 'dart:io';

import 'package:crypto/crypto.dart';
import 'package:desktop_drop/desktop_drop.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:tray_manager/tray_manager.dart';
import 'package:window_manager/window_manager.dart';

import 'app.dart';
import 'lang.dart';
import 'plat_io.dart';
import 'ui.dart';

const desktop = true;
const _hiddenArg = '--hidden';
bool _hidden = false;

/// 창을 엽니다. 앱이 이미 켜져 있으면 그 앱의 창을 앞으로 부르고 이번 실행은 끝냅니다.
Future<void> openDesk(List<String> args) async {
  _hidden = args.contains(_hiddenArg);
  if (!await claimSingle()) exit(0);
  await windowManager.ensureInitialized();
  final saved = (readPref('window') ?? '').split(',').map(double.tryParse).toList();
  final size = saved.length == 2 && !saved.contains(null) ? Size(saved[0]!, saved[1]!) : const Size(1200, 740);
  final options = WindowOptions(
    size: size,
    minimumSize: const Size(420, 560),
    center: true,
    title: 'ocproxy',
    // 리눅스는 창 관리자마다 제목 줄이 달라 원래 것을 씁니다.
    titleBarStyle: Platform.isLinux ? null : TitleBarStyle.hidden,
  );
  unawaited(windowManager.waitUntilReadyToShow(options, () async {
    if (readPref('maximized') == '1') await windowManager.maximize();
    if (_hidden) return;
    await windowManager.show();
    await windowManager.focus();
  }));
}

/// 창, 트레이, 시스템 알림, 클립보드처럼 운영체제와 이어지는 일을 맡습니다.
class Desk with WindowListener, TrayListener {
  Desk(this.app, this.confirmQuit);
  final App app;

  /// 받는 중이면 끌지 묻습니다. 꺼도 되면 true 입니다.
  final Future<bool> Function() confirmQuit;

  final _toast = FlutterLocalNotificationsPlugin();
  final _awake = _Awake();
  Timer? _clip, _resize;
  bool _canToast = false, _hasTray = false, _busy = false, _told = false, _closing = false;
  int _noteId = 0, _idle = 0;
  String _menu = '', _tip = '', _bar = '', _seen = '';

  /// 이 PC 의 앱 설정입니다. 서버 설정과 달리 앱 자료 폴더에만 남습니다.
  bool flag(String k) => switch (k) {
        'autostart' => _startup.enabled,
        'clip' => (readPref(k) ?? (Platform.isMacOS ? '0' : '1')) == '1',
        'tray' => (readPref(k) ?? (Platform.isLinux ? '0' : '1')) == '1',
        _ => (readPref(k) ?? '1') == '1',
      };

  void setFlag(String k, bool on) {
    if (k != 'autostart') {
      writePref(k, on ? '1' : '0');
    } else if (!_startup.set(on)) {
      app.say(tr('이 컴퓨터가 자동 시작 설정을 막았습니다.'), 'fail', false);
    }
    if (k == 'clip') _watchClip();
    app.set(() {});
  }

  void start() {
    windowManager.addListener(this);
    trayManager.addListener(this);
    windowManager.setPreventClose(true);
    onSecondLaunch = show;
    app.onNote = _note;
    app.addListener(_sync);
    HardwareKeyboard.instance.addHandler(_key);
    _start();
  }

  Future<void> _start() async {
    _dropOldUpdates();
    // 트레이나 알림 서비스가 없는 리눅스에서도 앱은 떠야 합니다.
    try {
      await trayManager.setIcon(Platform.isWindows ? 'assets/tray/icon.ico' : 'assets/tray/icon.png');
      _hasTray = true;
    } on Exception catch (e) {
      logError('tray: $e');
    }
    try {
      _canToast = await _toast.initialize(
            settings: const InitializationSettings(
              macOS: DarwinInitializationSettings(requestBadgePermission: false),
              linux: LinuxInitializationSettings(defaultActionName: 'Open'),
              windows: WindowsInitializationSettings(appName: 'ocproxy', appUserModelId: 'kr.opencourse.ocproxy', guid: '5f0f5b1e-6a0b-4c56-9d0f-3c1f6f0f2b8a'),
            ),
            onDidReceiveNotificationResponse: (r) => _tapped(r.payload ?? ''),
          ) ??
          false;
    } on Exception catch (e) {
      logError('notifications: $e');
    }
    // 리눅스는 첫 화면이 그려질 때 창이 저절로 뜨므로 그 뒤에 감춥니다.
    if (_hidden && Platform.isLinux) await windowManager.hide();
    _seen = await _clipText();
    _watchClip();
    _sync();
  }

  void dispose() {
    app.removeListener(_sync);
    app.onNote = null;
    windowManager.removeListener(this);
    trayManager.removeListener(this);
    HardwareKeyboard.instance.removeHandler(_key);
    _clip?.cancel();
    _resize?.cancel();
    _awake.set(false);
  }

  Future<void> show() async {
    await windowManager.show();
    await windowManager.focus();
  }

  Future<void> quit({bool ask = true}) async {
    if (_closing) return;
    if (ask) {
      _closing = true;
      try {
        if (app.working > 0) await show();
        if (!await confirmQuit()) return;
      } finally {
        _closing = false;
      }
    }
    try {
      await _awake.set(false);
      await stopEngine();
      await trayManager.destroy();
    } finally {
      exit(0);
    }
  }

  // ---- 창 ----

  @override
  void onWindowClose() {
    // 트레이 아이콘이 없으면 감춘 창을 다시 열 길이 없습니다.
    if (!flag('tray') || !_hasTray) {
      quit();
      return;
    }
    windowManager.hide();
    if (readPref('trayTold') == '1') return;
    writePref('trayTold', '1');
    _show(tr('ocproxy는 계속 켜져 있습니다'), tr('트레이 아이콘에서 다시 열거나 끌 수 있습니다.'), 'show');
  }

  @override
  void onWindowResize() {
    _resize?.cancel();
    _resize = Timer(const Duration(milliseconds: 600), () async {
      final max = await windowManager.isMaximized();
      writePref('maximized', max ? '1' : null);
      if (max || await windowManager.isFullScreen()) return;
      final s = await windowManager.getSize();
      writePref('window', '${s.width.round()},${s.height.round()}');
    });
  }

  // ---- 트레이 ----

  @override
  void onTrayIconMouseDown() => Platform.isMacOS ? trayManager.popUpContextMenu() : show();

  @override
  void onTrayIconRightMouseDown() => trayManager.popUpContextMenu();

  void _drawMenu() {
    final after = app.after, limit = app.limit;
    final state = '$uiKo|$after|$limit|${app.logged && app.ready}';
    if (state == _menu) return;
    _menu = state;
    final can = app.logged && app.ready && app.base.isNotEmpty;
    trayManager.setContextMenu(Menu(items: [
      MenuItem(label: tr('ocproxy 열기'), onClick: (_) => show()),
      MenuItem(label: tr('복사한 링크 받기'), disabled: !can, onClick: (_) => _addCopied()),
      MenuItem.separator(),
      MenuItem(label: tr('모두 정지'), disabled: !can, onClick: (_) => app.everything(false)),
      MenuItem(label: tr('모두 이어받기'), disabled: !can, onClick: (_) => app.everything(true)),
      if (app.hasLimit)
        MenuItem.submenu(
          label: tr('속도 제한'),
          submenu: Menu(items: [for (final n in speedLimits) MenuItem.checkbox(label: app.limitText(n), checked: limit == n, onClick: (_) => app.setLimit(n))]),
        ),
      if (app.local)
        MenuItem.submenu(
          label: tr('다 받으면'),
          submenu: Menu(items: [for (final e in afters.entries) MenuItem.checkbox(label: tr(e.value), checked: after == e.key, onClick: (_) => app.set(() => app.after = e.key))]),
        ),
      MenuItem.separator(),
      MenuItem(label: tr('끝내기'), onClick: (_) => quit()),
    ]));
  }

  Future<void> _addCopied() async {
    final links = app.findLinks(await _clipText());
    if (links.isEmpty) {
      return _show(tr('복사한 링크가 없습니다'), tr('다운로드 주소를 복사한 뒤 다시 누르세요.'), 'show');
    }
    await app.addLinks(links);
  }

  // ---- 상태가 바뀔 때마다 ----

  /// 앱은 1초마다, 그리고 상태가 바뀔 때마다 이 함수를 부릅니다. 바뀐 값만 운영체제에 보냅니다.
  void _sync() {
    if (_tip != app.title) {
      _tip = app.title;
      windowManager.setTitle(_tip);
      if (!Platform.isLinux) trayManager.setToolTip(_tip);
    }
    _drawMenu();
    final down = app.items.where((i) => i.st == 'down');
    final total = down.fold(0, (a, i) => a + i.total), got = down.fold(0, (a, i) => a + i.got);
    final bar = total == 0 ? '-1' : (got / total).clamp(0, 1).toStringAsFixed(2);
    if (!Platform.isLinux && bar != _bar) {
      _bar = bar;
      windowManager.setProgressBar(double.parse(bar));
    }
    final busy = app.local && app.working > 0;
    _awake.set(busy && flag('awake'));
    if (busy) {
      _busy = true;
      _idle = 0;
      _told = false;
    } else if (_busy && app.online && !_told) {
      // 다음 파일이 이어서 시작되는 사이의 빈 순간을 다 받은 것으로 보지 않게 잠깐 기다립니다.
      _told = true;
      Timer.periodic(const Duration(seconds: 1), (t) {
        if (app.working > 0) return t.cancel();
        if (++_idle < 5) return;
        t.cancel();
        _busy = false;
        _finished();
      });
    }
  }

  Future<bool> _watched() async => await windowManager.isVisible() && await windowManager.isFocused();

  Future<void> _finished() async {
    if (app.after == 'none') {
      if (!flag('notify') || await _watched()) return;
      return _show(tr('다운로드가 모두 끝났습니다'), app.failed > 0 ? tr('실패한 파일이 {n}개 있습니다.', {'n': app.failed}) : tr('기다리는 파일이 없습니다.'), 'show');
    }
    await show();
    final what = app.after;
    app.countdown(what, () {
      switch (what) {
        case 'quit':
          quit(ask: false);
        case 'sleep':
          _run(Platform.isWindows
              ? ['rundll32', 'powrprof.dll,SetSuspendState', '0,1,0']
              : Platform.isMacOS
                  ? ['pmset', 'sleepnow']
                  : ['systemctl', 'suspend']);
        case 'off':
          _run(Platform.isWindows
              ? ['shutdown', '/s', '/t', '0']
              : Platform.isMacOS
                  ? ['osascript', '-e', 'tell application "System Events" to shut down']
                  : ['systemctl', 'poweroff']);
      }
    });
  }

  void _run(List<String> c) => app.tell(launch(c, '컴퓨터가 요청을 거절했습니다. 직접 꺼 주세요.'));

  // ---- 알림 ----

  /// 창을 보고 있으면 앱 안의 알림으로 충분하므로, 가려져 있을 때만 시스템 알림을 띄웁니다.
  Future<void> _note(Note n, Item? i) async {
    if (!flag('notify') || n.kind == 'info' || await _watched()) return;
    final cut = n.text.indexOf(': ');
    await _show(cut < 0 ? 'ocproxy' : n.text.substring(0, cut), cut < 0 ? n.text : n.text.substring(cut + 2), i != null && i.st == 'done' && app.local && i.place.isNotEmpty ? 'file:${i.place}' : 'show');
  }

  Future<void> _show(String title, String body, String payload) async {
    if (!_canToast) return;
    try {
      await _toast.show(
        id: _noteId++,
        title: title,
        body: body,
        payload: payload,
        notificationDetails: const NotificationDetails(macOS: DarwinNotificationDetails(), linux: LinuxNotificationDetails(), windows: WindowsNotificationDetails()),
      );
    } on Exception catch (e) {
      // 알림은 앱 안의 알림함에도 남아 있습니다.
      logError('notification: $e');
    }
  }

  void _tapped(String payload) {
    if (payload.startsWith('file:')) {
      app.tell(reveal(payload.substring(5)));
      return;
    }
    show();
    if (payload == 'offer') app.takeOffer();
  }

  // ---- 클립보드 ----

  void _watchClip() {
    _clip?.cancel();
    if (!flag('clip')) return;
    _clip = Timer.periodic(const Duration(seconds: 1), (_) => _checkClip());
  }

  Future<String> _clipText() async {
    try {
      return (await Clipboard.getData(Clipboard.kTextPlain))?.text ?? '';
    } on PlatformException {
      // 다른 프로그램이 클립보드를 잡고 있는 순간입니다. 다음 차례에 다시 읽습니다.
      return _seen;
    }
  }

  Future<void> _checkClip() async {
    final s = await _clipText();
    if (s == _seen) return;
    _seen = s;
    if (s == lastCopied || !app.logged || !app.ready) return;
    final links = app.findLinks(s);
    if (links.isEmpty) return;
    app.set(() => app.offer = links);
    if (!await _watched()) {
      await _show(tr('다운로드 링크 {n}개를 찾았습니다', {'n': links.length}), tr('누르면 바로 받습니다.'), 'offer');
    }
  }

  // ---- 단축키 ----

  bool _key(KeyEvent e) {
    if (e is! KeyDownEvent || !app.logged || !app.ready) return false;
    final keys = HardwareKeyboard.instance;
    if (!(Platform.isMacOS ? keys.isMetaPressed : keys.isControlPressed)) return false;
    final typing = FocusManager.instance.primaryFocus?.context?.widget is EditableText;
    switch (e.logicalKey) {
      case LogicalKeyboardKey.keyV when !typing:
        app.go('home');
        app.paste();
      case LogicalKeyboardKey.keyF:
        app.go('home');
        WidgetsBinding.instance.addPostFrameCallback((_) => app.findF.requestFocus());
      case LogicalKeyboardKey.keyN || LogicalKeyboardKey.keyL:
        app.go('home');
        WidgetsBinding.instance.addPostFrameCallback((_) => app.urlF.requestFocus());
      case LogicalKeyboardKey.comma:
        app.go('set');
      case LogicalKeyboardKey.keyW:
        onWindowClose();
      default:
        return false;
    }
    return true;
  }

  // ---- 업데이트 ----

  /// 새 판의 설치 파일을 받아 확인한 뒤 설치하고 앱을 다시 켭니다.
  Future<void> update() async {
    if (app.updating != null) return;
    final tag = '${app.ver['latest_version']}', ver = tag.replaceFirst('v', '');
    if (Platform.isLinux) return app.tell(openUrl('https://github.com/jshsakura/oc-proxy-downloader/releases/latest'));
    final name = Platform.isWindows ? 'ocproxy-$ver-windows-x64-setup.exe' : 'ocproxy-$ver-macos-arm64.dmg';
    final url = 'https://github.com/jshsakura/oc-proxy-downloader/releases/download/$tag/$name';
    final file = File('${appHome()}${Platform.pathSeparator}update${Platform.pathSeparator}$name');
    final http = HttpClient()..connectionTimeout = const Duration(seconds: 20);
    try {
      file.parent.createSync(recursive: true);
      app.set(() => app.updating = 0);
      final want = await (await _get(http, '$url.sha256')).transform(utf8.decoder).join();
      final res = await _get(http, url);
      final out = file.openWrite();
      var got = 0;
      await out.addStream(res.timeout(const Duration(seconds: 60)).map((c) {
        got += c.length;
        final p = res.contentLength > 0 ? got / res.contentLength : 0.0;
        if (p - (app.updating ?? 0) >= .01) app.set(() => app.updating = p);
        return c;
      }));
      await out.close();
      final hash = '${await sha256.bind(file.openRead()).first}';
      if (hash != want.trim().split(' ').first.toLowerCase()) throw const HttpException('checksum');
    } on Exception catch (e) {
      logError('update: $e');
      app.set(() => app.updating = null);
      return app.say(tr('업데이트를 받지 못했습니다. 잠시 뒤 다시 시도하세요.'), 'fail');
    } finally {
      http.close();
    }
    app.set(() => app.updating = null);
    if (!await confirmQuit()) return;
    await stopEngine();
    try {
      if (Platform.isWindows) {
        await Process.start(file.path, ['/SILENT', '/SUPPRESSMSGBOXES', '/NORESTART'], mode: ProcessStartMode.detached);
      } else {
        final bundle = File(Platform.resolvedExecutable).parent.parent.parent.path;
        await Process.start('/bin/sh', ['-c', _macSwap, 'sh', '$pid', file.path, bundle], mode: ProcessStartMode.detached);
      }
    } on ProcessException catch (e) {
      logError('update: $e');
      if (app.local) app.useLocal();
      return app.say(tr('설치 프로그램을 실행하지 못했습니다. 지금 판을 계속 씁니다.'), 'fail');
    }
    await quit(ask: false);
  }

  /// 설치를 마친 파일은 다시 쓰지 않으므로 지웁니다.
  void _dropOldUpdates() {
    final dir = Directory('${appHome()}${Platform.pathSeparator}update');
    try {
      if (dir.existsSync()) dir.deleteSync(recursive: true);
    } on FileSystemException {
      // 설치 프로그램이 아직 끝나지 않았습니다. 다음에 켤 때 지웁니다.
    }
  }

  Future<HttpClientResponse> _get(HttpClient http, String url) async {
    final res = await (await http.getUrl(Uri.parse(url))).close();
    if (res.statusCode != 200) throw HttpException('HTTP ${res.statusCode}');
    return res;
  }
}

/// 앱이 꺼지기를 기다렸다가 새 앱으로 바꿉니다. 새 앱을 다 복사한 뒤에만 옛 앱을 지웁니다.
const _macSwap = r'''
while kill -0 "$1" 2>/dev/null; do sleep 0.3; done
mnt=$(mktemp -d)
if hdiutil attach "$2" -nobrowse -quiet -mountpoint "$mnt"; then
  if ditto "$mnt/ocproxy.app" "$3.new"; then rm -rf "$3" && mv "$3.new" "$3"; else rm -rf "$3.new"; fi
  hdiutil detach "$mnt" -quiet
fi
open "$3"
''';

/// PC 를 켤 때 앱도 켜는 설정입니다. 창 없이 트레이에만 뜹니다.
final _startup = _Startup();

class _Startup {
  static const _run = r'HKCU\Software\Microsoft\Windows\CurrentVersion\Run';
  final _exe = Platform.resolvedExecutable;
  final _file = File(Platform.isMacOS
      ? '${Platform.environment['HOME']}/Library/LaunchAgents/kr.opencourse.ocproxy.plist'
      : '${Platform.environment['XDG_CONFIG_HOME'] ?? '${Platform.environment['HOME']}/.config'}/autostart/ocproxy.desktop');

  late bool enabled = _read();

  bool _read() {
    try {
      return Platform.isWindows ? Process.runSync('reg', ['query', _run, '/v', 'ocproxy']).exitCode == 0 : _file.existsSync();
    } on ProcessException catch (e) {
      logError('autostart: $e');
      return false;
    }
  }

  /// 바꾼 뒤에 실제로 그렇게 되었는지 다시 읽어 봅니다.
  bool set(bool on) {
    try {
      _write(on);
    } on IOException catch (e) {
      logError('autostart: $e');
    }
    enabled = _read();
    return enabled == on;
  }

  void _write(bool on) {
    if (Platform.isWindows) {
      Process.runSync('reg', on ? ['add', _run, '/v', 'ocproxy', '/t', 'REG_SZ', '/d', '"$_exe" $_hiddenArg', '/f'] : ['delete', _run, '/v', 'ocproxy', '/f']);
    } else if (on) {
      _file.parent.createSync(recursive: true);
      _file.writeAsStringSync(Platform.isMacOS
          ? '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
              '<plist version="1.0"><dict><key>Label</key><string>kr.opencourse.ocproxy</string><key>ProgramArguments</key><array><string>${const HtmlEscape().convert(_exe)}</string><string>$_hiddenArg</string></array><key>RunAtLoad</key><true/></dict></plist>\n'
          : '[Desktop Entry]\nType=Application\nName=ocproxy\nExec="$_exe" $_hiddenArg\n');
    } else if (_file.existsSync()) {
      _file.deleteSync();
    }
  }
}

/// 받는 동안 PC 가 잠들지 않게 합니다. 화면은 평소처럼 꺼집니다.
class _Awake {
  bool _on = false;
  Process? _p;
  late final _state = DynamicLibrary.open('kernel32.dll').lookupFunction<Uint32 Function(Uint32), int Function(int)>('SetThreadExecutionState');

  Future<void> set(bool on) async {
    if (on == _on) return;
    _on = on;
    if (Platform.isWindows) {
      // ES_CONTINUOUS 에 ES_SYSTEM_REQUIRED 를 더하면 켜지고, 빼면 풀립니다.
      _state(on ? 0x80000001 : 0x80000000);
      return;
    }
    _p?.kill();
    _p = null;
    if (!on) return;
    try {
      final p = Platform.isMacOS ? await Process.start('caffeinate', ['-i', '-w', '$pid']) : await Process.start('systemd-inhibit', ['--what=sleep', '--who=ocproxy', '--why=Downloading', 'tail', '--pid=$pid', '-f', '/dev/null']);
      _on ? _p = p : p.kill();
    } on ProcessException catch (e) {
      logError('keep awake: $e');
    }
  }
}

/// 제목 줄과 끌어다 놓는 자리를 화면 둘레에 붙입니다.
class DeskFrame extends StatefulWidget {
  const DeskFrame({super.key, required this.app, required this.child});
  final App app;
  final Widget child;

  @override
  State<DeskFrame> createState() => _DeskFrameState();
}

class _DeskFrameState extends State<DeskFrame> {
  bool over = false;

  /// 링크가 든 글이나 바로 가기 파일에서 주소를 꺼냅니다.
  Future<void> _drop(DropDoneDetails d) async {
    setState(() => over = false);
    final app = widget.app, text = StringBuffer(d.rawText ?? '');
    for (final f in d.files) {
      final file = File(f.path);
      try {
        if (!RegExp(r'\.(txt|url|webloc|html?|csv|md|json|log)$', caseSensitive: false).hasMatch(f.path) || !file.existsSync() || file.lengthSync() > 5 << 20) continue;
        text.write(' ${utf8.decode(file.readAsBytesSync(), allowMalformed: true)}');
      } on FileSystemException catch (e) {
        logError('drop: $e');
      }
    }
    if (!app.logged || !app.ready) return;
    final links = app.findLinks('$text');
    links.isEmpty ? app.say(tr('받을 수 있는 링크를 찾지 못했습니다.'), 'fail', false) : app.set(() => app.offer = links);
  }

  @override
  Widget build(BuildContext context) {
    final p = widget.app.pal;
    return DropTarget(
      onDragEntered: (_) => setState(() => over = true),
      onDragExited: (_) => setState(() => over = false),
      onDragDone: _drop,
      child: Material(
        color: p.bg,
        child: Column(children: [
          if (!Platform.isLinux) _Bar(app: widget.app),
          Expanded(
            child: Stack(children: [
              Positioned.fill(child: widget.child),
              if (over)
                Positioned.fill(
                  child: IgnorePointer(
                    child: Container(
                      margin: const EdgeInsets.all(12),
                      decoration: BoxDecoration(color: p.bg.withValues(alpha: .92), borderRadius: BorderRadius.circular(18), border: Border.all(color: hit, width: 3)),
                      child: Column(mainAxisAlignment: MainAxisAlignment.center, children: [
                        Ico('link', size: 34, color: p.ink),
                        const SizedBox(height: 12),
                        Text(tr('여기에 놓으면 링크를 찾습니다'), style: ts(16, p.ink, w: FontWeight.w700)),
                        const SizedBox(height: 4),
                        Text(tr('링크가 적힌 글 파일이나 인터넷 바로 가기를 놓으세요.'), style: ts(13, p.soft)),
                      ]),
                    ),
                  ),
                ),
            ]),
          ),
        ]),
      ),
    );
  }
}

class _Bar extends StatelessWidget {
  const _Bar({required this.app});
  final App app;

  @override
  Widget build(BuildContext context) {
    final p = app.pal;
    return SizedBox(
      height: 34,
      child: Row(children: [
        // 맥은 왼쪽 위에 신호등 단추가 놓입니다.
        SizedBox(width: Platform.isMacOS ? 84 : 18),
        Expanded(
          child: DragToMoveArea(
            child: SizedBox.expand(child: Align(alignment: Alignment.centerLeft, child: Text(app.title, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(12, p.soft, num: true)))),
          ),
        ),
        if (Platform.isWindows) ...[
          _Cap(Icons.remove_rounded, tr('최소화'), p, windowManager.minimize),
          _Cap(Icons.crop_square_rounded, tr('최대화'), p, () async => await windowManager.isMaximized() ? windowManager.unmaximize() : windowManager.maximize()),
          _Cap(Icons.close_rounded, tr('닫기'), p, windowManager.close, danger: true),
        ],
      ]),
    );
  }
}

class _Cap extends StatefulWidget {
  const _Cap(this.icon, this.label, this.p, this.onTap, {this.danger = false});
  final IconData icon;
  final String label;
  final Pal p;
  final Future<void> Function() onTap;
  final bool danger;

  @override
  State<_Cap> createState() => _CapState();
}

class _CapState extends State<_Cap> {
  bool hot = false;

  @override
  Widget build(BuildContext context) => Semantics(
        button: true,
        label: widget.label,
        child: MouseRegion(
          onEnter: (_) => setState(() => hot = true),
          onExit: (_) => setState(() => hot = false),
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: widget.onTap,
            child: Container(
              width: 46,
              height: 34,
              color: !hot ? Colors.transparent : widget.danger ? const Color(0xFFC42B1C) : widget.p.up,
              child: Icon(widget.icon, size: 16, color: hot && widget.danger ? Colors.white : widget.p.ink),
            ),
          ),
        ),
      );
}
