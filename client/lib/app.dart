import 'dart:async';
import 'dart:convert';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import 'engine_error.dart';
import 'grid.dart';
import 'lang.dart';
import 'plat.dart';

/// 앞의 여섯은 쿠킹호일 OS의 테마와 같은 값이고, 키는 서버 설정의 theme 값입니다.
class Pal {
  const Pal(this.key, this.name, this.light, this.bg, this.card, this.ink, this.soft, this.up, this.good);
  final String key, name;
  final bool light;
  final Color bg, card, ink, soft, up, good;
}

const hit = Color(0xFFFFC23D);
const deep = Color(0xFF16161A);
const bad = Color(0xFFFF8F84);
const pals = [
  Pal('light', '밝게', true, Color(0xFFF2F1EE), Color(0xFFFFFFFF), Color(0xFF16161A), Color(0xFF55555E), Color(0xFFE2E0DA), Color(0xFF14633F)),
  Pal('dark', '어둡게', false, Color(0xFF121216), Color(0xFF222228), Color(0xFFECECF0), Color(0xFFA0A0AA), Color(0xFF383840), Color(0xFF5CCC94)),
  Pal('nord', '남색', false, Color(0xFF2E3440), Color(0xFF3E4658), Color(0xFFECEFF4), Color(0xFFC4CCDA), Color(0xFF4C566A), Color(0xFFA3BE8C)),
  Pal('dracula', '보라', false, Color(0xFF1E1E2E), Color(0xFF313244), Color(0xFFCDD6F4), Color(0xFFA6ADC8), Color(0xFF45475A), Color(0xFFA6E3A1)),
  Pal('forest', '초록', false, Color(0xFF2D353B), Color(0xFF3C484F), Color(0xFFD3C6AA), Color(0xFFA5AFA0), Color(0xFF4C585E), Color(0xFFA7C080)),
  Pal('rose', '분홍', true, Color(0xFFF9E7EC), Color(0xFFFFF7F9), Color(0xFF4A3442), Color(0xFF745A68), Color(0xFFEED2DC), Color(0xFF14633F)),
  Pal('ocean', '오션', false, Color(0xFF0F1C2E), Color(0xFF1B2B42), Color(0xFFE6EEF8), Color(0xFF9FB3CC), Color(0xFF2A3F5C), Color(0xFF6FD6B0)),
  Pal('monokai', '모노카이', false, Color(0xFF272822), Color(0xFF34352D), Color(0xFFF8F8F2), Color(0xFFB3B3A3), Color(0xFF49483E), Color(0xFFA6E22E)),
  Pal('neon', '네온', false, Color(0xFF0D0B1A), Color(0xFF1A1730), Color(0xFFF2EEFF), Color(0xFFA79FCB), Color(0xFF2C2750), Color(0xFF5CFFB0)),
  Pal('solarized', '솔라리즈', false, Color(0xFF002B36), Color(0xFF073642), Color(0xFFEEE8D5), Color(0xFF93A1A1), Color(0xFF0F4857), Color(0xFFA4BD00)),
  Pal('sunset', '선셋', false, Color(0xFF2B1B24), Color(0xFF3A2530), Color(0xFFFBE9E1), Color(0xFFCDA9A6), Color(0xFF523542), Color(0xFF8FD6A0)),
];

const _stMap = {'pending': 'wait', 'waiting': 'wait', 'parsing': 'parse', 'proxying': 'parse', 'downloading': 'down', 'stopped': 'stop', 'done': 'done', 'failed': 'fail'};

String fmtSize(num b) {
  if (b <= 0) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  var v = b.toDouble(), k = 0;
  while (v >= 1024 && k < 4) {
    v /= 1024;
    k++;
  }
  return '${v.toStringAsFixed(v >= 100 || k < 2 ? 0 : 1)} ${u[k]}';
}

String fmtSpeed(double mb) => mb >= 1 || mb <= 0 ? '${mb.toStringAsFixed(1)} MB/s' : '${(mb * 1024).toStringAsFixed(0)} KB/s';

/// 지금부터 그 시각까지 남은 초입니다. 시각이 없거나 지났으면 0 입니다.
int secondsTo(String iso) {
  final at = DateTime.tryParse(iso);
  return at == null ? 0 : max(0, at.difference(DateTime.now()).inSeconds);
}

String _day(String iso) {
  final at = DateTime.parse(iso).toLocal(), now = DateTime.now();
  final n = DateTime(at.year, at.month, at.day).difference(DateTime(now.year, now.month, now.day)).inHours / 24;
  return n.round() == 0 ? tr('오늘') : n.round() == 1 ? tr('내일') : tr('{n}일 뒤', {'n': n.round()});
}

/// 오늘이면 시각만, 다른 날이면 날까지 적습니다.
String _clock(String iso) {
  final at = DateTime.parse(iso).toLocal(), day = _day(iso);
  final time = '${'${at.hour}'.padLeft(2, '0')}:${'${at.minute}'.padLeft(2, '0')}';
  return day == tr('오늘') ? time : '$day $time';
}

/// 엔진이 스스로 다시 시도하는 횟수의 한도입니다.
const _retryLimits = {'transient': 2, 'slot_busy': 4};

/// 실패를 사용자가 할 수 있는 일에 따라 나눕니다. 여기에 없는 까닭만 빨간 '실패' 로 남습니다.
const _failGroups = {
  'source_unconfirmed': ('failed_source_gone', 'gone'),
  'dead': ('failed_source_gone', 'gone'),
  'auth_required': ('failed_needs_human', 'human'),
  'slot_busy': ('failed_wait', 'wait'),
  'rate_limited': ('failed_wait', 'wait'),
  'daily_quota': ('failed_wait', 'wait'),
  'blocked': ('failed_host_refused', 'refused'),
  'proxy_blocked': ('failed_host_refused', 'refused'),
  'cloudflare': ('failed_host_refused', 'refused'),
};

String fmtDate(String? iso) => iso == null || iso.length < 16 ? '' : iso.substring(5, 16).replaceFirst('T', ' ');

/// 서버의 다운로드 한 건입니다.
class Item {
  Item(this.id);
  final int id;
  String name = '', host = '', route = 'local', st = 'wait', raw = 'pending', size = '', note = '', url = '', origin = '', path = '', asked = '', ended = '', kind = '';
  double p = 0, v = 0;
  int total = 0, got = 0, tries = 0, _wait = 0;
  int get wait => _wait;
  set wait(int v) {
    _wait = v;
    rev++;
  }

  /// 값이 바뀔 때마다 커집니다. 목록은 이 수가 그대로인 줄을 다시 만들지 않습니다.
  int rev = 0;
  Unit? _unit;
  int _unitRev = -1;

  /// 나뉜 압축 파일이 함께 쓰는 이름입니다. 조각이 아니면 null 입니다.
  String? _stem;
  String _stemOf = '';
  String? get stem {
    if (_stemOf != name) {
      _stemOf = name;
      _stem = _part.firstMatch(name)?.group(1)!.replaceAll(RegExp(r'[._ -]$'), '');
    }
    return _stem;
  }
  int? queue;
  String retryAt = '', action = '', quotaAt = '', stall = '';

  /// 압축 풀기의 상태(waiting, queued, running, done, failed)와 실패한 까닭, 푼 것의 위치입니다.
  String ex = '', exNote = '', exPath = '';
  int exPct = 0;
  bool get unpacking => ex == 'queued' || ex == 'running';
  bool get exPw => ex == 'failed' && exNote == 'password';
  bool get archive => st == 'done' && _archive.hasMatch(path);

