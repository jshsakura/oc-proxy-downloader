import 'package:flutter/material.dart';
import 'dart:async';
import 'dart:convert';
import 'dart:math';

import 'app.dart';
import 'desk.dart';
import 'grid.dart' show unpackAction;
import 'lang.dart';
import 'plat.dart';
import 'ui.dart';

/// 쉽캣의 안내 카드입니다. 첫 초점은 그만두는 쪽에 둡니다.
Future<void> notice(BuildContext context, {required String icon, required String title, required String text, String? path, required String ok, required VoidCallback onOk, bool danger = false}) {
  return showDialog<void>(
    context: context,
    barrierColor: Colors.black.withValues(alpha: .45),
    builder: (c) => Center(
      child: Material(
        color: Colors.transparent,
        child: Container(
          width: 400,
          margin: const EdgeInsets.all(16),
          padding: const EdgeInsets.fromLTRB(18, 18, 18, 16),
          decoration: BoxDecoration(color: const Color(0xFF1E1E2E), borderRadius: BorderRadius.circular(16), boxShadow: const [BoxShadow(color: Color(0x59000000), blurRadius: 28, offset: Offset(0, 8))]),
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            Container(
              width: 38,
              height: 38,
              decoration: const BoxDecoration(color: Color(0x1AFFFFFF), shape: BoxShape.circle),
              alignment: Alignment.center,
              child: Ico(icon, size: 18, color: const Color(0xFFFFB067), spot: const Color(0xFFFFB067)),
            ),
            const SizedBox(height: 10),
            Text(title, textAlign: TextAlign.center, style: ts(15, const Color(0xFFF2F1EE), w: FontWeight.w700)),
            const SizedBox(height: 6),
            Text(text, textAlign: TextAlign.center, style: ts(13, const Color(0xD9F2F1EE), h: 1.5)),
            if (path != null) ...[
              const SizedBox(height: 10),
              Container(
                width: double.infinity,
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
                decoration: BoxDecoration(color: const Color(0x59000000), borderRadius: BorderRadius.circular(10)),
                child: Text(path, style: const TextStyle(fontFamily: 'monospace', fontSize: 12, color: Color(0xFFF2F1EE))),
              ),
            ],
            const SizedBox(height: 14),
            Row(mainAxisAlignment: MainAxisAlignment.center, children: [
              _pill(ok, danger ? bad : hit, const Color(0xFF11111B), () {
                Navigator.pop(c);
                onOk();
              }),
              const SizedBox(width: 8),
              _pill(tr('취소'), const Color(0x1FFFFFFF), const Color(0xFFF2F1EE), () => Navigator.pop(c), auto: true),
            ]),
          ]),
        ),
      ),
    ),
  );
}

Widget _pill(String t, Color bg, Color fg, VoidCallback onTap, {bool auto = false}) => TextButton(
      autofocus: auto,
      onPressed: onTap,
      style: TextButton.styleFrom(backgroundColor: bg, foregroundColor: fg, minimumSize: const Size(0, 38), padding: const EdgeInsets.symmetric(horizontal: 20), shape: const StadiumBorder()),
      child: Text(t, style: ts(13.5, fg, w: FontWeight.w700)),
    );

class _Head extends StatelessWidget {
  const _Head(this.title, {required this.app, this.trailing = const []});
  final String title;
  final App app;
  final List<Widget> trailing;

  @override
  Widget build(BuildContext context) {
    final p = app.pal, mob = isMob(context);
    final back = Press(
      label: tr('뒤로'),
      onTap: () => app.go('home'),
      scale: .9,
      child: Container(
        width: 36,
        height: 36,
        decoration: BoxDecoration(color: p.card, borderRadius: BorderRadius.circular(11)),
        alignment: Alignment.center,
        child: Ico('back', size: 17, color: p.ink),
      ),
    );
    final name = Text(title, style: ts(mob ? 17 : 18, p.ink, w: FontWeight.w700));
    return Padding(
      padding: const EdgeInsets.only(bottom: 18),
      child: mob
          ? Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Row(children: [back, const SizedBox(width: 10), name]),
              if (trailing.isNotEmpty) ...[const SizedBox(height: 8), SingleChildScrollView(scrollDirection: Axis.horizontal, child: Row(children: trailing))],
            ])
          : Row(children: [back, const SizedBox(width: 10), name, const Spacer(), ...trailing]),
    );
  }
}

class _Rows extends StatelessWidget {
  const _Rows({required this.pal, required this.children});
  final Pal pal;
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => ClipRRect(
        borderRadius: BorderRadius.circular(16),
        child: Column(children: [
          for (var i = 0; i < children.length; i++) Padding(padding: EdgeInsets.only(top: i == 0 ? 0 : 2), child: children[i]),
        ]),
      );
}

/// 창 틀입니다. 상세정보, 검수, 비밀번호 창이 같이 씁니다.
Future<void> sheet(BuildContext context, App app, {required String title, required Widget Function(BuildContext, StateSetter) body, double width = 480}) {
  final p = app.pal;
  return showDialog<void>(
    context: context,
    barrierColor: Colors.black.withValues(alpha: .45),
    builder: (c) => Center(
      child: Material(
        color: Colors.transparent,
        child: Container(
          width: width,
          margin: const EdgeInsets.all(12),
          constraints: BoxConstraints(maxHeight: MediaQuery.of(c).size.height - 48),
          padding: const EdgeInsets.fromLTRB(22, 18, 22, 20),
          decoration: BoxDecoration(color: p.card, borderRadius: BorderRadius.circular(16), boxShadow: const [BoxShadow(color: Color(0x59000000), blurRadius: 28, offset: Offset(0, 8))]),
          child: StatefulBuilder(
            builder: (c2, setS) => Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Row(children: [
                Expanded(child: Text(title, style: ts(14.5, p.ink, w: FontWeight.w700))),
                Btn(tr('닫기'), pal: p, onTap: () => Navigator.pop(c)),
              ]),
              const SizedBox(height: 8),
              Flexible(child: SingleChildScrollView(child: body(c2, setS))),
            ]),
          ),
        ),
      ),
    ),
  );
}

Widget field(Pal p, String hint, {String init = '', double? width, bool hide = false, ValueChanged<String>? on, TextEditingController? c, ValueChanged<String>? done}) =>
    _Field(p, hint, init: init, width: width, hide: hide, on: on, c: c, done: done);

/// 입력칸입니다. 가리는 칸에는 눌러서 보는 눈 단추가 붙습니다.
class _Field extends StatefulWidget {
  const _Field(this.p, this.hint, {required this.init, this.width, required this.hide, this.on, this.c, this.done});
  final Pal p;
  final String hint, init;
  final double? width;
  final bool hide;
  final ValueChanged<String>? on, done;
  final TextEditingController? c;

  @override
  State<_Field> createState() => _FieldState();
}

class _FieldState extends State<_Field> {
  late final _own = TextEditingController(text: widget.init);
  final node = FocusNode();
  bool shown = false;

  @override
  void didUpdateWidget(_Field old) {
    super.didUpdateWidget(old);
    // 폴더 선택이나 되돌리기처럼 밖에서 값이 바뀐 때만 글자를 맞춥니다.
    if (old.init != widget.init && _own.text != widget.init) _own.text = widget.init;
  }

  @override
  void dispose() {
    _own.dispose();
    node.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final p = widget.p;
    return FocusArea(
      node: node,
      child: Container(
      width: widget.width,
      height: 36,
      padding: EdgeInsets.only(left: 12, right: widget.hide ? 4 : 12),
      alignment: Alignment.centerLeft,
      decoration: BoxDecoration(color: p.up, borderRadius: BorderRadius.circular(9)),
      child: Row(children: [
        Expanded(
          child: TextField(
            controller: widget.c ?? _own,
            focusNode: node,
            obscureText: widget.hide && !shown,
            onChanged: widget.on,
            onSubmitted: widget.done,
            style: ts(12, p.ink, num: true),
            cursorColor: hit,
            decoration: InputDecoration(isCollapsed: true, border: InputBorder.none, hintText: widget.hint, hintStyle: ts(12, p.soft)),
          ),
        ),
        if (widget.hide)
          Press(
            label: tr(shown ? '글자 가리기' : '글자 보기'),
            onTap: () => setState(() => shown = !shown),
            child: SizedBox(width: 28, height: 36, child: Center(child: Icon(shown ? Icons.visibility_off_outlined : Icons.visibility_outlined, size: 16, color: p.soft))),
          ),
      ]),
      ),
    );
  }
}

