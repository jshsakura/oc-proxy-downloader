import 'dart:math';

import 'package:flutter/material.dart';

import 'app.dart';
import 'lang.dart';
import 'pages.dart';
import 'ui.dart';

const _order = {'down': 0, 'parse': 0, 'stop': 1, 'wait': 2, 'fail': 3, 'done': 4};
const _sorts = {'state': '상태', 'date': '요청일', 'name': '파일명', 'prog': '진행률'};
const _spans = {'all': '전체 기간', 'today': '오늘', '7d': '7일', '30d': '30일', 'custom': '기간 지정'};
const _sizes = [10, 20, 50, 100];

/// 홈 화면입니다. 링크 입력, 속도와 현황, 다운로드 목록, 쪽 번호가 차례로 있습니다.
class Home extends StatelessWidget {
  const Home({super.key, required this.app});
  final App app;

  @override
  Widget build(BuildContext context) {
    final p = app.pal, mob = isMob(context), wide = MediaQuery.sizeOf(context).width >= 1180;
    final q = app.query.trim().toLowerCase();
    final (from, to) = app.spanRange;
    int cmp(Unit a, Unit b) {
      final c = switch (app.sort) {
        'name' => a.name.toLowerCase().compareTo(b.name.toLowerCase()),
        'date' => b.head.asked.compareTo(a.head.asked),
        'prog' => b.p.compareTo(a.p),
        _ => _order[a.st]!.compareTo(_order[b.st]!),
      };
      return c != 0 ? c : b.head.id.compareTo(a.head.id);
    }

    bool fits(Unit u) {
      if (q.isNotEmpty && !u.name.toLowerCase().contains(q) && !u.host.toLowerCase().contains(q) && !u.all.any((i) => i.url.toLowerCase().contains(q))) return false;
      final day = u.head.asked.length < 10 ? '' : u.head.asked.substring(0, 10);
      return (from.isEmpty || day.compareTo(from) >= 0) && (to.isEmpty || day.compareTo(to) <= 0);
    }

    final all = app.units().where(fits).toList()..sort(cmp);
    List<Unit> grp(String k) => k == 'all' ? all : all.where((u) => k == 'down' ? u.live : u.st == k).toList();
    final tabs = [('all', '전체', null), ('down', '진행중', hit), ('wait', '대기중', const Color(0xFFE3A43A)), ('stop', '정지됨', p.soft), ('fail', '실패', bad), ('done', '완료됨', p.good)];
    final found = grp(app.filter);
    final pages = max(1, (found.length / app.pageSize).ceil()), page = app.page.clamp(1, pages);
    final rows = found.skip((page - 1) * app.pageSize).take(app.pageSize).toList();
    final gap = mob ? 10.0 : 14.0;
    final logo = Text.rich(const TextSpan(text: 'ocproxy', children: [TextSpan(text: '.', style: TextStyle(color: hit))]),
        style: TextStyle(fontFamily: 'Baloo', fontSize: mob ? 20 : 24, fontWeight: FontWeight.w800, color: p.ink, height: 1.1));
    final chips = [
      for (final t in tabs)
        Padding(
          padding: const EdgeInsets.only(right: 4),
          child: TabChip(tr(t.$2), pal: p, on: app.filter == t.$1, count: grp(t.$1).length, dot: t.$3, onTap: () => app.refine(() {
                app.filter = t.$1;
                app.dots.remove(t.$1);
              })),
        ),
    ];
    final tools = _tools(context, p, rows);
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      if (mob) ...[
        Padding(padding: const EdgeInsets.fromLTRB(4, 2, 4, 10), child: Row(children: [logo, const Spacer(), ..._facts(p)])),
        _ask(p, true),
      ] else
        Row(children: [Padding(padding: const EdgeInsets.fromLTRB(4, 0, 22, 0), child: logo), Expanded(child: _ask(p, false))]),
      SizedBox(height: gap),
      if (wide)
        Row(children: [
          Expanded(flex: 9, child: _speed(p, 76, _facts(p))),
          SizedBox(width: gap),
          Expanded(flex: 5, child: _gauge(p, 76, true)),
          SizedBox(width: gap),
          Expanded(flex: 5, child: _gauge(p, 76, false)),
        ])
      else ...[
        _speed(p, 52, mob ? const [] : _facts(p)),
        SizedBox(height: gap),
        Row(children: [Expanded(child: _gauge(p, 66, true)), SizedBox(width: gap), Expanded(child: _gauge(p, 66, false))]),
      ],
      SizedBox(height: mob ? 14 : 22),
      if (MediaQuery.of(context).size.width >= 1360)
        Row(children: [Expanded(child: SizedBox(height: 36, child: ListView(scrollDirection: Axis.horizontal, children: chips))), const SizedBox(width: 10), ...tools, _find(p, 210)])
      else if (!mob) ...[
        Row(children: [Expanded(child: SizedBox(height: 36, child: ListView(scrollDirection: Axis.horizontal, children: chips))), const SizedBox(width: 10), _find(p, 210)]),
        const SizedBox(height: 8),
        SizedBox(height: 36, child: ListView(scrollDirection: Axis.horizontal, children: tools)),
      ] else ...[
        SizedBox(height: 36, child: ListView(scrollDirection: Axis.horizontal, children: chips)),
        const SizedBox(height: 8),
        SizedBox(height: 36, child: ListView(scrollDirection: Axis.horizontal, children: [...tools, _find(p, 180)])),
      ],
      SizedBox(height: gap),
      Expanded(
        child: rows.isEmpty
            ? Box(pal: p, radius: 18, child: _blank(p))
            : SingleChildScrollView(
                key: ValueKey('${app.filter}-$page-${app.pageSize}'),
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(18),
                  child: Column(children: [
                    for (final u in rows) ...[
                      _row(context, u, mob),
                      if (u.grp && app.open.contains(u.id))
                        for (final k in u.kids) _kid(context, k, mob),
                    ],
                  ]),
                ),
              ),
      ),
      if (found.isNotEmpty) _pager(p, mob, page, pages, found.length),
    ]);
  }

  /// 쪽 번호입니다. 가운데에 지금 쪽의 앞뒤 번호를 보여 줍니다.
  Widget _pager(Pal p, bool mob, int page, int pages, int total) {
    final side = mob ? 1 : 2;
    final shown = {1, pages, for (var n = page - side; n <= page + side; n++) n}.where((n) => n >= 1 && n <= pages).toList()..sort();
    void go(int n) => app.set(() => app.page = n);
    Widget cell(Widget child, {bool on = false, String? label, VoidCallback? tap}) => Padding(
          padding: const EdgeInsets.symmetric(horizontal: 2),
          child: Press(
            onTap: tap,
            label: label,
            child: Opacity(
              opacity: tap == null && !on ? .35 : 1,
              child: Container(
                height: 36,
                constraints: const BoxConstraints(minWidth: 36),
                padding: const EdgeInsets.symmetric(horizontal: 8),
                decoration: BoxDecoration(color: on ? hit : p.card, borderRadius: BorderRadius.circular(11)),
                child: Center(widthFactor: 1, child: child),
              ),
            ),
          ),
        );
    final nums = <Widget>[
      cell(Ico('back', size: 14, color: p.ink), label: tr('이전 쪽'), tap: page > 1 ? () => go(page - 1) : null),
      for (var k = 0; k < shown.length; k++) ...[
        if (k > 0 && shown[k] - shown[k - 1] > 1) Padding(padding: const EdgeInsets.symmetric(horizontal: 4), child: Text('…', style: ts(13, p.soft))),
        cell(Text('${shown[k]}', style: ts(13, shown[k] == page ? deep : p.ink, w: FontWeight.w700, num: true)), on: shown[k] == page, label: tr('{n}쪽', {'n': shown[k]}), tap: shown[k] == page ? null : () => go(shown[k])),
      ],
      cell(RotatedBox(quarterTurns: 2, child: Ico('back', size: 14, color: p.ink)), label: tr('다음 쪽'), tap: page < pages ? () => go(page + 1) : null),
    ];
    final range = Text('${(page - 1) * app.pageSize + 1}–${min(page * app.pageSize, total)} / $total', style: ts(12.5, p.soft, num: true));
    final size = menu(p, tr('{n}개씩', {'n': app.pageSize}), [for (final n in _sizes) tr('{n}개씩', {'n': n})], (i) => app.refine(() => app.pageSize = _sizes[i]));
    return Padding(
      padding: EdgeInsets.only(top: mob ? 10 : 14),
      child: mob
          ? Row(children: [Expanded(child: FittedBox(fit: BoxFit.scaleDown, alignment: Alignment.centerLeft, child: Row(children: nums))), const SizedBox(width: 8), size])
          : Row(children: [Expanded(child: range), ...nums, Expanded(child: Align(alignment: Alignment.centerRight, child: size))]),
    );
  }

  List<Widget> _tools(BuildContext context, Pal p, List<Unit> rows) {
    if (app.selMode) {
      final n = app.sel.length;
      return [
        Padding(padding: const EdgeInsets.symmetric(horizontal: 10), child: Center(widthFactor: 1, heightFactor: 1, child: Text(app.t('select_count', {'count': n}), style: ts(13, p.ink, w: FontWeight.w700, num: true)))),
        _tool(p, tr('이 쪽 전체 선택'), 'check', () => app.set(() => app.sel.addAll(rows.map((u) => u.id)))),
        _tool(p, app.t('bulk_action_audit'), 'find', n == 0 ? null : () => auditSheet(context, app, ids: app.pickedIds())),
        _tool(p, app.t('bulk_action_delete'), 'trash',
            n == 0 ? null : () => notice(context, icon: 'trash', title: app.t('bulk_action_delete'), text: app.t('bulk_delete_confirm', {'count': n}), ok: app.t('button_delete'), danger: true, onOk: app.bulkDelete),
            danger: true),
        _tool(p, app.t('select_mode_exit'), 'back', () => app.set(() {
              app.selMode = false;
              app.sel.clear();
            })),
      ];
    }
    final spanKeys = _spans.keys.toList(), sortKeys = _sorts.keys.toList();
    final spanText = app.span == 'custom' ? '${app.spanFrom} ~ ${app.spanTo}' : tr(_spans[app.span]!);
    return [
      _gapped(menu(p, spanText, [for (final s in _spans.values) tr(s)], (i) {
        if (spanKeys[i] != 'custom') return app.refine(() => app.span = spanKeys[i]);
        _pickSpan(context, p);
      }, icon: 'clock')),
      _gapped(menu(p, tr(_sorts[app.sort]!), [for (final s in _sorts.values) tr(s)], (i) => app.refine(() => app.sort = sortKeys[i]), icon: 'list')),
      _tool(p, app.t('select_mode_enter'), 'todo', () => app.set(() => app.selMode = true)),
      _tool(p, app.auditing == null ? tr('링크 검수') : app.t('action_audit_running'), 'find', app.auditing == null ? () => auditSheet(context, app) : null),
    ];
  }

  void _pickSpan(BuildContext context, Pal p) {
    final now = DateTime.now().toIso8601String().substring(0, 10);
    var a = app.spanFrom.isEmpty ? '${now.substring(0, 8)}01' : app.spanFrom, b = app.spanTo.isEmpty ? now : app.spanTo;
    sheet(context, app, title: tr('기간 지정'), width: 380, body: (c, _) {
      return Row(children: [
        Expanded(child: field(p, app.t('history_period_start'), init: a, on: (t) => a = t.trim())),
        Padding(padding: const EdgeInsets.symmetric(horizontal: 6), child: Text('~', style: ts(13, p.soft))),
        Expanded(child: field(p, app.t('history_period_end'), init: b, on: (t) => b = t.trim())),
        const SizedBox(width: 8),
        Btn(app.t('history_period_apply'), pal: p, onTap: () {
          if (a.length != 10 || b.length != 10 || DateTime.tryParse(a) == null || DateTime.tryParse(b) == null) return app.say(tr('날짜를 2026-12-31 형식으로 입력하세요.'), 'fail', false);
          Navigator.pop(c);
          app.refine(() {
            app.span = 'custom';
            app.spanFrom = a;
            app.spanTo = b;
          });
        }),
      ]);
    });
  }

  Widget _gapped(Widget w) => Padding(padding: const EdgeInsets.only(right: 6), child: w);

  Widget _tool(Pal p, String text, String icon, VoidCallback? onTap, {bool danger = false}) => _gapped(Opacity(
        opacity: onTap == null ? .45 : 1,
        child: Press(
          onTap: onTap,
          child: Container(
            height: 36,
            padding: const EdgeInsets.symmetric(horizontal: 13),
            decoration: BoxDecoration(color: p.card, borderRadius: BorderRadius.circular(12)),
            child: Row(mainAxisSize: MainAxisSize.min, children: [
              Ico(icon, size: 14, color: danger ? stColor('fail', p) : p.soft, spot: danger ? stColor('fail', p) : hit),
              const SizedBox(width: 7),
              Text(text, style: ts(12.5, danger ? stColor('fail', p) : p.ink, w: FontWeight.w700)),
            ]),
          ),
        ),
      ));

  Widget _find(Pal p, double w) => FocusArea(node: app.findF, child: _findBox(p, w));

  Widget _findBox(Pal p, double w) => Container(
        width: w,
        height: 36,
        padding: const EdgeInsets.symmetric(horizontal: 13),
        decoration: BoxDecoration(color: p.card, borderRadius: BorderRadius.circular(12)),
        child: Row(children: [
          Ico('find', size: 14, color: p.soft),
          const SizedBox(width: 8),
          Expanded(
            child: TextField(
              key: const ValueKey('find'),
              controller: app.findC,
              focusNode: app.findF,
              onChanged: (v) => app.refine(() => app.query = v),
              style: ts(13, p.ink),
              cursorColor: hit,
              decoration: InputDecoration(isCollapsed: true, border: InputBorder.none, hintText: tr('검색'), hintStyle: ts(13, p.soft)),
            ),
          ),
        ]),
      );

  /// 목록이 빈 까닭에 맞춰 아이콘과 안내를 고릅니다.
  Widget _blank(Pal p) {
    if (app.items.isEmpty) {
      return Blank('down', tr('아직 받은 파일이 없습니다'), pal: p, hint: tr('위 칸에 다운로드 링크를 붙여넣으면 여기에 나타납니다.'), acts: [Btn(app.t('clipboard_tooltip'), pal: p, icon: 'note', onTap: app.paste)]);
    }
    final all = [Btn(tr('전체 보기'), pal: p, icon: 'list', onTap: app.showAll)];
    final q = app.query.trim();
    if (q.isNotEmpty) return Blank('find', tr("'{q}' 검색 결과가 없습니다", {'q': q}), pal: p, hint: tr('파일 이름, 호스트, 링크에서 찾았습니다.'), acts: all);
    if (app.span != 'all') return Blank('clock', tr('이 기간에 요청한 다운로드가 없습니다'), pal: p, hint: tr('기간을 넓히거나 전체를 확인하세요.'), acts: all);
    final (icon, title, hint) = switch (app.filter) {
      'down' => ('down', '진행 중인 다운로드가 없습니다', '받기 시작하면 속도와 남은 시간이 여기에 나옵니다.'),
      'wait' => ('timer', '대기 중인 다운로드가 없습니다', '순서를 기다리는 파일이 여기에 모입니다.'),
      'stop' => ('pause', '정지한 다운로드가 없습니다', '일시정지한 파일은 여기에서 이어받습니다.'),
      'fail' => ('check', '실패한 다운로드가 없습니다', '실패하면 까닭과 함께 여기에 나옵니다.'),
      _ => ('folder', '완료한 다운로드가 없습니다', '다 받은 파일이 여기에 쌓입니다.'),
    };
    return Blank(icon, tr(title), pal: p, hint: tr(hint), acts: all);
  }

  Widget _ask(Pal p, bool mob) {
    final h = hostOf(app.urlC.text);
    final noProxy = app.route == 'proxy' && !app.proxyOk;
    return Box(
      pal: p,
      radius: 16,
      child: FocusArea(
        node: app.urlF,
        child: SizedBox(
        height: 50,
        child: Padding(
          padding: EdgeInsets.only(left: mob ? 14 : 18, right: 7),
          child: Row(children: [
            Ico('link', size: 17, color: p.soft),
            const SizedBox(width: 11),
            Expanded(
              child: TextField(
                controller: app.urlC,
                focusNode: app.urlF,
                onSubmitted: (_) => app.add(),
                onChanged: (_) => app.set(() {}),
                style: ts(14, p.ink),
                cursorColor: hit,
                decoration: InputDecoration(isCollapsed: true, border: InputBorder.none, hintText: tr(mob ? '링크 붙여넣기' : '다운로드 링크 붙여넣기 (여러 개는 띄어쓰기로 구분)'), hintStyle: ts(14, p.soft)),
              ),
            ),
            if (h.isNotEmpty && !mob) ...[
              Container(
                height: 24,
                padding: const EdgeInsets.symmetric(horizontal: 9),
                alignment: Alignment.center,
                decoration: BoxDecoration(color: p.ink, borderRadius: BorderRadius.circular(7)),
                child: Text(h, style: ts(12, p.bg, w: FontWeight.w700)),
              ),
              const SizedBox(width: 8),
            ],
            if (app.askPw) ...[field(p, app.t('password_placeholder'), c: app.pwC, width: mob ? 90 : 170, hide: true, done: (_) => app.add()), const SizedBox(width: 6)],
            if (app.urlC.text.isEmpty)
              Round('note', pal: p, size: 36, label: app.t('clipboard_tooltip'), onTap: app.paste)
            else
              Round('plus', pal: p, size: 36, turn: .125, label: tr('입력 지우기'), onTap: () => app.set(app.urlC.clear)),
            const SizedBox(width: 6),
            Round('key', pal: p, size: 36, solid: app.askPw, label: app.t('password_tooltip'), onTap: () => app.set(() => app.askPw = !app.askPw)),
            const SizedBox(width: 6),
            Press(
              label: noProxy ? app.t('proxy_unavailable_tooltip') : app.t(app.route == 'proxy' ? 'proxy_mode_tooltip' : 'local_mode_tooltip'),
              onTap: app.switchRoute,
              child: Container(
                height: 36,
                padding: EdgeInsets.symmetric(horizontal: mob ? 11 : 13),
                decoration: BoxDecoration(color: p.up, borderRadius: BorderRadius.circular(11)),
                child: Row(mainAxisSize: MainAxisSize.min, children: [
                  Ico(noProxy ? 'alert' : app.route == 'proxy' ? 'net' : 'save', size: 15, color: noProxy ? stColor('fail', p) : p.ink),
                  if (!mob) ...[const SizedBox(width: 7), Text(app.t(app.route == 'proxy' ? 'proxy_title' : 'local_title'), style: ts(13, p.ink, w: FontWeight.w700))],
                ]),
              ),
            ),
            const SizedBox(width: 6),
            Press(
              label: tr('다운로드 추가'),
              onTap: app.add,
              scale: .9,
              child: Container(
                height: 36,
                padding: EdgeInsets.symmetric(horizontal: mob ? 12 : 16),
                decoration: BoxDecoration(color: hit, borderRadius: BorderRadius.circular(11)),
                child: Row(mainAxisSize: MainAxisSize.min, children: [
                  const Ico('down', size: 16, color: deep, spot: deep),
                  if (!mob) ...[const SizedBox(width: 7), Text(app.t('proxy_add_button'), style: ts(13, deep, w: FontWeight.w700))],
                ]),
              ),
            ),
          ]),
        ),
      ),
      ),
    );
  }

  /// 남은 시간과 저장 공간입니다. CPU 와 메모리는 대시보드에 있습니다.
  List<Widget> _facts(Pal p) {
    final list = [
      if (app.eta > 0) (mmss(app.eta), tr('남음')),
      if (app.sys['disk'] is Map) (fmtSize((app.sys['disk']['free'] as num?) ?? 0), tr('여유')),
    ];
    return [
      for (final f in list)
        Press(
          onTap: () => app.go('dash'),
          label: '${f.$1} ${f.$2}',
          child: Padding(
            padding: const EdgeInsets.only(left: 18),
            child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.end, children: [
              Text(f.$1, style: ts(14, p.ink, w: FontWeight.w700, num: true, h: 1.25)),
              Text(f.$2, style: ts(11, p.soft, h: 1.3)),
            ]),
          ),
        ),
    ];
  }

  Widget _speed(Pal p, double h, List<Widget> tail) => Box(
        pal: p,
        radius: 16,
        color: p.up,
        child: SizedBox(
          height: h,
          child: Padding(
            padding: const EdgeInsets.symmetric(horizontal: 18),
            child: Row(children: [
              Row(crossAxisAlignment: CrossAxisAlignment.baseline, textBaseline: TextBaseline.alphabetic, mainAxisSize: MainAxisSize.min, children: [
                Text(app.speed.toStringAsFixed(1), style: ts(h > 60 ? 30 : 23, p.ink, w: FontWeight.w700, num: true, h: 1.1)),
                const SizedBox(width: 5),
                Text('MB/s', style: ts(12, p.soft, w: FontWeight.w700)),
              ]),
              const SizedBox(width: 20),
              Expanded(child: Padding(padding: EdgeInsets.symmetric(vertical: h * .26), child: CustomPaint(painter: _Spark(app.hist, p.soft), child: const SizedBox.expand()))),
              ...tail,
            ]),
          ),
        ),
      );

  /// 프록시와 로컬의 현황입니다. 전체 정지와 실패한 다운로드 재시작이 여기 있습니다.
  Widget _gauge(Pal p, double h, bool proxy) {
    final r = proxy ? 'proxy' : 'local', title = app.t(proxy ? 'proxy_title' : 'local_title');
    var down = 0, wait = 0, fail = 0;
    for (final i in app.items.where((i) => i.route == r)) {
      if (i.st == 'down') down++;
      if (i.st == 'wait' || i.st == 'parse') wait++;
      if (i.st == 'fail') fail++;
    }
    int n(String k) => (app.px[k] as num?)?.toInt() ?? 0;
    final total = n('total_proxies'), avail = n('available_proxies'), broken = n('fail_count');
    final t = app.trying;
    final status = proxy
        ? (t != null
            ? '${t.proxy} ${app.t('proxy_tooltip_trying')} (${t.cur}/${t.total})'
            : total == 0
                ? app.t('proxy_empty_message')
                : avail == 0
                    ? app.t('proxy_exhausted')
                    : down > 0
                        ? app.t('proxy_status_downloading', {'count': down})
                        : '${app.t('proxy_idle')}${broken > 0 ? app.t('proxy_failed_count_suffix', {'count': broken}) : ''}')
        : (down > 0 ? '${app.t('local_downloading')} · $down' : wait > 0 ? app.t('local_waiting') : app.t('local_idle'));
    final ratio = proxy ? (total == 0 ? 0.0 : avail / total) : (app.conc == 0 ? 0.0 : down / app.conc);
    final red = proxy && total > 0 ? broken / total : 0.0;
    return Box(
      pal: p,
      radius: 16,
      child: SizedBox(
        height: h,
        child: Stack(children: [
          Positioned.fill(
            left: 16,
            right: 12,
            bottom: 4,
            child: Row(children: [
              Expanded(
                child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.start, children: [
                  Row(children: [
                    Ico(proxy ? 'net' : 'save', size: 15, color: p.soft),
                    const SizedBox(width: 7),
                    Flexible(child: Text('$title ${proxy ? '$avail/$total' : '$down/${app.conc}'}', maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(14, p.ink, w: FontWeight.w700, num: true))),
                  ]),
                  const SizedBox(height: 4),
                  Text(status, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(12, t != null && proxy ? stColor('down', p) : p.soft, num: true)),
                ]),
              ),
              if (fail > 0) ...[
                Press(
                  label: tr('실패한 다운로드 다시 시작'),
                  onTap: () => app.restartFailed(r),
                  child: Container(
                    height: 32,
                    padding: const EdgeInsets.symmetric(horizontal: 10),
                    decoration: BoxDecoration(color: p.up, borderRadius: BorderRadius.circular(16)),
                    child: Row(mainAxisSize: MainAxisSize.min, children: [Ico('retry', size: 13, color: stColor('fail', p), spot: stColor('fail', p)), const SizedBox(width: 5), Text('$fail', style: ts(12.5, stColor('fail', p), w: FontWeight.w700, num: true))]),
                  ),
                ),
                const SizedBox(width: 6),
              ],
              if (down + wait > 0) Round('pause', pal: p, size: 32, label: '$title · ${tr('전체 정지')}', onTap: () => app.stopAll(r)),
            ]),
          ),
          Positioned(left: 0, right: 0, bottom: 0, height: 4, child: ColoredBox(color: p.up)),
          Positioned(left: 0, right: 0, bottom: 0, height: 4, child: FractionallySizedBox(alignment: Alignment.centerLeft, widthFactor: ratio.clamp(0.0, 1.0), child: ColoredBox(color: proxy ? p.good : hit))),
          if (red > 0) Positioned(left: 0, right: 0, bottom: 0, height: 4, child: FractionallySizedBox(alignment: Alignment.centerRight, widthFactor: red.clamp(0.03, 1.0), child: ColoredBox(color: stColor('fail', p)))),
        ]),
      ),
    );
  }

  (String, String) _action(String st) => switch (st) { 'stop' => ('play', app.t('action_resume')), 'fail' => ('retry', app.t('action_retry')), 'done' => ('retry', app.t('redownload')), _ => ('pause', app.t('action_pause')) };

  /// 줄 바탕이 진행률만큼 차오릅니다.
  Widget _fill(double v, bool live, Pal p, Widget child) => Stack(children: [
        Positioned.fill(
          child: AnimatedFractionallySizedBox(
            duration: const Duration(milliseconds: 950),
            alignment: Alignment.centerLeft,
            widthFactor: (v / 100).clamp(0.0, 1.0),
            child: DecoratedBox(decoration: BoxDecoration(color: Color.lerp(p.card, p.ink, live ? .06 : .03), border: Border(bottom: BorderSide(color: live ? hit : p.up, width: live ? 3 : 2)))),
          ),
        ),
        Positioned.fill(child: child),
      ]);

  Widget _state(String st, double v, double speed, Pal p, double w) => SizedBox(
        width: w,
        child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.end, children: [
          if (st == 'down' || st == 'stop') Text('${v.toStringAsFixed(v > 0 && v < 10 ? 1 : 0)}%', style: ts(15, st == 'stop' ? p.soft : p.ink, w: FontWeight.w700, num: true, h: 1.25)),
          if (st == 'down')
            Text('${speed.toStringAsFixed(1)} MB/s', maxLines: 1, style: ts(11.5, p.soft, num: true, h: 1.3))
          else
            Text(tr(stLabel[st]!), maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(st == 'stop' ? 11.5 : 12.5, stColor(st, p), w: FontWeight.w700)),
        ]),
      );

  /// 비밀번호가 필요한 링크는 재시도할 때 비밀번호를 먼저 묻습니다.
  void _go(BuildContext context, Unit u) {
    final i = u.item;
    if (i == null || i.st != 'fail' || !'${i.note} ${i.action}'.contains('?pwd=')) return app.act(u);
    sheet(context, app, title: app.t('password_modal_title'), width: 360, body: (c, _) {
      var v = '';
      return Row(children: [
        Expanded(child: field(app.pal, app.t('password_placeholder'), hide: true, on: (t) => v = t)),
        const SizedBox(width: 8),
        Btn(app.t('action_retry'), pal: app.pal, onTap: () {
          Navigator.pop(c);
          app.actItem(i, password: v.trim());
        }),
      ]);
    });
  }

  Widget _row(BuildContext context, Unit u, bool mob) {
    final p = app.pal, a = _action(u.st), isOpen = app.open.contains(u.id), picked = app.sel.contains(u.id);
    final route = app.t(u.route == 'proxy' ? 'proxy_title' : 'local_title');
    final meta = [if (mob) route, u.host, u.size, if (u.note.isNotEmpty) u.note].where((s) => s.isNotEmpty).join(' · ');
    final line = Padding(
      padding: EdgeInsets.only(left: mob ? 12 : 16, right: mob ? 10 : 14),
      child: Row(children: [
        SizedBox(
          width: 36,
          height: 36,
          child: app.selMode
              ? Center(
                  child: Container(
                    width: 20,
                    height: 20,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(color: picked ? hit : Colors.transparent, border: Border.all(color: picked ? hit : p.soft, width: 1.5), borderRadius: BorderRadius.circular(6)),
                    child: picked ? const Ico('check', size: 12, color: deep, spot: deep) : null,
                  ),
                )
              : HostIcon(u.host, size: 36),
        ),
        SizedBox(width: mob ? 11 : 14),
        Expanded(
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: app.selMode ? null : () => detail(context, app, u),
            child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
              Text(u.name, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(mob ? 13.5 : 14, p.ink, w: FontWeight.w700, h: 1.3)),
              const SizedBox(height: 3),
              Text(meta, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(mob ? 11.5 : 12, u.st == 'fail' ? stColor('fail', p) : p.soft, h: 1.3)),
            ]),
          ),
        ),
        if (!mob) ...[
          SizedBox(width: 100, child: Text(u.req, textAlign: TextAlign.right, style: ts(12, p.soft, num: true))),
          const SizedBox(width: 18),
          Press(
            label: tr(u.route == 'proxy' ? '로컬 모드로 전환' : '프록시 모드로 전환'),
            onTap: u.st == 'done' ? null : () => app.toggleRoute(u),
            child: Container(
              constraints: const BoxConstraints(minWidth: 74),
              height: 28,
              padding: const EdgeInsets.symmetric(horizontal: 10),
              decoration: BoxDecoration(color: u.st == 'done' ? Colors.transparent : p.up, borderRadius: BorderRadius.circular(14)),
              child: Row(mainAxisSize: MainAxisSize.min, mainAxisAlignment: MainAxisAlignment.center, children: [
                Ico(u.route == 'proxy' ? 'net' : 'save', size: 13, color: p.soft),
                const SizedBox(width: 5),
                Text(route, style: ts(12, u.st == 'done' ? p.soft : p.ink, w: FontWeight.w700)),
              ]),
            ),
          ),
        ],
        _state(u.st, u.p, u.v, p, mob ? 68 : 92),
        SizedBox(width: mob ? 8 : 16),
        if (u.grp)
          Press(
            label: tr('분할 파일 펼치기'),
            scale: .88,
            onTap: () => app.set(() => isOpen ? app.open.remove(u.id) : app.open.add(u.id)),
            child: SizedBox(width: 32, height: 34, child: Center(child: AnimatedRotation(turns: isOpen ? 0 : .5, duration: const Duration(milliseconds: 200), child: Ico('up', size: 15, color: p.soft)))),
          )
        else if (!mob)
          const SizedBox(width: 32),
        if (!mob) const SizedBox(width: 4),
        Round(a.$1, pal: p, size: 34, label: a.$2, onTap: () => _go(context, u)),
        if (!mob) ...[
          const SizedBox(width: 8),
          Round('trash', pal: p, size: 34, label: app.t('action_delete'), onTap: () => askDelete(context, app, u)),
        ],
      ]),
    );
    return GestureDetector(
      onTap: app.selMode ? () => app.set(() => picked ? app.sel.remove(u.id) : app.sel.add(u.id)) : null,
      onLongPress: app.selMode
          ? null
          : () => app.set(() {
                app.selMode = true;
                app.sel.add(u.id);
              }),
      child: Container(
        margin: const EdgeInsets.only(bottom: 2),
        color: picked ? Color.lerp(p.card, hit, .1) : p.card,
        height: mob ? 66 : 64,
        child: _order[u.st]! < 2 && u.p > 0 ? _fill(u.p, u.live, p, line) : line,
      ),
    );
  }

  Widget _kid(BuildContext context, Item i, bool mob) {
    final p = app.pal, a = _action(i.st), one = app.single(i);
    return Container(
      margin: const EdgeInsets.only(bottom: 2),
      color: Color.lerp(p.bg, p.card, .55),
      height: 46,
      padding: EdgeInsets.only(left: mob ? 24 : 66, right: mob ? 12 : 58),
      child: Row(children: [
        Expanded(
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTap: () => detail(context, app, one),
            child: Align(alignment: Alignment.centerLeft, child: Text('${i.name}${i.hint.isEmpty ? '' : ' · ${i.hint}'}', maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(12.5, i.st == 'done' ? p.soft : p.ink))),
          ),
        ),
        _state(i.st, i.p, i.v, p, mob ? 68 : 92),
        SizedBox(width: mob ? 10 : 54),
        Round(a.$1, pal: p, size: 30, label: a.$2, onTap: () => _go(context, one)),
      ]),
    );
  }
}

class _Spark extends CustomPainter {
  _Spark(this.h, this.color);
  final List<double> h;
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    var mx = h.first, mn = h.first;
    for (final v in h) {
      if (v > mx) mx = v;
      if (v < mn) mn = v;
    }
    mx += 1;
    mn = mn > 1 ? mn - 1 : 0;
    final path = Path();
    late Offset last;
    for (var i = 0; i < h.length; i++) {
      last = Offset(i / (h.length - 1) * (size.width - 4), size.height * (.92 - (h[i] - mn) / (mx - mn) * .84));
      i == 0 ? path.moveTo(last.dx, last.dy) : path.lineTo(last.dx, last.dy);
    }
    canvas.drawPath(path, Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.8
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round);
    canvas.drawCircle(last, 3.5, Paint()..color = hit);
  }

  @override
  bool shouldRepaint(_Spark old) => old.h != h || old.color != color;
}