  /// 다 받은 뒤에 열어 볼 곳입니다. 압축을 풀었으면 푼 것을 가리킵니다.
  String get place => ex == 'done' && exPath.isNotEmpty ? exPath : path;
  String get exText => switch (ex) {
        'waiting' => tr('남은 조각 기다리는 중'),
        'queued' => tr('압축 풀기 대기'),
        'running' => '${tr('압축 푸는 중')}${exPct > 0 ? ' $exPct%' : ''}',
        'done' => tr('압축 풀림'),
        'failed' => tr(exPw ? '압축 비밀번호 필요' : '압축 풀기 실패'),
        _ => '',
      };
  String get exWhy => tr(_exWhy[exNote] ?? '압축 파일을 풀지 못했습니다.');

  /// 자동 재시도가 잡혀 있는지 봅니다. 줄을 서서 기다리는 것도 들어갑니다.
  bool get retrying => (raw == 'failed' || raw == 'pending') && secondsTo(retryAt) > 0;
  String get req => fmtDate(asked);

  /// 서버가 보낸 값 가운데 들어 있는 것만 덮어씁니다. 실시간 이벤트는 일부 값만 보냅니다.
  void apply(Map<String, dynamic> j) {
    rev++;
    String? s(String k) => j[k] == null ? null : '${j[k]}';
    name = s('filename') ?? s('file_name') ?? name;
    host = s('hoster') ?? host;
    if (j['use_proxy'] != null) route = j['use_proxy'] == true ? 'proxy' : 'local';
    if (j['status'] != null) {
      raw = '${j['status']}'.toLowerCase();
      st = _stMap[raw] ?? 'wait';
      if (st != 'wait') wait = 0;
    }
    if (j['total_size'] is num) total = (j['total_size'] as num).toInt();
    if (j['downloaded_size'] is num) got = (j['downloaded_size'] as num).toInt();
    if (j['progress'] is num) p = (j['progress'] as num).toDouble();
    if (j['download_speed'] is num) v = (j['download_speed'] as num) / 1048576;
    if (st != 'down') v = 0;
    stall = s('stall') ?? (st == 'down' && v == 0 ? stall : '');
    if (st == 'done') p = 100;
    size = total > 0 ? fmtSize(total) : (s('file_size') ?? size);
    url = s('url') ?? url;
    origin = s('original_url') ?? origin;
    path = s('save_path') ?? path;
    if (j.containsKey('extract_state')) {
      if (ex != 'running') exPct = 0;
      ex = s('extract_state') ?? '';
      if (j['extract_progress'] is num) exPct = (j['extract_progress'] as num).toInt();
      if (j.containsKey('extract_note')) exNote = s('extract_note') ?? '';
      if (j.containsKey('extract_path')) exPath = s('extract_path') ?? '';
    }
    asked = s('requested_at') ?? s('created_at') ?? asked;
    ended = s('finished_at') ?? ended;
    kind = s('failure_kind') ?? kind;
    if (j['attempt_count'] is num) tries = (j['attempt_count'] as num).toInt();
    if (j.containsKey('queue_position')) queue = (j['queue_position'] as num?)?.toInt();
    final e = s('error_message') ?? s('error') ?? (st == 'fail' ? s('message') : null);
    if (e != null) {
      final ls = e.split('\n');
      note = ls.first.replaceFirst(RegExp(r'^\[[^\]]*\]\s*'), '');
      action = ls.skip(1).join(' ').replaceFirst(RegExp(r'^조치:\s*'), '');
    }
    if (j.containsKey('next_retry_at')) retryAt = j['next_retry_at'] == null ? '' : '${j['next_retry_at']}';
    if (st != 'fail' && raw != 'pending') retryAt = '';
    if (j.containsKey('quota_frees_at')) quotaAt = s('quota_frees_at') ?? '';
    if (st != 'fail' && j.containsKey('error_message') && j['error_message'] == null) note = '';
  }

  /// 받다가 멈춘 까닭입니다. 다시 받기 시작하면 사라집니다.
  String get stallText => tr(stall == 'offline' ? '인터넷 연결 대기' : '다시 연결 중');

  /// 목록에 붙일 짧은 설명입니다.
  String get hint {
    if (st == 'fail') return '$note${retryAt.length > 15 ? ' · ${tr('자동 재시도')} ${retryAt.substring(11, 16)}${tries > 0 ? ' (${tr('{n}회 시도', {'n': tries})})' : ''}' : ''}';
    if (stall.isNotEmpty) return stallText;
    if (st == 'done') return exText;
    if (st == 'wait' && wait > 0) return tr('{t} 후 시작', {'t': mmss(wait)});
    if (st == 'wait' && queue != null && queue! > 1) return tr('순서 대기 {n}번째', {'n': queue!});
    return '';
  }
}

/// 목록의 한 줄입니다. 나뉜 압축 파일은 묶음 하나가 됩니다.
class Unit {
  String id = '', name = '', host = '', route = '', st = '', size = '', note = '';
  double p = 0, v = 0;
  List<Item> kids = [];
  Item? item;
  bool get grp => item == null;
  bool get live => st == 'down' || st == 'parse';
  Item get head => item ?? kids.first;
  String get req => head.req;
  List<Item> get all => item == null ? kids : [item!];

  /// 압축을 풀 때 대표가 되는 파일입니다. 압축이 아니거나 덜 받았으면 null 입니다.
  Item? get pack => all.where((i) => i.ex.isNotEmpty).firstOrNull ?? (st == 'done' ? all.where((i) => i.archive).firstOrNull : null);
}

class Px {
  Px(Map<String, dynamic> j)
      : id = j['id'] as int,
        addr = '${j['address']}',
        desc = '${j['description'] ?? ''}',
        type = j['proxy_type'] == 'list' ? 'proxy_type_list' : 'proxy_type_single',
        date = fmtDate('${j['added_at'] ?? ''}'),
        on = j['is_active'] == true;
  final int id;
  final String addr, desc, type, date;
  bool on;
}

class Note {
  Note(this.kind, this.text, this.at);
  final String kind, text, at;
}

final _archive = RegExp(r'\.(zip|rar|7z|r\d\d|z\d\d|(7z|zip|rar)\.\d{3})$', caseSensitive: false);
const _exWhy = {
  'password': '비밀번호가 걸린 압축입니다. 맞는 비밀번호를 넣어 주세요.',
  'missing_volume': '분할 압축의 조각이 모자랍니다. 빠진 조각을 받은 뒤 다시 푸세요.',
  'no_space': '압축을 풀 자리가 모자랍니다. 디스크를 비운 뒤 다시 푸세요.',
  'damaged': '압축 파일이 손상되었습니다. 파일을 다시 받아 주세요.',
  'write_failed': '저장 위치에 쓰지 못했습니다. 폴더 권한을 확인하세요.',
  'no_tool': '이 서버에는 압축을 푸는 프로그램(7-Zip)이 없습니다.',
};
final _part = RegExp(r'^(.*?)[._ -]?(?:part\d+\.rar|7z\.\d+|z\d+|r\d+)$', caseSensitive: false);

String hostOf(String url) {
  final h = Uri.tryParse(url.trim())?.host ?? '';
  return h.startsWith('www.') ? h.substring(4) : h;
}

String mmss(int s) => s >= 3600 ? '${s ~/ 3600}:${(s % 3600 ~/ 60).toString().padLeft(2, '0')}:${(s % 60).toString().padLeft(2, '0')}' : '${s ~/ 60}:${(s % 60).toString().padLeft(2, '0')}';

/// 다 받은 뒤에 할 일입니다. 한 번 하고 나면 다시 '그대로 두기' 로 돌아갑니다.
const afters = {'none': '그대로 두기', 'quit': '앱 끄기', 'sleep': 'PC 절전', 'off': 'PC 끄기'};

/// 고를 수 있는 속도 제한(MB/s)입니다. 0 은 제한 없음입니다.
const speedLimits = [0, 1, 2, 5, 10, 20, 50];

final _link = RegExp(r'https?://[^\s"<>\\|^`{}]+', caseSensitive: false);

class ApiError implements Exception {
  ApiError(this.text);
  final String text;
  @override
  String toString() => text;
}