Widget _cap(Pal p, String t) => Padding(padding: const EdgeInsets.fromLTRB(4, 22, 0, 9), child: Text(t, style: ts(11.5, p.soft, w: FontWeight.w700)));

void askDelete(BuildContext context, App app, Unit u) => notice(context,
    icon: 'trash',
    title: u.grp ? tr('분할 파일 {n}개를 삭제하시겠습니까?', {'n': u.kids.length}) : app.t('delete_confirm'),
    text: tr('되돌릴 수 없습니다.'),
    path: u.name,
    ok: app.t('button_delete'),
    danger: true,
    onOk: () => app.remove(u));

/// 다운로드 상세 정보 창입니다.
void detail(BuildContext context, App app, Unit u) {
  final p = app.pal, i = u.head, fail = u.st == 'fail';
  final none = app.t('detail_not_available');
  final pack = u.pack, place = (pack ?? i).place, x = unpackAction(context, app, u);
  final saved = app.local && u.st == 'done' && place.isNotEmpty, out = pack?.ex == 'done';
  Widget kv(String k, String v, {Color? c, String? copy}) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 6),
        child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
          SizedBox(width: 92, child: Text(k, style: ts(11.5, p.soft, h: 1.5))),
          Expanded(child: SelectableText(v.isEmpty ? none : v, style: ts(12, c ?? p.ink, num: true, h: 1.5))),
          if (copy != null && v.isNotEmpty)
            Padding(
              padding: const EdgeInsets.only(left: 6),
              child: Round('note', pal: p, size: 24, label: app.t(copy), onTap: () {
                copyText(v);
                app.say(app.t('copy_success'), 'ok', false);
              }),
            ),
        ]),
      );
  sheet(context, app, title: app.t('detail_modal_title'), body: (c, setS) {
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      kv(app.t('detail_file_name'), u.name, copy: 'copy_filename'),
      kv(app.t('detail_status'), '${tr(stLabel[u.st]!)}${u.note.isEmpty || fail ? '' : ' · ${u.note}'}', c: stColor(u.st, p)),
      kv(app.t('detail_total_size'), u.grp ? u.size : (i.total > 0 ? '${fmtSize(i.got)} / ${fmtSize(i.total)}' : i.size)),
      kv(app.t('detail_download_url'), i.origin.isEmpty ? i.url : i.origin, copy: 'copy_url'),
      kv(app.t('detail_parsed_link'), i.origin.isEmpty || i.origin == i.url ? '' : i.url, copy: 'copy_url'),
      kv(app.t('detail_download_path'), i.path, copy: 'copy_path'),
      if (pack != null && pack.ex.isNotEmpty) kv(tr('압축 풀기'), pack.ex == 'failed' ? pack.exWhy : pack.exText, c: pack.ex == 'failed' ? stColor('fail', p) : null),
      if (out) kv(tr('푼 위치'), pack!.exPath, copy: 'copy_path'),
      kv(app.t('detail_requested_at'), i.asked.replaceFirst('T', ' ').split('.').first),
      kv(app.t('detail_finished_at'), i.ended.replaceFirst('T', ' ').split('.').first),
      if (i.tries > 0) kv(tr('시도 횟수'), '${i.tries}'),
      kv(app.t('detail_error_message'), fail ? i.note : app.t('detail_no_error'), c: fail ? stColor('fail', p) : null, copy: fail ? 'copy_error' : null),
      if (fail && i.action.isNotEmpty) kv(app.t('detail_error_action'), i.action),
      if (fail && i.kind.isNotEmpty) kv(app.t('audit_modal_kinds_label'), app.t('kind_${i.kind}')),
      if (i.retryAt.isNotEmpty) kv(tr('자동 재시도'), i.retryAt.replaceFirst('T', ' ').split('.').first),
      if (i.host == '1fichier' && i.st == 'wait') Padding(padding: const EdgeInsets.only(top: 6), child: Text(app.t('detail_fichier_queue_note'), style: ts(11.5, p.soft, h: 1.5))),
      const SizedBox(height: 10),
      Wrap(spacing: 6, runSpacing: 6, children: [
        Btn(app.t('proxy_copy_address'), pal: p, icon: 'link', onTap: () {
          copyText(i.origin.isEmpty ? i.url : i.origin);
          app.say(app.t('copy_success'), 'ok', false);
        }),
        if (u.st != 'done')
          Btn(tr(u.route == 'proxy' ? '로컬 모드로 전환' : '프록시 모드로 전환'), pal: p, icon: u.route == 'proxy' ? 'save' : 'net', onTap: () {
            app.toggleRoute(u);
            Navigator.pop(c);
          }),
        if (saved && (out || !u.grp)) Btn(tr(out ? '푼 것 열기' : '파일 열기'), pal: p, icon: 'view', onTap: () => app.tell(openFile(place))),
        if (saved) Btn(tr('폴더 열기'), pal: p, icon: 'folder', onTap: () => app.tell(reveal(place))),
        if (x != null)
          Btn(x.$2, pal: p, icon: x.$1, onTap: () {
            Navigator.pop(c);
            x.$3();
          }),
        if (!u.grp)
          Btn(tr('이 링크 검수'), pal: p, icon: 'find', onTap: () {
            app.probe(i);
            Navigator.pop(c);
          }),
        Btn(app.t('action_delete'), pal: p, icon: 'trash', onTap: () {
          Navigator.pop(c);
          askDelete(context, app, u);
        }),
        if (i.retryAt.isNotEmpty)
          Btn(app.t('action_cancel_retry'), pal: p, icon: 'stop', onTap: () {
            Navigator.pop(c);
            app.run(() async {
              await app.call('POST', '/api/downloads/stop/${i.id}');
              await app.loadLists();
            }, ok: tr('자동 재시도를 취소했습니다.'));
          }),
        if (fail)
          Btn(tr('비밀번호 넣고 재시도'), pal: p, icon: 'key', onTap: () => sheet(c, app, title: app.t('password_modal_title'), width: 340, body: (c3, _) {
                var v = '';
                return Row(children: [
                  Expanded(child: field(p, app.t('password_placeholder'), hide: true, on: (t) => v = t)),
                  const SizedBox(width: 6),
                  Btn(app.t('action_retry'), pal: p, onTap: () {
                    Navigator.pop(c3);
                    Navigator.pop(c);
                    for (final k in u.all.where((k) => k.st == 'fail')) {
                      app.actItem(k, password: v.trim());
                    }
                  }),
                ]);
              })),
      ]),
    ]);
  });
}

const _kinds = ['dead', 'auth_required', 'rate_limited', 'daily_quota', 'slot_busy', 'browser_parse', 'cloudflare', 'proxy_blocked', 'blocked', 'transient', 'unknown'];