/// 서버가 오류로 답한 것이 아니라 서버에 닿지 못했습니다.
class Offline extends ApiError {
  Offline(super.text);
}

/// 앱의 상태입니다. 서버의 /api 와 실시간 이벤트(/api/events)에서 자료를 받습니다.
class App extends ChangeNotifier {
  App() {
    token = readToken();
    lang = readPref('lang') ?? 'ko';
    WidgetsBinding.instance.platformDispatcher.onPlatformBrightnessChanged = notifyListeners;
    boot();
  }

  String base = apiOrigin();

  /// local 은 앱에 든 엔진을 쓰는 중, picking 은 다른 서버를 고르는 중이라는 뜻입니다.
  bool local = false, picking = false;
  String? token;
  Timer? _timer, _toastT, _reload;
  StreamSubscription<String>? _sub;
  bool ready = false, logged = true, authOn = false, online = false;
  String bootError = '';
  String lang = 'ko';
  List<(String, String)> langs = [];

  String view = 'home';
  /// 고른 테마의 서버 키입니다. system 이면 기기의 밝기를 따릅니다.
  String theme = 'system', user = '';
  String route = 'local';
  String filter = 'all';
  String query = '';
  /// 빈 글자면 받는 중인 것이 위로 오는 처음 차례입니다.
  String sort = '';
  bool inbox = false, selMode = false, askPw = false;
  int unread = 0;
  final sel = <String>{};
  final open = <String>{};
  final dots = <String>{};
  final urlC = TextEditingController(), pwC = TextEditingController(), findC = TextEditingController();
  final urlF = FocusNode(), findF = FocusNode();
  List<double> hist = List.filled(36, 0);
  Note? toast;
  int toastSeq = 0;
  final log = <Note>[];

  final _items = <int, Item>{};
  int page = 1, pageSize = 20;
  String span = 'all', spanFrom = '', spanTo = '';
  List<Item>? _itemsMemo;
  List<Unit>? _unitsMemo;
  List<Px> proxies = [];
  Map<String, dynamic> cfg = {}, px = {}, sys = {}, ver = {}, stats = {}, words = {};
  String apiToken = '';
  String period = '7d', from = '', to = '';
  ({String proxy, String step, int cur, int total})? trying;
  ({int done, int total})? auditing;
  bool proxyOk = false;

  /// 검수를 기다리는 다운로드의 번호입니다.
  final audits = <int>{};

  /// 줄마다 최근 16초의 속도입니다.
  final speeds = <int, List<double>>{};

  /// 링크를 추가하는 중입니다.
  bool adding = false;
  bool asc = true;
  List<String> colOrder = _loadOrder();
  final Map<String, double> _colW = _loadWidths();

  static List<String> _loadOrder() {
    final l = (readPref('colOrder') ?? '').split(',').where(gridCols.containsKey).toSet();
    return [...l, for (final k in gridCols.keys) if (!l.contains(k)) k];
  }

  static Map<String, double> _loadWidths() => {
        for (final e in (readPref('colWidth') ?? '').split(','))
          if (e.contains(':') && double.tryParse(e.split(':')[1]) != null) e.split(':')[0]: double.parse(e.split(':')[1]),
      };

  double colWidth(String k) => _colW[k] ?? gridCols[k]!.$2;
  void sizeCol(String k, double w) => set(() => _colW[k] = w);
  void saveCols() {
    writePref('colWidth', [for (final e in _colW.entries) '${e.key}:${e.value.round()}'].join(','));
    writePref('colOrder', colOrder.join(','));
  }

  void moveCol(String from, String to) {
    if (from == to) return;
    final back = colOrder.indexOf(from) > colOrder.indexOf(to);
    final l = [...colOrder]..remove(from);
    l.insert(l.indexOf(to) + (back ? 0 : 1), from);
    set(() => colOrder = l);
    saveCols();
  }

  /// 같은 제목을 누를 때마다 오름차순, 내림차순, 처음 차례로 돌아갑니다.
  void sortBy(String k) => refine(() {
        if (sort != k) {
          sort = k;
          asc = true;
        } else if (asc) {
          asc = false;
        } else {
          sort = '';
          asc = true;
        }
      });

  void pick(VoidCallback f) => set(() {
        f();
        selMode = sel.isNotEmpty;
      });

  /// 상태 문구와 색의 갈래입니다.
  (String, String) stateOf(Item i) {
    if (audits.contains(i.id)) return (t('action_audit_running'), 'down');
    if (i.stall.isNotEmpty) return (i.stallText, 'wait');
    final left = secondsTo(i.retryAt), far = left >= 3600, again = i.retrying, quota = i.kind == 'daily_quota' && again;
    if (i.wait > 0 && (i.st == 'wait' || i.st == 'parse')) return ('${t('download_waiting_time')} (${mmss(i.wait)})', 'wait');
    if (again && (i.queue ?? 0) > 1) return (far ? t('download_queue_position_at', {'when': _day(i.retryAt), 'n': i.queue}) : t('download_queue_position', {'n': i.queue}), 'wait');
    if (quota) return (secondsTo(i.quotaAt) > 0 ? t('download_quota_frees', {'when': _clock(i.quotaAt)}) : '${t('download_quota_check')} (${mmss(left)})', 'wait');
    if (again && far) return (t('download_retry_at', {'when': _clock(i.retryAt)}), 'wait');
    if (again) {
      final limit = _retryLimits[i.kind];
      return ('${t('download_retry_pending')}${limit != null && i.tries > 0 ? ' ${i.tries}/$limit' : ''} (${mmss(left)})', 'wait');
    }
    if (i.st == 'fail') {
      final g = _failGroups[i.kind];
      return (t(g?.$1 ?? 'download_failed'), g?.$2 ?? 'fail');
    }
    if (i.st == 'wait' && (i.queue ?? 0) > 1) return (t('download_queue_position', {'n': i.queue}), 'wait');
    if (i.st == 'done' && i.ex.isNotEmpty) return (i.exText, switch (i.ex) { 'running' => 'down', 'done' => 'done', 'failed' => i.exPw ? 'human' : 'fail', _ => 'wait' });
    return (t('download_${i.raw}'), i.st);
  }

  /// 상태에 마우스를 올렸을 때 나오는 자세한 설명입니다.
  String stateTip(Item i) {
    final again = i.retrying;
    if (i.st == 'done' && i.ex == 'failed') return i.exWhy;
    if (i.st == 'done' && i.ex == 'done') return '${i.exText}\n${i.exPath}';
    if (again && (i.queue ?? 0) > 1) return t('queue_position_tooltip');
    return [
      if (i.note.isNotEmpty) i.note else stateOf(i).$1,
      if (i.st == 'fail' && i.action.isNotEmpty) i.action,
      if (again) '${t('retry_cooldown', {'when': _clock(i.retryAt)})}${i.tries > 0 ? ' (${i.tries})' : ''}' else if (i.st == 'fail' && i.tries > 0) t('retry_exhausted'),
    ].join('\n');
  }

  /// 복사하거나 끌어다 놓은 것에서 찾아 아직 받지 않은 링크입니다.
  List<String> offer = [];
  List<String> _domains = [];
  String after = 'none';

  /// 다 받은 뒤의 동작까지 남은 초입니다. null 이면 세고 있지 않습니다.
  int? afterIn;
  Timer? _afterT;

  /// 업데이트를 받은 비율입니다. null 이면 받고 있지 않습니다.
  double? updating;

  /// 설치형이 시스템 알림을 띄우려고 듣습니다.
  void Function(Note, Item?)? onNote;

  /// 받는 중이거나 곧 받을 파일의 수입니다. 자동 재시도를 기다리는 것과 압축을 푸는 것도 셉니다.
  int get working => _items.values.where((i) => const ['down', 'parse', 'wait'].contains(i.st) || i.retryAt.isNotEmpty || i.unpacking).length;
  int get failed => _items.values.where((i) => i.st == 'fail').length;