/// 전체 링크 검수 창입니다. 고른 줄이 있으면 그 줄만 검수합니다.
void auditSheet(BuildContext context, App app, {List<int>? ids}) {
  final p = app.pal;
  final kinds = <String>{}, sts = <String>{};
  final today = DateTime.now().toIso8601String().substring(0, 10);
  var per = 0, limit = 0, a = '${today.substring(0, 8)}01', b = today;
  const pers = ['전체 기간', '오늘', '7일', '30일', '기간 지정'], days = [0, 1, 7, 30];
  bool day(String s) => s.length == 10 && DateTime.tryParse(s) != null;
  String from() => per == 0 ? '' : per == 4 ? a : DateTime.now().subtract(Duration(days: days[per] - 1)).toIso8601String().substring(0, 10);
  String to() => per == 4 ? b : '';
  const stNames = {'failed': '실패', 'stopped': '정지됨', 'pending': '대기중', 'done': '완료'};
  Map<String, dynamic> body() => ids != null
      ? {'ids': ids}
      : {
          if (sts.isNotEmpty) 'status_filter': sts.toList(),
          if (kinds.isNotEmpty) 'failure_kinds': kinds.toList(),
          if (from().isNotEmpty) 'since': '${from()}T00:00:00',
          if (to().isNotEmpty) 'until': '${to()}T23:59:59',
          if (limit > 0) 'limit': limit,
        };
  int count() {
    if (ids != null) return ids.length;
    final want = sts.isEmpty ? {'failed', 'stopped'} : sts;
    final since = from(), until = to();
    final n = app.items.where((i) => want.contains(i.raw) && (kinds.isEmpty || kinds.contains(i.kind)) && (since.isEmpty || i.asked.compareTo(since) >= 0) && (until.isEmpty || i.asked.compareTo('${until}T23:59:59') <= 0)).length;
    return limit > 0 ? min(n, limit) : n;
  }

  sheet(context, app, title: ids == null ? app.t('audit_modal_title') : app.t('bulk_action_audit'), width: 480, body: (c, setS) {
    Widget cap(String t) => _cap(p, t);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      if (ids == null) ...[
        cap(app.t('audit_modal_kinds_label')),
        Wrap(spacing: 2, runSpacing: 2, children: [
          TabChip(app.t('audit_modal_kinds_all'), pal: p, on: kinds.isEmpty, onTap: () => setS(kinds.clear)),
          for (final k in _kinds) TabChip(app.t('kind_$k'), pal: p, on: kinds.contains(k), onTap: () => setS(() => kinds.contains(k) ? kinds.remove(k) : kinds.add(k))),
        ]),
        cap(app.t('audit_modal_statuses_label')),
        Wrap(spacing: 2, runSpacing: 2, children: [
          TabChip(app.t('audit_modal_statuses_all'), pal: p, on: sts.isEmpty, onTap: () => setS(sts.clear)),
          for (final e in stNames.entries) TabChip(tr(e.value), pal: p, on: sts.contains(e.key), onTap: () => setS(() => sts.contains(e.key) ? sts.remove(e.key) : sts.add(e.key))),
        ]),
        cap(app.t('audit_modal_period_label')),
        Wrap(spacing: 2, runSpacing: 2, children: [for (var k = 0; k < pers.length; k++) TabChip(tr(pers[k]), pal: p, on: per == k, onTap: () => setS(() => per = k))]),
        if (per == 4)
          Padding(
            padding: const EdgeInsets.only(top: 8),
            child: Row(children: [
              Expanded(child: field(p, app.t('history_period_start'), init: a, on: (t) => setS(() => a = t.trim()))),
              Padding(padding: const EdgeInsets.symmetric(horizontal: 6), child: Text('~', style: ts(13, p.soft))),
              Expanded(child: field(p, app.t('history_period_end'), init: b, on: (t) => setS(() => b = t.trim()))),
            ]),
          ),
        cap(app.t('audit_modal_limit_label')),
        field(p, app.t('audit_modal_limit_placeholder'), on: (t) => setS(() => limit = int.tryParse(t) ?? 0)),
      ],
      const SizedBox(height: 12),
      Row(children: [
        Expanded(child: Text(app.t('audit_modal_estimate', {'count': count()}), style: ts(12.5, p.ink, w: FontWeight.w700, num: true))),
        Press(
          onTap: () {
            if (per == 4 && !(day(a) && day(b))) return app.say(tr('날짜를 2026-12-31 형식으로 입력하세요.'), 'fail', false);
            Navigator.pop(c);
            app.audit(body());
            if (ids != null) {
              app.set(() {
                app.selMode = false;
                app.sel.clear();
              });
            }
          },
          child: Container(
            height: 36,
            padding: const EdgeInsets.symmetric(horizontal: 13),
            alignment: Alignment.center,
            decoration: BoxDecoration(color: hit, borderRadius: BorderRadius.circular(9)),
            child: Text(app.t('audit_modal_start'), style: ts(12.5, deep, w: FontWeight.w700)),
          ),
        ),
      ]),
    ]);
  });
}

/// 대시보드입니다. 다운로드 통계, 추이, 상태 분포, 시스템 상태를 봅니다.
class DashPage extends StatelessWidget {
  const DashPage({super.key, required this.app});
  final App app;

  @override
  Widget build(BuildContext context) {
    final p = app.pal, mob = isMob(context), s = app.stats;
    const pers = [('today', '오늘'), ('7d', '7일'), ('30d', '30일'), ('all', '전체'), ('custom', '기간')];
    num n(String k) => (s[k] as num?) ?? 0;
    final total = n('total').toInt();
    final by = (s['by_status'] as Map?) ?? {};
    num b(String k) => (by[k] as num?) ?? 0;
    final stats = [
      (app.t('dashboard_total_downloads'), '$total', 'down'),
      (app.t('dashboard_success_rate'), '${n('success_rate').toStringAsFixed(1)}%', 'check'),
      (app.t('dashboard_total_data'), n('total_bytes') > 0 ? fmtSize(n('total_bytes')) : '0', 'save'),
      (app.t('dashboard_proxy_downloads'), '${n('proxy_count')}', 'net'),
      (app.t('dashboard_local_downloads'), '${n('local_count')}', 'folder'),
    ];
    final trendRows = [for (final r in (s['daily_trend'] as List?) ?? const []) r as Map];
    final mx = trendRows.fold<num>(1, (a, r) => max(a, (r['count'] as num?) ?? 0));
    final parts = [
      (app.t('dashboard_status_done'), b('done'), p.good),
      (app.t('dashboard_status_failed'), b('failed'), bad),
      (app.t('dashboard_status_stopped'), b('stopped'), p.soft),
      (app.t('dashboard_status_downloading'), b('downloading') + b('parsing') + b('proxying') + b('waiting') + b('pending'), hit),
    ];
    Widget tile(int i) => Box(
          pal: p,
          radius: 12,
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 16),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [
              Ico(stats[i].$3, size: 14, color: p.soft),
              const SizedBox(width: 7),
              Expanded(child: FittedBox(fit: BoxFit.scaleDown, alignment: Alignment.centerLeft, child: Text(stats[i].$1, style: ts(12, p.soft)))),
            ]),
            const SizedBox(height: 4),
            Text(stats[i].$2, style: ts(mob ? 17 : 20, p.ink, w: FontWeight.w700, num: true, h: 1.25)),
          ]),
        );
    Widget card(String title, Widget child) => Box(
          pal: p,
          radius: 14,
          padding: const EdgeInsets.fromLTRB(18, 16, 18, 16),
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [Text(title, style: ts(12, p.soft, w: FontWeight.w700)), const SizedBox(height: 8), child]),
        );
    Widget empty(String icon) => Blank(icon, app.t('dashboard_no_data'), pal: p, small: true, hint: tr('위에서 다른 기간을 골라 보세요.'));
    final trend = card(
      app.t('dashboard_trend_title'),
      trendRows.isEmpty
          ? empty('wave')
          : Column(children: [
              SizedBox(
                height: mob ? 90 : 150,
                child: Row(crossAxisAlignment: CrossAxisAlignment.end, mainAxisAlignment: MainAxisAlignment.center, children: [
                  for (final r in trendRows)
                    Expanded(
                      child: Container(
                        alignment: Alignment.bottomCenter,
                        constraints: const BoxConstraints(maxWidth: 44),
                        padding: EdgeInsets.symmetric(horizontal: trendRows.length > 14 ? 1 : 3),
                        child: Tooltip(
                          message: '${r['date']} · ${r['count']} · ${fmtSize((r['bytes'] as num?) ?? 0)}',
                          child: FractionallySizedBox(
                            heightFactor: max(.03, ((r['count'] as num?) ?? 0) / mx),
                            alignment: Alignment.bottomCenter,
                            child: Container(decoration: BoxDecoration(color: r == trendRows.last ? hit : p.up, borderRadius: BorderRadius.circular(4))),
                          ),
                        ),
                      ),
                    ),
                ]),
              ),
              const SizedBox(height: 4),
              Row(mainAxisAlignment: MainAxisAlignment.spaceBetween, children: [
                Text('${trendRows.first['date']}'.substring(5), style: ts(10.5, p.soft, num: true)),
                Text('${trendRows.last['date']}'.substring(5), style: ts(10.5, p.soft, num: true)),
              ]),
            ]),
    );
    final donut = card(
      app.t('dashboard_status_distribution'),
      total == 0
          ? empty('todo')
          : Row(children: [
              SizedBox(
                width: mob ? 84 : 110,
                height: mob ? 84 : 110,
                child: CustomPaint(
                  painter: _Donut([for (final e in parts) (e.$2 / total, e.$3)], p.up),
                  child: Center(child: Text('$total', style: ts(mob ? 15 : 18, p.ink, w: FontWeight.w700, num: true))),
                ),
              ),
              const SizedBox(width: 16),
              Expanded(
                child: Column(children: [
                  for (final e in parts)
                    Padding(
                      padding: const EdgeInsets.symmetric(vertical: 3),
                      child: Row(children: [
                        Container(width: 8, height: 8, decoration: BoxDecoration(color: e.$3, shape: BoxShape.circle)),
                        const SizedBox(width: 8),
                        Expanded(child: Text(e.$1, style: ts(12, p.ink))),
                        Text('${e.$2}', style: ts(12, p.ink, w: FontWeight.w700, num: true)),
                        SizedBox(width: 40, child: Text('${(e.$2 / total * 100).round()}%', textAlign: TextAlign.right, style: ts(11.5, p.soft, num: true))),
                      ]),
                    ),
                ]),
              ),
            ]),
    );
    Map<String, dynamic> m(String k) => (app.sys[k] as Map?)?.cast<String, dynamic>() ?? {};
    num v(Map<String, dynamic> j, String k) => (j[k] as num?) ?? 0;
    final cpu = m('cpu'), mem = m('memory'), disk = m('disk'), proc = m('process');
    final sys = [
      ('CPU', v(cpu, 'percent') / 100, '${v(cpu, 'percent').round()}% · ${tr('부하')} ${v(cpu, 'load_avg_1')}'),
      (tr('메모리'), v(mem, 'percent') / 100, '${fmtSize(v(mem, 'used'))} / ${fmtSize(v(mem, 'total'))}'),
      (tr('저장 공간'), v(disk, 'percent') / 100, '${fmtSize(v(disk, 'free'))} ${tr('여유')}'),
    ];
    final system = card(
      tr('시스템'),
      Column(children: [
        for (final e in sys)
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 8),
            child: Row(children: [
              SizedBox(width: 62, child: Text(e.$1, style: ts(12, p.ink))),
              Expanded(
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(4),
                  child: SizedBox(height: 5, child: Stack(children: [Positioned.fill(child: ColoredBox(color: p.up)), FractionallySizedBox(widthFactor: e.$2.clamp(0.0, 1.0).toDouble(), child: const ColoredBox(color: hit, child: SizedBox.expand()))])),
                ),
              ),
              SizedBox(width: mob ? 120 : 150, child: Text(e.$3, textAlign: TextAlign.right, style: ts(11.5, p.soft, num: true))),
            ]),
          ),
        Padding(
          padding: const EdgeInsets.only(top: 4),
          child: Row(children: [
            Expanded(child: Text(app.t('sys_network'), style: ts(12, p.ink))),
            Text('↓ ${fmtSize(app.net.down.round())}/s · ↑ ${fmtSize(app.net.up.round())}/s', style: ts(11.5, p.soft, num: true)),
          ]),
        ),
        Padding(
          padding: const EdgeInsets.only(top: 12),
          child: Row(children: [
            Expanded(child: Text(tr('앱 사용량'), maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(12, p.ink))),
            Text('CPU ${v(proc, 'cpu_percent')}% · ${tr('메모리')} ${fmtSize(v(proc, 'rss'))} · ${tr('가동 {n}시간', {'n': (v(app.sys, 'uptime') / 3600).floor()})}', style: ts(11.5, p.soft, num: true)),
          ]),
        ),
      ]),
    );
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      _Head(app.t('dashboard_title'), app: app, trailing: [
        for (final e in pers)
          Padding(
            padding: const EdgeInsets.only(right: 2),
            child: TabChip(tr(e.$2), pal: p, on: app.period == e.$1, onTap: () {
              app.period = e.$1;
              if (e.$1 == 'custom') {
                final now = DateTime.now().toIso8601String().substring(0, 10);
                if (app.from.isEmpty) app.from = '${now.substring(0, 8)}01';
                if (app.to.isEmpty) app.to = now;
              }
              app.loadStats();
            }),
          ),
        if (app.period == 'custom') ...[
          const SizedBox(width: 6),
          field(p, app.t('history_period_start'), init: app.from, width: 104, on: (t) => app.from = t),
          const SizedBox(width: 4),
          field(p, app.t('history_period_end'), init: app.to, width: 104, on: (t) => app.to = t),
          const SizedBox(width: 4),
          Btn(app.t('history_period_apply'), pal: p, onTap: app.loadStats),
        ],
      ]),
      Expanded(
        child: SingleChildScrollView(
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            LayoutBuilder(builder: (c, box) {
              final k = mob ? 2 : 5, w = (box.maxWidth - 12 * (k - 1)) / k;
              return Wrap(spacing: 12, runSpacing: 12, children: [for (var i = 0; i < stats.length; i++) SizedBox(width: mob && i == 4 ? box.maxWidth : w, child: tile(i))]);
            }),
            const SizedBox(height: 14),
            if (mob) ...[trend, const SizedBox(height: 12), donut, const SizedBox(height: 12), system] else ...[
              Row(crossAxisAlignment: CrossAxisAlignment.start, children: [Expanded(flex: 3, child: Column(children: [trend, const SizedBox(height: 14), system])), const SizedBox(width: 14), Expanded(flex: 2, child: donut)]),
            ],
          ]),
        ),
      ),
    ]);
  }
}

class _Donut extends CustomPainter {
  _Donut(this.parts, this.back);
  final List<(double, Color)> parts;
  final Color back;

  @override
  void paint(Canvas canvas, Size size) {
    final r = Rect.fromLTWH(7, 7, size.width - 14, size.height - 14);
    final pen = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = 12;
    canvas.drawArc(r, 0, pi * 2, false, pen..color = back);
    var a = -pi / 2;
    for (final e in parts) {
      canvas.drawArc(r, a, pi * 2 * e.$1, false, pen..color = e.$2);
      a += pi * 2 * e.$1;
    }
  }

  @override
  bool shouldRepaint(_Donut old) => true;
}

/// 프록시 관리 화면입니다.
class ProxyPage extends StatefulWidget {
  const ProxyPage({super.key, required this.app});
  final App app;

  @override
  State<ProxyPage> createState() => _ProxyPageState();
}

class _ProxyPageState extends State<ProxyPage> {
  final c = TextEditingController(), d = TextEditingController();

  @override
  void dispose() {
    c.dispose();
    d.dispose();
    super.dispose();
  }

  void _add() {
    widget.app.addProxy(c.text, d.text);
    c.clear();
    d.clear();
  }