  /// 옛 서버에는 압축 풀기가 없습니다.
  bool get canUnpack => cfg.containsKey('auto_extract');

  void unpack(Item i, [String password = '']) => run(() => call('POST', '/api/downloads/${i.id}/extract', {'password': password}));
  void stopUnpack(Item i) => run(() => call('POST', '/api/downloads/${i.id}/extract/cancel'), ok: tr('압축 풀기를 취소했습니다.'));

  bool get hasLimit => cfg.containsKey('speed_limit_mb');
  int get limit => (cfg['speed_limit_mb'] as num?)?.round() ?? 0;
  String limitText(int mb) => mb == 0 ? tr('제한 없음') : '$mb MB/s';

  void setLimit(int mb) => run(() async {
        final now = await call('GET', '/api/settings') as Map<String, dynamic>;
        now['speed_limit_mb'] = cfg['speed_limit_mb'] = mb;
        await call('POST', '/api/settings', now);
        notifyListeners();
      }, ok: '${tr('속도 제한')}: ${limitText(mb)}');

  /// 글에서 지원하는 사이트의 링크만 골라냅니다. 이미 목록에 있는 것은 뺍니다.
  List<String> findLinks(String text) {
    if (text.length > 5 << 20) return [];
    final have = {for (final i in _items.values) ...[i.url, i.origin]};
    bool known(String url) {
      final h = hostOf(url);
      // 구글 문서 주소는 파일이 아닌 것이 더 많아 뺍니다.
      return h != 'docs.google.com' && (h.startsWith('bunkr') || _domains.any((d) => h == d || h.endsWith('.$d')));
    }

    return {
      for (final m in _link.allMatches(text)) m[0]!.replaceAll('&amp;', '&').replaceFirst(RegExp(r'''[).,;:!?\]']+$'''), ''),
    }.where((u) => !have.contains(u) && known(u)).toList();
  }

  Future<void> takeOffer() async {
    final l = offer;
    offer = [];
    notifyListeners();
    if (l.isNotEmpty) await addLinks(l);
  }

  /// 모든 파일을 한꺼번에 멈추거나 이어받습니다.
  void everything(bool go) => run(() async {
        final l = _items.values.where((i) => go ? i.st == 'stop' : const ['down', 'parse', 'wait'].contains(i.st)).toList();
        await _each(l, (i) => '/api/downloads/${go ? 'start' : 'stop'}/${i.id}');
      }, ok: tr(go ? '모두 이어받습니다.' : '모두 정지했습니다.'));

  void countdown(String what, VoidCallback go) {
    afterIn = 60;
    _afterT?.cancel();
    _afterT = Timer.periodic(const Duration(seconds: 1), (t) {
      afterIn = afterIn! - 1;
      if (afterIn! <= 0) {
        cancelAfter();
        go();
      }
      notifyListeners();
    });
    notifyListeners();
  }

  void cancelAfter() {
    _afterT?.cancel();
    after = 'none';
    afterIn = null;
    notifyListeners();
  }

  Pal get pal => pals.firstWhere((p) => p.key == theme, orElse: () => WidgetsBinding.instance.platformDispatcher.platformBrightness == Brightness.dark ? pals[1] : pals[0]);
  List<Item> get items => _itemsMemo ??= _items.values.toList()..sort((a, b) => b.id.compareTo(a.id));

  /// 값이 바뀌었으니 목록을 다음에 쓸 때 다시 만들게 합니다.
  void _forget() {
    _itemsMemo = null;
    _unitsMemo = null;
  }

  @override
  void notifyListeners() {
    _forget();
    // 탭이 가려지면 화면 그리기가 멈추므로 제목은 여기서 바로 바꿉니다.
    final now = title;
    if (now != _title) setTitle(_title = now);
    super.notifyListeners();
  }

  String _title = '';

  /// 탭 제목입니다. 좁은 탭에서도 보이게 급한 것부터 앞에 둡니다.
  String get title {
    if (!ready || !logged) return 'ocproxy';
    if (!online) return '⚠ ${tr('연결 끊김')} · ocproxy';
    final down = _items.values.where((i) => i.st == 'down').toList();
    final parse = _items.values.where((i) => i.st == 'parse').length, wait = _items.values.where((i) => i.st == 'wait').length;
    final total = down.fold(0, (a, i) => a + i.total), got = down.fold(0, (a, i) => a + i.got);
    return [
      if (unread > 0) '($unread)',
      [
        if (down.isNotEmpty) '↓ ${speed.toStringAsFixed(1)} MB/s',
        if (total > 0) '${(got * 100 / total).floor()}%',
        if (down.isNotEmpty) tr('{n}개 받는 중', {'n': down.length}),
        if (parse > 0) tr('파싱 {n}', {'n': parse}),
        if (wait > 0) tr('대기 {n}', {'n': wait}),
        if (auditing != null) '${tr('링크 검수 중')} ${auditing!.done}/${auditing!.total}',
        'ocproxy',
      ].join(' · '),
    ].join(' ');
  }

  /// 목록을 거르는 기간입니다. 빈 글자는 제한이 없다는 뜻입니다.
  (String, String) get spanRange {
    String d(int back) => DateTime.now().subtract(Duration(days: back)).toIso8601String().substring(0, 10);
    return switch (span) { 'today' => (d(0), d(0)), '7d' => (d(6), d(0)), '30d' => (d(29), d(0)), 'custom' => (spanFrom, spanTo), _ => ('', '') };
  }

  /// 거르는 조건이 바뀌면 첫 쪽으로 돌아갑니다.
  void refine(VoidCallback f) => set(() {
        f();
        page = 1;
      });
  void showAll() => refine(() {
        findC.clear();
        query = '';
        span = 'all';
        filter = 'all';
      });
  double get speed => _items.values.fold(0.0, (a, i) => a + i.v);
  int get conc => (cfg['max_concurrent_downloads'] as num?)?.toInt() ?? 0;
  int get eta {
    final left = _items.values.where((i) => i.st == 'down').fold<double>(0, (a, i) => a + max(0, i.total - i.got));
    return speed <= 0 ? 0 : (left / 1048576 / speed).round();
  }

  String get _now {
    final d = DateTime.now();
    return '${d.hour}:${d.minute.toString().padLeft(2, '0')}';
  }

  /// 서버가 주는 문구 키를 한국어로 바꿉니다.
  String t(String key, [Map<String, dynamic>? args]) {
    var s = '${words[key] ?? key}';
    args?.forEach((k, v) => s = s.replaceAll('{$k}', '$v'));
    return s;
  }

  /// 엔진이 잇달아 대답하지 않은 횟수입니다.
  int _mute = 0;

  /// 서버를 부릅니다. 어떤 까닭으로 실패하든 사용자에게 보일 글이 든 [ApiError] 를 던집니다.
  Future<dynamic> call(String method, String path, [Object? body]) async {
    try {
      // 링크 확인처럼 오래 걸리는 일은 모두 GET 이 아닌 요청입니다.
      final j = await _call(method, path, body).timeout(Duration(seconds: method == 'GET' ? 30 : 180));
      _mute = 0;
      return j;
    } on TimeoutException {
      // 엔진이 살아 있는데 90초 넘게 대답하지 않으면 멈춘 것이므로 끝내고 다시 켭니다.
      if (local && method == 'GET' && ++_mute >= 3) killEngine();
      throw Offline(tr('서버가 대답하지 않습니다.'));
    } on FormatException {
      throw ApiError(tr('서버의 답을 읽지 못했습니다.'));
    } on ApiError {
      _mute = 0;
      rethrow;
    } on Exception catch (e) {
      // 연결 거부, 이름 찾기 실패, 인증서 오류가 모두 여기로 옵니다.
      if (e is! http.ClientException) logError('$path: $e');
      throw Offline(tr('서버에 연결할 수 없습니다.'));
    }
  }