  @override
  Widget build(BuildContext context) {
    final app = widget.app, p = app.pal, mob = isMob(context);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      _Head(app.t('proxy_management'), app: app, trailing: [
        Padding(padding: const EdgeInsets.only(right: 10), child: Text('${app.t('total_proxies', {'count': app.proxies.length})} · ${tr('사용 가능')} ${app.px['available_proxies'] ?? 0}/${app.px['total_proxies'] ?? 0}', style: ts(12, p.soft, num: true))),
        Btn(app.t('proxy_refresh'), pal: p, icon: 'retry', onTap: () => app.run(app.loadProxy, ok: tr('프록시 상태를 새로 받았습니다.'))),
        const SizedBox(width: 4),
        Btn(tr('실패 기록 초기화'), pal: p, icon: 'trash', onTap: () => notice(context, icon: 'retry', title: tr('프록시 실패 기록을 초기화하시겠습니까?'), text: tr('실패로 표시된 프록시를 다시 시도 대상에 넣습니다. 등록한 프록시는 지워지지 않습니다.'), ok: tr('초기화'), onOk: app.resetProxies)),
      ]),
      Row(children: [
        Expanded(flex: 3, child: field(p, app.t('proxy_address_placeholder'), c: c, done: (_) => _add())),
        const SizedBox(width: 4),
        Expanded(flex: 2, child: field(p, app.t('proxy_add_description'), c: d, done: (_) => _add())),
        const SizedBox(width: 4),
        Press(
          label: tr('프록시 추가'),
          onTap: _add,
          child: Container(
            height: 36,
            padding: const EdgeInsets.symmetric(horizontal: 12),
            alignment: Alignment.center,
            decoration: BoxDecoration(color: hit, borderRadius: BorderRadius.circular(9)),
            child: Text(app.t('proxy_add_button'), style: ts(12.5, deep, w: FontWeight.w700)),
          ),
        ),
      ]),
      const SizedBox(height: 14),
      Expanded(
        child: app.proxies.isEmpty
            ? Box(
                pal: p,
                radius: 14,
                child: Blank('net', app.t('proxy_empty_message'), pal: p, hint: app.t('proxy_empty_description')),
              )
            : SingleChildScrollView(
                child: _Rows(pal: p, children: [
                  for (final x in app.proxies)
                    Container(
                      color: p.card,
                      height: mob ? 58 : 56,
                      padding: EdgeInsets.only(left: mob ? 14 : 18, right: mob ? 10 : 12),
                      child: Row(children: [
                        Ico('net', size: 14, color: x.on ? p.ink : p.soft),
                        const SizedBox(width: 10),
                        Expanded(
                          child: mob
                              ? Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.start, children: [
                                  Text(x.addr, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(12.5, p.ink, w: FontWeight.w700, num: true, h: 1.25)),
                                  Text('${app.t(x.type)} · ${x.date}${x.desc.isEmpty ? '' : ' · ${x.desc}'}', maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(10.5, p.soft, h: 1.3)),
                                ])
                              : Row(children: [
                                  Flexible(child: Text(x.addr, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(13, p.ink, w: FontWeight.w700, num: true))),
                                  const SizedBox(width: 10),
                                  Flexible(child: Text(x.desc, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(11.5, p.soft))),
                                ]),
                        ),
                        if (!mob) ...[
                          SizedBox(width: 50, child: Text(app.t(x.type), style: ts(11.5, p.soft))),
                          SizedBox(width: 90, child: Text(x.date, style: ts(11.5, p.soft, num: true))),
                        ],
                        SizedBox(width: 48, child: Text(app.t(x.on ? 'proxy_status_active' : 'proxy_status_inactive'), textAlign: TextAlign.right, style: ts(11.5, stColor(x.on ? 'done' : 'stop', p), w: FontWeight.w700))),
                        const SizedBox(width: 8),
                        Toggle(pal: p, on: x.on, label: app.t(x.on ? 'proxy_toggle_inactive' : 'proxy_toggle_active'), onTap: () => app.toggleProxy(x)),
                        const SizedBox(width: 6),
                        Round('link', pal: p, size: 32, label: app.t('proxy_copy_address'), onTap: () {
                          copyText(x.addr);
                          app.say(app.t('copy_success'), 'ok', false);
                        }),
                        const SizedBox(width: 4),
                        Round('trash', pal: p, size: 32, label: app.t('proxy_delete'), onTap: () => notice(context, icon: 'trash', title: tr('이 프록시를 삭제하시겠습니까?'), text: tr('되돌릴 수 없습니다.'), path: x.addr, ok: app.t('button_delete'), danger: true, onOk: () => app.delProxy(x))),
                      ]),
                    ),
                ]),
              ),
      ),
    ]);
  }
}

const _routes = ['manual', 'auto', 'balance', 'direct', 'vpn'];

/// 설정 화면입니다. 값은 서버의 /api/settings 와 같습니다.
class SetPage extends StatelessWidget {
  const SetPage({super.key, required this.app, required this.desk});
  final App app;
  final Desk desk;

  void _qr(BuildContext context) => app.run(() async {
        final j = await app.call('POST', '/api/terabox/qr/start');
        if (j['success'] != true) throw ApiError('${j['message']}');
        final handle = j['handle'], png = base64Decode('${j['png_base64']}');
        if (!context.mounted) return;
        Timer? timer;
        var scanned = false;
        await sheet(context, app, title: app.t('terabox_method_qr'), width: 320, body: (c, setS) {
          timer ??= Timer.periodic(const Duration(milliseconds: 2500), (t) => app.run(() async {
                final r = await app.call('POST', '/api/terabox/qr/poll', {'handle': handle});
                if (r['success'] != true) {
                  t.cancel();
                  throw ApiError('${r['message']}');
                }
                if (r['status'] == 'waiting_confirm' && c.mounted) setS(() => scanned = true);
                if (r['status'] == 'done') {
                  t.cancel();
                  if (r['ndus'] != null) app.cfg['terabox_ndus'] = r['ndus'];
                  if (c.mounted) Navigator.pop(c);
                  app.say(app.t('terabox_qr_done'), 'ok');
                }
              }));
          return Column(children: [
            ClipRRect(borderRadius: BorderRadius.circular(10), child: Image.memory(png, width: 190, height: 190)),
            const SizedBox(height: 10),
            Text(app.t(scanned ? 'terabox_qr_confirm' : 'terabox_qr_waiting'), textAlign: TextAlign.center, style: ts(12.5, scanned ? app.pal.good : app.pal.ink, w: FontWeight.w700, h: 1.5)),
            const SizedBox(height: 10),
            for (final (n, k) in const [(1, 'terabox_qr_step_scan'), (2, 'terabox_qr_step_approve')])
              Padding(
                padding: const EdgeInsets.only(top: 4),
                child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                  SizedBox(width: 18, child: Text('$n', style: ts(12, app.pal.ink, w: FontWeight.w700, h: 1.5))),
                  Expanded(child: Text(app.t(k), style: ts(12, app.pal.soft, h: 1.5))),
                ]),
              ),
          ]);
        });
        timer?.cancel();
      });

  @override
  Widget build(BuildContext context) {
    final p = app.pal, mob = isMob(context), cfg = app.cfg;
    final fw = mob ? 150.0 : 240.0;
    String s(String k) => '${cfg[k] ?? ''}';
    int n(String k, int d) => (cfg[k] as num?)?.toInt() ?? d;
    Widget row(String icon, String label, List<Widget> right, {String? sub}) => Container(
          color: p.card,
          constraints: BoxConstraints(minHeight: mob ? 54 : 56),
          padding: EdgeInsets.symmetric(horizontal: mob ? 14 : 18, vertical: 9),
          child: Row(children: [
            Ico(icon, size: 15, color: p.ink),
            const SizedBox(width: 10),
            Expanded(
              child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                Text(label, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(13.5, p.ink, w: FontWeight.w700)),
                if (sub != null) Text(sub, style: ts(11.5, p.soft, h: 1.45)),
              ]),
            ),
            const SizedBox(width: 8),
            ...right,
          ]),
        );
    Widget block(String icon, String label, String? sub, List<Widget> kids) => Container(
          color: p.card,
          width: double.infinity,
          padding: EdgeInsets.fromLTRB(mob ? 14 : 18, 14, mob ? 14 : 18, 16),
          child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Row(children: [Ico(icon, size: 15, color: p.ink), const SizedBox(width: 10), Text(label, style: ts(13.5, p.ink, w: FontWeight.w700))]),
            Padding(padding: const EdgeInsets.only(left: 25, top: 1, bottom: 7), child: Text(sub ?? '', style: ts(sub == null ? 2 : 11.5, p.soft, h: 1.45))),
            Padding(padding: const EdgeInsets.only(left: 25), child: Wrap(spacing: 8, runSpacing: 8, crossAxisAlignment: WrapCrossAlignment.center, children: kids)),
          ]),
        );
    Widget val(String t) => Padding(padding: const EdgeInsets.only(right: 6), child: Text(t, style: ts(12, p.soft, num: true)));
    Widget sw(String key, String label, [String? sub]) => row('bell', label, sub: sub, [
          Toggle(pal: p, on: cfg[key] == true, label: label, onTap: () => app.set(() => cfg[key] = cfg[key] != true)),
        ]);
    Widget check(String icon, String key, String label, String sub) => row(icon, label, sub: sub, [
          Toggle(pal: p, on: cfg[key] == true, label: label, onTap: () => app.set(() => cfg[key] = cfg[key] != true)),
        ]);
    Widget words(double w) => field(p, 'password1, password2', init: s('archive_passwords').split('\n').where((x) => x.isNotEmpty).join(', '), width: w, on: (t) => cfg['archive_passwords'] = t.split(',').map((x) => x.trim()).where((x) => x.isNotEmpty).join('\n'));
    Widget opt(String icon, String key, String label, String sub) => row(icon, label, sub: sub, [
          Toggle(pal: p, on: desk.flag(key), label: label, onTap: () => desk.setFlag(key, !desk.flag(key))),
        ]);
    Widget slide(String key, int mx, int d) => SizedBox(
          width: mob ? 110 : 180,
          child: SliderTheme(
            data: SliderThemeData(trackHeight: 4, activeTrackColor: hit, inactiveTrackColor: p.up, thumbColor: hit, overlayShape: SliderComponentShape.noOverlay, thumbShape: const RoundSliderThumbShape(enabledThumbRadius: 6)),
            child: Slider(value: n(key, d).clamp(1, mx).toDouble(), min: 1, max: mx.toDouble(), divisions: mx - 1, onChanged: (x) => app.set(() => cfg[key] = x.round())),
          ),
        );
    Widget pick(String cur, List<String> opts, ValueChanged<int> on) => menu(p, cur, opts, on, back: p.up, maxWidth: mob ? 170 : 420);
    List<Widget> path(BuildContext context) => [
                field(p, '/downloads', init: s('download_path'), width: mob ? 170 : fw, on: (t) => cfg['download_path'] = t),
                const SizedBox(width: 4),
                Btn(app.t('folder_select'), pal: p, onTap: () => app.run(() async {
                      if (app.local) {
                        final dir = await pickFolder();
                        if (dir != null) app.set(() => cfg['download_path'] = dir);
                        return;
                      }
                      final j = await app.call('POST', '/api/select_folder');
                      if (j is Map && j['path'] != null) {
                        cfg['download_path'] = j['path'];
                        app.set(() {});
                      } else {
                        throw ApiError(app.t('folder_select_docker_unsupported'));
                      }
                    })),
                const SizedBox(width: 4),
                Round('retry', pal: p, size: 32, label: app.t('reset_to_default_tooltip'), onTap: () => app.run(() async {
                      final j = await app.call('GET', '/api/default_download_path');
                      cfg['download_path'] = j['default_download_path'] ?? j['path'];
                      app.set(() {});
                    }, ok: tr('기본 경로로 되돌렸습니다. 저장을 눌러야 적용됩니다.'))),
        ];
    final rt = _routes.contains(cfg['download_route']) ? '${cfg['download_route']}' : 'manual';
    final theme = Container(
      color: p.card,
      padding: EdgeInsets.symmetric(horizontal: mob ? 14 : 18, vertical: 15),
      child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
        Padding(padding: const EdgeInsets.only(top: 3), child: Ico('paint', size: 15, color: p.ink)),
        const SizedBox(width: 10),
        SizedBox(width: mob ? 86 : 150, child: Padding(padding: const EdgeInsets.only(top: 2), child: Text('${app.t('settings_theme')} · ${app.t('theme_${app.theme}')}', style: ts(13.5, p.ink, w: FontWeight.w700)))),
        Expanded(
          child: Wrap(alignment: WrapAlignment.end, spacing: 6, runSpacing: 6, children: [
            Press(
              label: app.t('theme_system'),
              onTap: () => app.set(() => app.theme = 'system'),
              child: Container(
                height: 22,
                padding: const EdgeInsets.symmetric(horizontal: 9),
                decoration: BoxDecoration(color: p.up, borderRadius: BorderRadius.circular(11), border: Border.all(color: app.theme == 'system' ? hit : p.up, width: 2)),
                child: Center(widthFactor: 1, child: Text(app.t('theme_system'), style: ts(11, p.ink, w: FontWeight.w700, h: 1))),
              ),
            ),
            for (var i = 0; i < pals.length; i++)
              Press(
                label: app.t('theme_${pals[i].key}'),
                onTap: () => app.set(() => app.theme = pals[i].key),
                child: AnimatedContainer(
                  duration: const Duration(milliseconds: 150),
                  width: 22,
                  height: 22,
                  decoration: BoxDecoration(color: pals[i].bg, shape: BoxShape.circle, border: Border.all(color: app.theme == pals[i].key ? hit : p.up, width: app.theme == pals[i].key ? 2.5 : 1.5)),
                  alignment: Alignment.center,
                  child: Container(width: 8, height: 8, decoration: BoxDecoration(color: pals[i].card, shape: BoxShape.circle)),
                ),
              ),
          ]),
        ),
      ]),
    );
    final key = ValueKey(cfg.isEmpty);
    return Column(key: key, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      _Head(app.t('settings_title'), app: app, trailing: [Btn(app.t('button_save'), pal: p, icon: 'check', onTap: app.saveCfg)]),
      Expanded(
        child: SingleChildScrollView(
          child: Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
            _Rows(pal: p, children: [
              if (mob) block('folder', app.t('settings_download_path'), null, path(context)) else row('folder', app.t('settings_download_path'), path(context)),
              row('note', app.t('settings_language'), [
                pick(app.langs.firstWhere((l) => l.$1 == app.lang, orElse: () => ('', app.lang)).$2, [for (final l in app.langs) l.$2], (i) => app.run(() async {
                      cfg['language'] = app.langs[i].$1;
                      await app.loadLang(app.langs[i].$1);
                      app.set(() {});
                    })),
              ]),
              theme,
            ]),
            if (app.canUnpack) ...[
              _cap(p, tr('압축 풀기')),
              _Rows(pal: p, children: [
                check('todo', 'auto_extract', tr('다 받으면 압축 풀기'), tr('zip, rar, 7z 를 풉니다. 분할 압축은 모든 조각을 받은 뒤에 풉니다.')),
                if (mob)
                  block('key', tr('압축 비밀번호'), tr('여러 개는 쉼표로 나눠 적으세요. 차례로 넣어 봅니다.'), [words(double.infinity)])
                else
                  row('key', tr('압축 비밀번호'), sub: tr('여러 개는 쉼표로 나눠 적으세요. 차례로 넣어 봅니다.'), [words(fw)]),
                check('trash', 'delete_archives_after_extract', tr('푼 뒤 압축 파일 지우기'), tr('끝까지 풀린 압축만 지웁니다. 지운 파일은 되돌릴 수 없습니다.')),
              ]),
            ],
            if (desktop) ...[
              _cap(p, tr('이 컴퓨터')),
              _Rows(pal: p, children: [
                opt('link', 'clip', tr('복사한 링크 알아채기'), tr('지원하는 사이트의 주소를 복사하면 받을지 물어봅니다.')),
                opt('bell', 'notify', tr('시스템 알림'), tr('창이 가려져 있을 때 완료와 실패를 알립니다. 누르면 받은 폴더가 열립니다.')),
                opt('save', 'tray', tr('창을 닫아도 계속 받기'), tr('창을 닫으면 트레이에 남습니다. 끄려면 트레이 메뉴에서 끝내기를 누르세요.')),
                opt('home', 'autostart', tr('컴퓨터를 켤 때 시작'), tr('창을 띄우지 않고 트레이에서 시작합니다.')),
                if (app.local) opt('moon', 'awake', tr('받는 동안 절전 막기'), tr('다운로드가 끝나면 원래 절전 설정으로 돌아갑니다.')),
                if (app.local)
                  row('timer', tr('다 받으면'), sub: tr('이번 한 번만 적용됩니다. 하기 전에 60초를 셉니다.'), [
                    pick(tr(afters[app.after]!), [for (final v in afters.values) tr(v)], (i) => app.set(() => app.after = afters.keys.elementAt(i))),
                  ]),
              ]),
            ],
            _cap(p, app.t('concurrency_legend')),
            _Rows(pal: p, children: [
              row('down', app.t('max_concurrent_label'), sub: app.t('max_concurrent_hint'), [val('${n('max_concurrent_downloads', 3)}'), slide('max_concurrent_downloads', 20, 3)]),
              row('list', app.t('max_per_host_label'), sub: app.t('max_per_host_hint'), [val('${n('max_per_host_downloads', 1)}'), slide('max_per_host_downloads', 10, 1)]),
              if (cfg.containsKey('connections_per_file'))
                row('net', tr('파일당 연결 수'), sub: tr('큰 파일 하나를 여러 연결로 나눠 받습니다. 동시 접속을 막는 사이트에서는 알아서 하나만 씁니다.'), [val('${n('connections_per_file', 4)}'), slide('connections_per_file', 8, 4)]),
              if (app.hasLimit)
                row('wave', tr('속도 제한'), sub: tr('모든 다운로드를 합친 속도입니다. 고르면 바로 적용됩니다.'), [
                  pick(app.limitText(app.limit), [for (final n in speedLimits) app.limitText(n)], (i) => app.setLimit(speedLimits[i])),
                ]),
              row('net', app.t('download_route_label'), sub: '${app.t('download_route_hint')}${const ['vpn', 'auto', 'balance'].contains(rt) && !app.proxies.any((x) => x.on) ? '\n${app.t('download_route_needs_proxy')}' : ''}', [pick(app.t('download_route_$rt'), [for (final e in _routes) app.t('download_route_$e')], (i) => app.set(() => cfg['download_route'] = _routes[i]))]),
              row('link', app.t('flaresolverr_url_label'), sub: app.local ? tr('비워 두면 이 PC의 크롬이나 엣지로 Cloudflare 확인을 통과합니다.') : '${app.t('flaresolverr_url_hint')}${s('flaresolverr_url').isEmpty ? '\n${tr('지금 쓰는 주소')}: ${s('flaresolverr_url_effective')}' : ''}', [field(p, app.t('flaresolverr_url_placeholder'), init: s('flaresolverr_url'), width: fw, on: (t) => cfg['flaresolverr_url'] = t)]),
            ]),
            _cap(p, '${app.t('download_accounts_title')} · ${app.t('download_accounts_hint')}'),
            _Rows(pal: p, children: [
              block('user', '${app.t('fichier_account_title')} · ${app.t(s('fichier_email').isNotEmpty && s('fichier_password').isNotEmpty ? 'account_saved' : 'account_not_configured')}', '${app.t('fichier_account_sub')}\n${app.t('fichier_password_hint')}', [
                field(p, app.t('fichier_email_label'), init: s('fichier_email'), width: fw, on: (t) => cfg['fichier_email'] = t),
                field(p, app.t('fichier_password_label'), init: s('fichier_password'), width: fw, hide: true, on: (t) => cfg['fichier_password'] = t),
                Btn(app.t('fichier_test_login'), pal: p, onTap: () {
                  if (s('fichier_email').isEmpty || s('fichier_password').isEmpty) return app.say(app.t('fichier_test_empty'), 'fail', false);
                  app.say(app.t('fichier_test_loading'), 'busy');
                  app.run(() async {
                    final j = await app.call('POST', '/api/fichier/test-login', {'email': s('fichier_email'), 'password': s('fichier_password')});
                    app.say('${j['message'] ?? tr(j['success'] == true ? '로그인 성공' : '로그인 실패')}', j['success'] == true ? 'ok' : 'fail', false);
                  });
                }),
                if (s('fichier_email').isNotEmpty)
                  Btn(app.t('fichier_delete'), pal: p, icon: 'trash', onTap: () {
                    cfg['fichier_email'] = '';
                    cfg['fichier_password'] = '';
                    app.say(app.t('fichier_clear_toast'), 'info', false);
                  }),
                Btn(app.t('fichier_create_account'), pal: p, onTap: () => app.tell(openUrl('https://1fichier.com/register.pl'))),
              ]),
              block('user', '${app.t('terabox_account_title')} · ${app.t(s('terabox_ndus').isNotEmpty ? 'account_saved' : 'account_not_configured')}', '${app.t('terabox_account_sub')}\n${app.t('terabox_cookie_intro')}', [
                Btn(app.t('terabox_qr_button'), pal: p, icon: 'view', onTap: () => _qr(context)),
                field(p, app.t('terabox_ndus_label'), init: s('terabox_ndus'), width: fw, hide: true, on: (t) => cfg['terabox_ndus'] = t),
              ]),
            ]),
            _cap(p, '${app.t('telegram_settings')} · ${app.t('telegram_description')}'),
            _Rows(pal: p, children: [
              block('bell', app.t('telegram_notifications'), '${app.t('telegram_bot_token_hint')} ${app.t('telegram_chat_id_hint')}', [
                field(p, app.t('telegram_bot_token'), init: s('telegram_bot_token'), width: fw, hide: true, on: (t) => cfg['telegram_bot_token'] = t),
                field(p, app.t('telegram_chat_id'), init: s('telegram_chat_id'), width: mob ? 150 : 160, on: (t) => cfg['telegram_chat_id'] = t),
                Btn(app.t('telegram_test_notification'), pal: p, onTap: () {
                  if (s('telegram_bot_token').isEmpty || s('telegram_chat_id').isEmpty) return app.say(app.t('telegram_test_missing_config'), 'fail', false);
                  app.run(() => app.call('POST', '/api/telegram/test', {'bot_token': s('telegram_bot_token'), 'chat_id': s('telegram_chat_id')}), ok: app.t('telegram_test_success'));
                }),
              ]),
              block('info', app.t('telegram_setup_guide'), [
                app.t('telegram_step1_title'),
                for (var k = 1; k <= 4; k++) '   · ${app.t('telegram_guide_step${k}_detail')}',
                app.t('telegram_step2_title'),
                for (var k = 5; k <= 6; k++) '   · ${app.t('telegram_guide_step${k}_detail')}',
                app.t('telegram_guide_group_note'),
              ].join('\n'), [
                Btn(app.t('telegram_botfather_link'), pal: p, icon: 'link', onTap: () => app.tell(openUrl('https://t.me/botfather'))),
                Btn(app.t('telegram_getid_bot'), pal: p, icon: 'link', onTap: () => app.tell(openUrl('https://t.me/userinfobot'))),
              ]),
              sw('telegram_notify_success', app.t('telegram_notify_success')),
              sw('telegram_notify_failure', app.t('telegram_notify_failure')),
              sw('telegram_notify_start', app.t('telegram_notify_start'), app.t('telegram_notify_start_description')),
              sw('telegram_notify_wait', app.t('telegram_notify_wait'), app.t('telegram_notify_wait_description')),
            ]),
            if (!app.local) ...[
            _cap(p, app.t('api_token_legend')),
            _Rows(pal: p, children: [
              row('key', app.t('api_token_label'), sub: app.t('api_token_hint'), [
                val(app.apiToken.length > 10 ? '${app.apiToken.substring(0, 6)}••••${app.apiToken.substring(app.apiToken.length - 4)}' : (app.apiToken.isEmpty ? tr('없음') : '••••')),
                Btn(app.t('api_token_copy'), pal: p, onTap: () {
                  copyText(app.apiToken);
                  app.say(app.t('api_token_copied'), 'ok', false);
                }),
                const SizedBox(width: 4),
                Btn(app.t('api_token_regenerate'), pal: p, onTap: () => notice(context, icon: 'key', title: app.t('api_token_regenerate'), text: app.t('api_token_regenerate_confirm'), ok: app.t('api_token_regenerate'), danger: true, onOk: () => app.run(() async {
                          app.apiToken = '${(await app.call('POST', '/api/settings/api-token/regenerate'))['api_token'] ?? ''}';
                          app.set(() {});
                        }, ok: app.t('api_token_regenerated')))),
              ]),
            ]),
            ],
            _cap(p, app.t('version_info')),
            _Rows(pal: p, children: [
              row('info', '${app.ver['current_version'] ?? '-'}', [
                Text(app.ver['update_available'] == true ? '${app.t('update_available')} · ${app.ver['latest_version']}' : app.t('latest_version'), style: ts(12, app.ver['update_available'] == true ? stColor('down', p) : p.good, w: FontWeight.w700)),
                const SizedBox(width: 10),
                if (desktop && app.ver['update_available'] == true) ...[
                  Btn(app.updating == null ? tr('업데이트') : tr('받는 중 {n}%', {'n': (app.updating! * 100).round()}), pal: p, icon: 'down', onTap: app.updating == null ? desk.update : null),
                  const SizedBox(width: 4),
                ],
                Btn('GitHub', pal: p, onTap: () => app.tell(openUrl('https://github.com/jshsakura/oc-proxy-downloader'))),
                const SizedBox(width: 4),
                Btn('Docker Hub', pal: p, onTap: () => app.tell(openUrl('https://hub.docker.com/r/jshsakura/oc-proxy-downloader'))),
              ]),
              if (installed)
                app.local
                    ? row('save', tr('이 PC에서 받는 중'), sub: tr('서버 없이 이 앱이 직접 받습니다.'), [Btn(tr('다른 서버에 연결'), pal: p, onTap: app.pickServer)])
                    : row('link', tr('서버 주소'), sub: app.base, [Btn(tr(hasEngine ? '이 PC에서 받기' : '서버 주소 바꾸기'), pal: p, onTap: app.useLocal)]),
              if (app.authOn && !app.local) row('user', '${app.t('logged_in_as')}: ${app.user}', [Btn(app.t('logout'), pal: p, onTap: () => notice(context, icon: 'user', title: app.t('logout_confirm_title'), text: app.t('logout_confirm_message'), ok: app.t('logout'), onOk: app.logout))]),
            ]),
            const SizedBox(height: 12),
          ]),
        ),
      ),
    ]);
  }
}