  Future<dynamic> _call(String method, String path, Object? body) async {
    final req = http.Request(method, Uri.parse('$base$path'))
      ..headers.addAll({'Content-Type': 'application/json', if (token != null) 'Authorization': 'Bearer $token'});
    if (body != null) req.body = jsonEncode(body);
    final res = await req.send();
    final txt = utf8.decode(await res.stream.toBytes(), allowMalformed: true);
    final j = txt.isEmpty || !(res.headers['content-type'] ?? '').contains('json') ? null : jsonDecode(txt);
    if (res.statusCode == 401 && !path.startsWith('/api/auth/login')) {
      token = null;
      writeToken(null);
      logged = false;
      notifyListeners();
      throw ApiError(tr('로그인이 필요합니다.'));
    }
    if (res.statusCode == 401) throw ApiError(t('login_failed'));
    if (res.statusCode >= 400) throw ApiError(j is Map && j['detail'] != null ? t('${j['detail']}') : '${tr('서버 오류')} (HTTP ${res.statusCode})');
    return j;
  }

  /// 사용자가 누른 동작을 서버에 보냅니다. 실패하면 까닭을 알림으로 보여 줍니다.
  Future<bool> run(Future<void> Function() f, {String? ok}) async {
    try {
      await f();
      if (ok != null) say(ok, 'ok', false);
      return true;
    } on ApiError catch (e) {
      say(e.text, 'fail', false);
    } catch (e, s) {
      logError(e, s);
      say(tr('예상하지 못한 오류가 났습니다. 다시 시도해 주세요.'), 'fail', false);
    }
    return false;
  }

  /// 파일이나 브라우저를 여는 일이 되지 않으면 까닭을 알립니다.
  Future<void> tell(Future<String?> work) async {
    final why = await work;
    if (why != null) say(tr(why), 'fail', false);
  }

  /// 서버 주소를 확인하고 저장합니다. ocproxy 서버가 아니면 까닭을 돌려줍니다.
  Future<String?> connect(String input) async {
    var url = input.trim();
    if (url.isEmpty) return tr('서버 주소를 입력하세요.');
    if (!url.contains('://')) url = 'http://$url';
    final u = Uri.tryParse(url);
    if (u == null || u.host.isEmpty || !u.scheme.startsWith('http')) return tr('주소 형식이 올바르지 않습니다.');
    final origin = u.origin;
    try {
      final res = await http.get(Uri.parse('$origin/api/auth/status')).timeout(const Duration(seconds: 8));
      final json = (res.headers['content-type'] ?? '').contains('json') ? jsonDecode(res.body) : null;
      if (json is! Map || json['authentication_enabled'] == null) return tr('이 주소는 ocproxy 서버가 아닙니다. 로그인 페이지가 앞을 막는 주소도 쓸 수 없습니다.');
    } on Exception catch (e) {
      logError('$origin: $e');
      // 주소 오류, 시간 초과, 인증서 오류를 모두 연결 실패로 알립니다.
      return tr('서버에 연결할 수 없습니다.');
    }
    if (origin != base) {
      _drop();
      base = origin;
      writePref('server', origin);
    }
    picking = false;
    ready = false;
    notifyListeners();
    await boot();
    return null;
  }

  /// 이 PC 의 엔진 대신 다른 서버를 고르게 합니다.
  void pickServer() {
    _drop();
    stopEngine();
    picking = true;
    _again();
  }

  /// 서버 연결을 지우고 이 PC 에서 직접 받습니다.
  void useLocal() {
    _drop();
    writePref('server', null);
    picking = false;
    _again();
  }

  void _again() {
    base = '';
    local = false;
    ready = false;
    notifyListeners();
    boot();
  }

  void retry() {
    bootError = '';
    ready = false;
    notifyListeners();
    boot();
  }

  final _deaths = <DateTime>[];

  /// 엔진이 죽으면 바로 다시 켭니다. 받던 파일은 엔진이 켜지면서 이어받습니다.
  /// 5분 안에 네 번째로 죽으면 켜도 또 죽는 것이므로 멈추고 알립니다.
  void _engineDied() {
    final now = DateTime.now();
    _deaths.removeWhere((t) => now.difference(t) > const Duration(minutes: 5));
    _deaths.add(now);
    _mute = 0;
    _sub?.cancel();
    _timer?.cancel();
    token = null;
    base = '';
    local = online = false;
    if (_deaths.length > 3) {
      _deaths.clear();
      bootError = tr('다운로드 엔진이 자꾸 멈춥니다. 기록을 확인한 뒤 다시 켜 보세요.');
      ready = true;
      return notifyListeners();
    }
    ready = false;
    notifyListeners();
    boot().then((_) {
      if (local && bootError.isEmpty) say(tr('다운로드 엔진이 멈춰서 다시 켰습니다. 받던 파일은 이어받습니다.'));
    });
  }

  void _drop() {
    _again10?.cancel();
    logout();
    _items.clear();
    log.clear();
    unread = 0;
    logged = true;
    bootError = '';
  }

  Timer? _again10;

  Future<void> boot() async {
    _again10?.cancel();
    final from = base;
    try {
      await _boot();
    } on Offline catch (e) {
      // 컴퓨터를 켤 때 함께 켜지면 네트워크가 늦게 붙습니다. 10초마다 조용히 다시 해 봅니다.
      if (from.isNotEmpty) _again10 = Timer(const Duration(seconds: 10), boot);
      bootError = '${e.text}${base.isEmpty || local ? '' : ' ($base)'}';
    } on ApiError catch (e) {
      if (logged) bootError = e.text;
    } on EngineError catch (e) {
      bootError = tr(e.text);
    } catch (e, s) {
      logError(e, s);
      bootError = tr('서버의 답을 읽지 못했습니다.');
    }
    ready = true;
    notifyListeners();
  }

  Future<void> _boot() async {
    if (base.isEmpty) {
      uiKo = lang == 'ko';
      if (!hasEngine || picking) return Future.microtask(() {});
      final e = await startEngine(_engineDied);
      base = e.url;
      local = true;
      token = '${(await call('POST', '/api/auth/login', {'username': 'local', 'password': e.password}))['access_token']}';
    }
    final a = await call('GET', '/api/auth/status');
    authOn = a['authentication_enabled'] == true;
    langs = [for (final l in (await call('GET', '/api/locales'))['languages'] as List) ('${l['code']}', '${l['name']}')];
    await loadLang(lang);
    if (authOn) {
      logged = token != null;
      if (logged) await loadUser();
    }
    if (logged) await start();
    bootError = '';
  }

  Future<void> loadUser() async => user = '${(await call('GET', '/api/auth/verify'))['user']['username'] ?? ''}';

  /// 언어 파일을 받습니다. 서버 파일에 없는 문구는 lang.dart 의 한국어나 영어로 나옵니다.
  Future<void> loadLang(String code) async {
    final en = await call('GET', '/api/locales/en.json') as Map<String, dynamic>;
    words = {...en, ...await call('GET', '/api/locales/$code.json') as Map<String, dynamic>};
    lang = code;
    uiKo = code == 'ko';
    writePref('lang', code);
  }

  Future<void> login(String user, String pass) => run(() async {
        final j = await call('POST', '/api/auth/login', {'username': user, 'password': pass});
        token = '${j['access_token']}';
        writeToken(token);
        logged = true;
        await loadUser();
        await start();
        notifyListeners();
      });

  void logout() {
    token = null;
    writeToken(null);
    _sub?.cancel();
    _timer?.cancel();
    _items.clear();
    logged = false;
    view = 'home';
    notifyListeners();
  }