/// 로그인 화면입니다.
class LoginPage extends StatefulWidget {
  const LoginPage({super.key, required this.app});
  final App app;

  @override
  State<LoginPage> createState() => _LoginPageState();
}

class _LoginPageState extends State<LoginPage> {
  final u = TextEditingController(), w = TextEditingController();

  @override
  void dispose() {
    u.dispose();
    w.dispose();
    super.dispose();
  }

  void _go() {
    final app = widget.app;
    if (u.text.isEmpty || w.text.isEmpty) return app.say(app.t('login_fields_required'), 'fail', false);
    app.login(u.text, w.text);
  }

  @override
  Widget build(BuildContext context) {
    final app = widget.app, p = app.pal;
    return Center(
      child: Container(
        width: 320,
        margin: const EdgeInsets.all(16),
        padding: const EdgeInsets.fromLTRB(18, 20, 18, 18),
        decoration: BoxDecoration(color: p.card, borderRadius: BorderRadius.circular(18)),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Text.rich(TextSpan(text: 'ocproxy', children: const [TextSpan(text: '.', style: TextStyle(color: hit))]),
              textAlign: TextAlign.center, style: TextStyle(fontFamily: 'Baloo', fontSize: 26, fontWeight: FontWeight.w800, color: p.ink, height: 1.1)),
          const SizedBox(height: 4),
          Text(app.t('login_welcome'), textAlign: TextAlign.center, style: ts(11.5, p.soft)),
          const SizedBox(height: 16),
          _cap(p, app.t('login_username')),
          field(p, app.t('login_username_placeholder'), c: u, done: (_) => _go()),
          _cap(p, app.t('login_password')),
          field(p, app.t('login_password_placeholder'), c: w, hide: true, done: (_) => _go()),
          const SizedBox(height: 14),
          Press(
            onTap: _go,
            child: Container(height: 36, alignment: Alignment.center, decoration: BoxDecoration(color: hit, borderRadius: BorderRadius.circular(11)), child: Text(app.t('login_button'), style: ts(13, deep, w: FontWeight.w700))),
          ),
          const SizedBox(height: 14),
          Center(
            child: menu(p, app.langs.firstWhere((l) => l.$1 == app.lang, orElse: () => ('', app.lang)).$2, [for (final l in app.langs) l.$2], (i) => app.run(() async {
                  await app.loadLang(app.langs[i].$1);
                  app.set(() {});
                }), back: p.up, maxWidth: 200),
          ),
          if (installed) ...[
            const SizedBox(height: 10),
            Center(child: Press(onTap: app.useLocal, child: Text('${app.base} · ${tr(hasEngine ? '이 PC에서 받기' : '서버 주소 바꾸기')}', textAlign: TextAlign.center, style: ts(11.5, p.soft)))),
          ],
        ]),
      ),
    );
  }
}