  Future<void> start() async {
    cfg = await call('GET', '/api/settings') as Map<String, dynamic>;
    final want = '${cfg['language'] ?? 'ko'}';
    if (want != lang && langs.any((l) => l.$1 == want)) await loadLang(want);
    theme = '${cfg['theme'] ?? 'system'}';
    await Future.wait([loadLists(), loadProxy(), loadSide()]);
    if (installed) await _loadDomains();
    _sub?.cancel();
    _sub = events('$base/api/events${token == null ? '' : '?token=${Uri.encodeComponent(token!)}'}').listen(onEvent);
    _timer?.cancel();
    _timer = Timer.periodic(const Duration(seconds: 1), (_) => _tick());
  }

  /// 옛 서버에는 이 주소가 없습니다. 그때는 링크 찾기만 쉬고 나머지는 그대로 씁니다.
  Future<void> _loadDomains() async {
    try {
      _domains = ((await call('GET', '/api/hosters'))['domains'] as List).cast<String>();
    } on ApiError {
      _domains = [];
    }
  }

  int _n = 0;
  void _tick() {
    hist = [...hist.skip(1), speed];
    speeds.removeWhere((id, _) => _items[id]?.st != 'down');
    for (final i in _items.values.where((i) => i.st == 'down')) {
      final l = speeds[i.id] ??= [];
      l.add(i.v);
      if (l.length > 16) l.removeAt(0);
    }
    for (final i in _items.values) {
      if (i.wait > 0) i.wait--;
    }
    if (++_n % 5 == 0 && !_sideBusy) loadSide();
    if (_n % 20 == 0) _quiet(loadLists);
    notifyListeners();
  }

  void _merge(List<dynamic> rows) {
    for (final r in rows) {
      final j = r as Map<String, dynamic>;
      (_items[j['id'] as int] ??= Item(j['id'] as int)).apply(j);
    }
  }

  Future<List<dynamic>> _pages(String kind, int size) async {
    final out = <dynamic>[];
    for (var n = 1;; n++) {
      final j = await call('GET', '/api/downloads/$kind?page=$n&page_size=$size');
      out.addAll(j['downloads'] as List);
      if (n >= (j['total_pages'] as int)) return out;
    }
  }

  /// 진행중 목록은 통째로 받습니다. 완료 목록은 최근 것만 받고, 건수가 어긋날 때만 전부 다시 받습니다.
  Future<void> loadLists() async {
    final w = await _pages('working', 500);
    final d = await call('GET', '/api/downloads/completed?page=1&page_size=50');
    final live = {for (final r in w) r['id'] as int};
    _items.removeWhere((id, i) => i.st != 'done' && !live.contains(id));
    _merge(w);
    _merge(d['downloads'] as List);
    if (_items.values.where((i) => i.st == 'done').length != d['total_count']) {
      final all = await _pages('completed', 1000);
      final ids = {for (final r in all) r['id'] as int};
      _items.removeWhere((id, i) => i.st == 'done' && !ids.contains(id));
      _merge(all);
    }
    online = true;
    notifyListeners();
  }

  /// 뒤에서 도는 새로고침입니다. 실패하면 알림 대신 연결 표시만 바꿉니다.
  Future<void> _quiet(Future<void> Function() f) async {
    try {
      await f();
    } on ApiError {
      online = false;
    } catch (e, s) {
      logError(e, s);
    }
  }

  Future<void> loadProxy() async {
    final l = await call('GET', '/api/proxies/');
    proxies = [for (final j in l['proxies'] as List) Px(j as Map<String, dynamic>)];
    px = await call('GET', '/api/proxy-status') as Map<String, dynamic>;
    proxyOk = (await call('GET', '/api/proxies/available'))['available'] == true;
    if (!proxyOk) route = 'local';
    notifyListeners();
  }

  /// 앞서 받은 값과 견주어 네트워크 속도(초당 바이트)를 셈합니다.
  ({double down, double up}) net = (down: 0, up: 0);
  ({num recv, num sent, DateTime at})? _netLast;
  void _netTick() {
    final n = sys['network'];
    if (n is! Map) return;
    final now = DateTime.now(), last = _netLast;
    final recv = (n['bytes_recv'] as num?) ?? 0, sent = (n['bytes_sent'] as num?) ?? 0;
    if (last != null) {
      final s = now.difference(last.at).inMilliseconds / 1000;
      if (s < .5) return;
      net = (down: max(0, (recv - last.recv) / s), up: max(0, (sent - last.sent) / s));
    }
    _netLast = (recv: recv, sent: sent, at: now);
  }

  bool _sideBusy = false;
  Future<void> loadSide() async {
    _sideBusy = true;
    await _quiet(() async {
      px = await call('GET', '/api/proxy-status') as Map<String, dynamic>;
      sys = await call('GET', '/api/system/stats') as Map<String, dynamic>;
      _netTick();
      if (ver.isEmpty) ver = await call('GET', '/api/version') as Map<String, dynamic>;
      online = true;
    });
    _sideBusy = false;
  }

  Future<void> loadStats() => run(() async {
        final now = DateTime.now();
        String d(DateTime x) => x.toIso8601String().substring(0, 10);
        final q = switch (period) {
          'today' => '?start_date=${d(now)}&end_date=${d(now)}',
          '7d' => '?start_date=${d(now.subtract(const Duration(days: 6)))}&end_date=${d(now)}',
          '30d' => '?start_date=${d(now.subtract(const Duration(days: 29)))}&end_date=${d(now)}',
          'custom' => '?start_date=$from&end_date=$to',
          _ => '',
        };
        stats = await call('GET', '/api/history/stats$q') as Map<String, dynamic>;
        notifyListeners();
      });

  void _later() {
    _reload?.cancel();
    _reload = Timer(const Duration(milliseconds: 350), () => _quiet(loadLists));
  }

  /// 한 건이 잘못되어도 다음 이벤트는 계속 받습니다.
  void onEvent(String raw) {
    try {
      _event(raw);
    } catch (e, s) {
      logError(e, s);
    }
  }

  void _event(String raw) {
    final m = jsonDecode(raw) as Map<String, dynamic>;
    final type = '${m['type']}', d = m['data'];
    switch (type) {
      case 'status_update':
        // 숫자만 바뀌었으면 1초마다 도는 [_tick] 이 한꺼번에 그립니다.
        if (!_update(d as Map<String, dynamic>)) return _forget();
      case 'batch_status_update':
        for (final r in d as List) {
          _update(r as Map<String, dynamic>);
        }
      case 'filename_update' || 'file_info_updated' || 'download_updated' || 'proxy_toggled':
        final id = int.tryParse('${d['id']}');
        if (id != null && _items[id] != null) _items[id]!.apply(d as Map<String, dynamic>);
      case 'extract_update':
        final it = _items[int.tryParse('${d['id']}')], was = it?.ex;
        it?.apply(d as Map<String, dynamic>);
        if (it != null && it.ex != was) {
          if (it.ex == 'done') say('${tr('압축 풀기 완료')}: ${nameOf(it)}', 'ok', true, it);
          if (it.ex == 'failed') say('${it.exText}: ${nameOf(it)}', 'fail', true, it);
        }
      case 'waiting':
        final id = int.tryParse('${d['id']}');
        if (id != null) _items[id]?.wait = (d['remaining'] as num).toInt();
      case 'wait_countdown_complete':
        _items[int.tryParse('${d['id']}')]?.wait = 0;
      case 'proxy_trying':
        trying = (proxy: '${d['proxy']}', step: '${d['step'] ?? ''}', cur: (d['current'] as num?)?.toInt() ?? 0, total: (d['total'] as num?)?.toInt() ?? 0);
        if (d['failed'] is num) px['fail_count'] = d['failed'];
      case 'proxy_success' || 'proxy_failed' || 'proxy_reset':
        trying = null;
        _quiet(loadProxy);
      case 'audit_progress':
        final done = (d['done'] ?? d['processed'] ?? 0) as num, total = (d['total'] ?? 0) as num;
        final counts = (d['counts'] as Map?) ?? d as Map, item = d['item'];
        if (item is Map) {
          final id = int.tryParse('${item['id']}');
          audits.remove(id);
          _items[id]?.apply({'failure_kind': item['failure_kind'], if (item.containsKey('next_retry_at')) 'next_retry_at': item['next_retry_at']});
        }
        final fin = d['finished'] == true || d['status'] == 'done' || (total > 0 && done >= total);
        auditing = fin ? null : (done: done.toInt(), total: total.toInt());
        if (fin) {
          audits.clear();
          final alive = (counts['alive'] as num?) ?? 0, dead = (counts['dead'] as num?) ?? 0;
          say(t('audit_done', {'alive': alive, 'dead': dead, 'other': max<num>(0, total - alive - dead)}), 'ok');
          _later();
        }
      case 'probe_result':
        final id = int.tryParse('${d['id']}'), it = _items[id], kind = '${d['kind'] ?? 'unknown'}';
        audits.remove(id);
        it?.apply({'failure_kind': d['failure_kind'], if ((d as Map).containsKey('next_retry_at')) 'next_retry_at': d['next_retry_at']});
        final told = switch (kind) { 'alive' => t('probe_alive_message'), 'dead' => t('probe_dead_message'), _ => '${d['summary'] ?? t('kind_$kind')}' };
        say('${it == null ? tr('검수 결과') : nameOf(it)}: $told', kind == 'alive' ? 'ok' : kind == 'dead' ? 'fail' : 'info');
        _later();
      case 'download_deleted' || 'downloads_bulk_deleted':
        final ids = d is Map && d['ids'] is List ? (d['ids'] as List).map((e) => int.parse('$e')) : [int.tryParse('${d is Map ? d['id'] : d}') ?? -1];
        for (final id in ids) {
          _items.remove(id);
        }
        _later();
      case 'download_added' || 'download_started' || 'download_resumed' || 'download_retried' || 'download_stopped' || 'download_reset' || 'batch_started' || 'batch_stopped' || 'force_refresh':
        _later();
    }
    notifyListeners();
  }

  /// 상태가 바뀌는 순간을 알림으로 남깁니다. 상태나 줄 수가 바뀌었으면 true 입니다.
  bool _update(Map<String, dynamic> j) {
    final id = int.tryParse('${j['id']}');
    if (id == null) return false;
    final known = _items[id], before = known?.st;
    final i = _items[id] ??= Item(id);
    i.apply(j);
    if (known == null) {
      _later();
      return true;
    }
    if (before == i.st) return false;
    _later();
    final n = i.name.isEmpty ? '#$id' : i.name;
    switch (i.st) {
      case 'done':
        say('${tr('다운로드 완료')}: $n', 'ok', true, i);
        if (filter != 'done' && filter != 'all') dots.add('done');
      case 'fail':
        say('${tr('다운로드 실패')}: $n${i.note.isEmpty ? '' : ' · ${i.note}'}', 'fail', true, i);
      case 'down' when before == 'parse' || before == 'wait':
        say('${tr('다운로드 시작')}: $n', 'info');
    }
    return true;
  }

  List<Unit> units() => _unitsMemo ??= _group();

  /// 파일명입니다. 아직 모르면 지금 상태와 링크를 함께 보여 줍니다.
  String nameOf(Item i) {
    if (i.name.isNotEmpty) return i.name;
    final why = t(switch (i.st) { 'wait' => i.raw == 'pending' ? 'file_name_queued' : 'file_name_fetching', 'done' => 'file_name_unresolved', 'fail' || 'stop' => 'file_name_failed', _ => 'file_name_fetching' });
    return i.url.isEmpty ? why : '$why · ${i.url.replaceFirst(RegExp(r'^https?://(www\.)?'), '')}';
  }

  Unit single(Item i) => Unit()
    ..id = '${i.id}'
    ..name = nameOf(i)
    ..host = i.host
    ..route = i.route
    ..st = i.st
    ..size = i.size
    ..note = i.hint
    ..p = i.p
    ..v = i.v
    ..item = i;

  /// 지난번에 만든 묶음과 그때 조각들의 상태입니다.
  final _groups = <String, (int, Unit)>{};
  Map<String, dynamic>? _unitsWords;

  List<Unit> _group() {
    if (!identical(_unitsWords, words)) {
      // 줄에 든 문구가 바뀌므로 모두 다시 만듭니다.
      _unitsWords = words;
      _groups.clear();
      for (final i in _items.values) {
        i._unitRev = -1;
      }
    }
    final g = <String, Unit>{};
    final out = <Unit>[];
    for (final i in items) {
      final k = i.stem;
      if (k == null) {
        if (i._unitRev != i.rev) {
          i._unit = single(i);
          i._unitRev = i.rev;
        }
        out.add(i._unit!);
        continue;
      }
      final u = g.putIfAbsent(k, () {
        final n = Unit()
          ..id = 'g-$k'
          ..name = k
          ..host = i.host
          ..route = i.route;
        out.add(n);
        return n;
      });
      u.kids.add(i);
    }
    _groups.removeWhere((k, _) => !g.containsKey(k));
    for (var n = 0; n < out.length; n++) {
      final u = out[n];
      if (!u.grp) continue;
      final sign = Object.hashAll([for (final i in u.kids) ...[i.id, i.rev]]), old = _groups[u.name];
      if (old != null && old.$1 == sign) {
        out[n] = old.$2;
        continue;
      }
      _groups[u.name] = (sign, u);
      u.kids.sort((a, b) => a.name.compareTo(b.name));
      bool has(String s) => u.kids.any((i) => i.st == s);
      u.st = has('down') ? 'down' : has('parse') ? 'parse' : has('fail') ? 'fail' : has('wait') ? 'wait' : has('stop') ? 'stop' : 'done';
      final tot = u.kids.fold<int>(0, (a, i) => a + i.total);
      u.p = tot > 0 ? u.kids.fold<int>(0, (a, i) => a + i.got) / tot * 100 : u.kids.fold(0.0, (a, i) => a + i.p) / u.kids.length;
      u.v = u.kids.fold(0.0, (a, i) => a + i.v);
      final dn = u.kids.where((i) => i.st == 'done').length;
      u.size = tot > 0 ? fmtSize(tot) : '';
      final ex = u.pack?.exText ?? '';
      u.note = '${tr('분할 {n}개 · {d}/{n} 완료', {'n': u.kids.length, 'd': dn})}${ex.isEmpty ? '' : ' · $ex'}';
    }
    return out;
  }

  void say(String text, [String kind = 'info', bool keep = true, Item? about]) {
    toast = Note(kind, text, _now);
    toastSeq++;
    _toastT?.cancel();
    _toastT = Timer(Duration(milliseconds: kind == 'fail' ? 4200 : 2400), () {
      toast = null;
      notifyListeners();
    });
    if (keep && kind != 'busy') {
      onNote?.call(toast!, about);
      log.insert(0, toast!);
      if (log.length > 60) log.removeLast();
      if (!inbox) unread++;
    }
    notifyListeners();
  }

  void go(String v) {
    view = v;
    dots.remove(v);
    if (v == 'dash') loadStats();
    if (v == 'proxy') run(loadProxy);
    if (v == 'set') {
      run(() async {
        cfg = await call('GET', '/api/settings') as Map<String, dynamic>;
        apiToken = '${(await call('GET', '/api/settings/api-token'))['api_token'] ?? ''}';
        notifyListeners();
      });
    }
    notifyListeners();
  }

  void set(VoidCallback f) {
    f();
    notifyListeners();
  }

  Future<void> _each(Iterable<Item> l, String Function(Item) path, {String method = 'POST', Object? body}) async {
    for (final i in l) {
      await call(method, path(i), body);
    }
    _later();
  }