/// 설치형을 처음 켰을 때 서버 주소를 받는 화면입니다.
class ServerPage extends StatefulWidget {
  const ServerPage({super.key, required this.app});
  final App app;

  @override
  State<ServerPage> createState() => _ServerPageState();
}

class _ServerPageState extends State<ServerPage> {
  final u = TextEditingController();
  bool busy = false;
  String error = '';

  @override
  void dispose() {
    u.dispose();
    super.dispose();
  }

  Future<void> _go() async {
    if (busy) return;
    setState(() => busy = true);
    final e = await widget.app.connect(u.text);
    if (!mounted) return;
    setState(() {
      busy = false;
      error = e ?? '';
    });
  }

  @override
  Widget build(BuildContext context) {
    final p = widget.app.pal;
    return Container(
      width: 360,
      margin: const EdgeInsets.all(16),
      padding: const EdgeInsets.fromLTRB(20, 22, 20, 20),
      decoration: BoxDecoration(color: p.card, borderRadius: BorderRadius.circular(18)),
      child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text.rich(const TextSpan(text: 'ocproxy', children: [TextSpan(text: '.', style: TextStyle(color: hit))]),
            textAlign: TextAlign.center, style: TextStyle(fontFamily: 'Baloo', fontSize: 26, fontWeight: FontWeight.w800, color: p.ink, height: 1.1)),
        const SizedBox(height: 6),
        Text(tr('다운로드를 맡길 ocproxy 서버에 연결합니다.'), textAlign: TextAlign.center, style: ts(12, p.soft, h: 1.5)),
        _cap(p, tr('서버 주소')),
        field(p, tr('예: 192.168.0.10:8000'), c: u, done: (_) => _go()),
        if (error.isNotEmpty) Padding(padding: const EdgeInsets.fromLTRB(4, 8, 4, 0), child: Text(error, style: ts(12, stColor('fail', p), h: 1.45))),
        const SizedBox(height: 14),
        Press(
          onTap: _go,
          child: Container(height: 38, alignment: Alignment.center, decoration: BoxDecoration(color: hit, borderRadius: BorderRadius.circular(11)), child: Text(tr(busy ? '연결하는 중' : '연결'), style: ts(13, deep, w: FontWeight.w700))),
        ),
        if (hasEngine) Padding(padding: const EdgeInsets.only(top: 12), child: Center(child: Press(onTap: widget.app.useLocal, child: Text(tr('이 PC에서 받기'), style: ts(12, p.soft))))),
      ]),
    );
  }
}