  /// 줄의 주 단추입니다. 상태에 따라 일시정지, 이어받기, 재시도가 됩니다.
  void act(Unit u) {
    if (!u.grp) return actItem(u.item!);
    final live = u.kids.where((i) => ['down', 'parse', 'wait'].contains(i.st)).toList();
    if (live.isNotEmpty) {
      run(() => _each(live, (i) => '/api/downloads/stop/${i.id}'), ok: '${t('action_pause')}: ${u.name} (${live.length})');
    } else if (u.st == 'done') {
      again(u.kids);
    } else {
      run(() async {
        await _each(u.kids.where((i) => i.st == 'stop'), (i) => '/api/downloads/start/${i.id}');
        await _each(u.kids.where((i) => i.st == 'fail'), (i) => '/api/retry/${i.id}');
      }, ok: '${t('action_resume')}: ${u.name}');
    }
  }

  void actItem(Item i, {String? password}) {
    if (i.retrying) {
      run(() => _each([i], (x) => '/api/downloads/stop/${x.id}'), ok: tr('자동 재시도를 취소했습니다.'));
    } else if (['down', 'parse', 'wait'].contains(i.st)) {
      run(() => _each([i], (x) => '/api/downloads/stop/${x.id}'), ok: '${t('action_pause')}: ${i.name}');
    } else if (i.st == 'stop') {
      run(() => _each([i], (x) => '/api/downloads/start/${x.id}'), ok: '${t('action_resume')}: ${i.name}');
    } else if (i.st == 'fail') {
      run(() => _each([i], (x) => '/api/retry/${x.id}', body: password == null ? null : {'password': password}), ok: '${t('action_retry')}: ${i.name}');
    } else {
      again([i]);
    }
  }

  /// 완료한 파일을 새로 받습니다. 파일이 디스크에 남아 있으면 서버가 그렇다고 알려 줍니다.
  Future<void> again(List<Item> l) async {
    for (final i in l) {
      final ok = await run(() => _add(i.url, '', i.route == 'proxy', t('redownload_requested')));
      if (!ok) break;
    }
    _later();
  }

  Future<void> _add(String url, String password, bool proxy, [String? ok]) async {
    final j = await call('POST', '/api/download/', {'url': url, 'password': password, 'use_proxy': proxy});
    if (j is Map && j['message_key'] != null) {
      say(t('${j['message_key']}', (j['message_args'] as Map?)?.cast<String, dynamic>()), 'info', false);
    } else if (ok != null) {
      say(ok, 'ok', false);
    }
  }

  void switchRoute() {
    if (!proxyOk) return say(t('proxy_unavailable_tooltip'), 'fail', false);
    route = route == 'proxy' ? 'local' : 'proxy';
    say(t(route == 'proxy' ? 'mode_switched_to_proxy' : 'mode_switched_to_local'), 'ok', false);
  }

  /// 클립보드의 글자를 입력칸에 넣습니다. 링크이면 바로 추가합니다.
  Future<void> paste() async {
    final s = (await pasteText())?.trim();
    if (s == null) return say(t('clipboard_access_denied_desktop'), 'info', false);
    if (s.isEmpty) return say(t('clipboard_empty'), 'info', false);
    urlC.text = s;
    if (hostOf(s.split(RegExp(r'\s+')).first).isEmpty) return say(t('clipboard_pasted'), 'info', false);
    await add();
  }

  Future<void> add() async {
    final ls = urlC.text.split(RegExp(r'\s+')).where((s) => s.isNotEmpty).toList();
    if (ls.isEmpty) return say(tr('다운로드 링크를 입력하세요.'), 'fail', false);
    if (adding) return;
    set(() => adding = true);
    final n = await addLinks(ls, pwC.text);
    adding = false;
    notifyListeners();
    if (n == 0) return;
    urlC.clear();
    pwC.clear();
    askPw = false;
    notifyListeners();
  }

  /// 링크를 차례로 추가하고 추가한 수를 돌려줍니다.
  Future<int> addLinks(List<String> ls, [String password = '']) async {
    var added = 0;
    for (final u in ls) {
      final ok = await run(() => _add(u, password, route == 'proxy'));
      if (ok) added++;
    }
    if (added > 0) {
      offer = [for (final u in offer) if (!ls.contains(u)) u];
      say(added > 1 ? tr('다운로드 {n}개를 추가했습니다.', {'n': added}) : t('download_added_successfully'), 'ok', false);
      _later();
    }
    notifyListeners();
    return added;
  }

  Future<void> _delete(List<int> ids, String ok) => run(() async {
        await call('POST', '/api/downloads/bulk-delete', {'ids': ids});
        for (final id in ids) {
          _items.remove(id);
        }
        _later();
      }, ok: ok);

  void remove(Unit u) => _delete([for (final i in u.all) i.id], '${tr('삭제 완료')}: ${u.name}');

  void bulkDelete() {
    final us = units().where((u) => sel.contains(u.id)).toList();
    _delete([for (final u in us) ...u.all.map((i) => i.id)], t('bulk_delete_success', {'count': us.length}));
    sel.clear();
    selMode = false;
  }

  List<int> pickedIds() => [for (final u in units().where((u) => sel.contains(u.id))) ...u.all.map((i) => i.id)];

  void stopAll(String r) => run(() async {
        await call('POST', '/api/downloads/stop-all-$r');
        _later();
      }, ok: tr('{r} 다운로드를 모두 정지했습니다.', {'r': t(r == 'proxy' ? 'proxy_title' : 'local_title')}));

  void restartFailed(String r) => run(() async {
        await call('POST', '/api/downloads/restart-failed-$r');
        _later();
      }, ok: tr('실패한 {r} 다운로드를 다시 시작합니다.', {'r': t(r == 'proxy' ? 'proxy_title' : 'local_title')}));

  void toggleRoute(Unit u) => run(() => _each(u.all, (i) => '/api/downloads/${i.id}/proxy-toggle', method: 'PUT'), ok: t('proxy_mode_restarted'));

  void audit(Map<String, dynamic> body) => run(() async {
        final j = await call('POST', '/api/downloads/audit', body);
        final n = j is Map ? (j['total'] ?? j['count'] ?? 0) : 0;
        if (n != 0 && body['ids'] is List) audits.addAll((body['ids'] as List).cast<int>());
        say(n == 0 ? t('audit_no_targets') : t('audit_started', {'total': n}), 'info');
      });

  Future<void> probe(Item i) async {
    set(() => audits.add(i.id));
    final ok = await run(() => call('POST', '/api/downloads/${i.id}/probe'), ok: '${tr('검수 요청')}: ${i.name}');
    if (!ok) set(() => audits.remove(i.id));
  }

  void addProxy(String addr, [String desc = '']) {
    if (addr.trim().isEmpty) return say(tr('프록시 주소를 입력하세요.'), 'fail', false);
    run(() async {
      await call('POST', '/api/proxies', {'address': addr.trim(), 'description': desc.trim()});
      await loadProxy();
    }, ok: t('proxy_added_success'));
  }

  void delProxy(Px x) => run(() async {
        await call('DELETE', '/api/proxies/${x.id}');
        await loadProxy();
      }, ok: t('proxy_deleted_success'));

  void toggleProxy(Px x) => run(() async {
        await call('PUT', '/api/proxies/${x.id}/toggle');
        await loadProxy();
      });

  void resetProxies() => run(() async {
        await call('POST', '/api/proxy-status/reset');
        await loadProxy();
      }, ok: t('proxy_reset_success'));

  void saveCfg() => run(() async {
        cfg['theme'] = theme;
        await call('POST', '/api/settings', cfg);
      }, ok: t('settings_saved'));

  @override
  void dispose() {
    _timer?.cancel();
    _toastT?.cancel();
    _afterT?.cancel();
    _reload?.cancel();
    _again10?.cancel();
    _sub?.cancel();
    urlC.dispose();
    pwC.dispose();
    findC.dispose();
    urlF.dispose();
    findF.dispose();
    super.dispose();
  }
}
