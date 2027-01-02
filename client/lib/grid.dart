import 'dart:math';

import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';

import 'app.dart';
import 'desk.dart';
import 'lang.dart';
import 'pages.dart';
import 'plat.dart';
import 'ui.dart';

/// 열의 제목 키와 처음 너비입니다. 파일명 열은 남는 자리를 모두 씁니다.
const gridCols = <String, (String, double)>{
  'state': ('table_header_status', 168),
  'size': ('table_header_size', 82),
  'prog': ('table_header_progress', 136),
  'speed': ('table_header_speed', 126),
  'date': ('table_header_requested_date', 96),
  'route': ('table_header_proxy', 78),
};
const _minCol = 64.0, _pickW = 42.0, _actsW = 144.0, _nameMin = 230.0;

/// 자리가 모자랄 때 먼저 접는 차례입니다. 접은 값은 파일명 아래 줄에 나옵니다.
const _drop = ['date', 'size', 'route', 'speed', 'prog'];

/// 비밀번호가 필요한 링크는 재시도할 때 비밀번호를 먼저 묻습니다.
void actOn(BuildContext context, App app, Unit u) {
  final i = u.item, x = unpackAction(context, app, u);
  if (x != null && u.st == 'done' && (u.pack!.unpacking || u.pack!.exPw)) return x.$3();
  if (i == null || i.st != 'fail' || i.retrying || !'${i.note} ${i.action}'.contains('?pwd=')) return app.act(u);
  sheet(context, app, title: app.t('password_modal_title'), width: 360, body: (c, _) {
    var v = '';
    return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
      Text(app.t('share_password_prompt'), style: ts(12.5, app.pal.soft, h: 1.5)),
      const SizedBox(height: 12),
      Row(children: [
        Expanded(child: field(app.pal, app.t('password_placeholder'), on: (t) => v = t)),
        const SizedBox(width: 8),
        Btn(app.t('action_retry'), pal: app.pal, onTap: () {
          if (v.trim().isEmpty) return;
          Navigator.pop(c);
          app.actItem(i, password: v.trim());
        }),
      ]),
    ]);
  });
}

/// 압축의 비밀번호를 묻고 다시 풉니다.
void askUnpack(BuildContext context, App app, Item i) => sheet(context, app, title: tr('압축 비밀번호'), width: 360, body: (c, _) {
      var v = '';
      void go() {
        Navigator.pop(c);
        app.unpack(i, v.trim());
      }

      return Column(crossAxisAlignment: CrossAxisAlignment.stretch, children: [
        Text(tr('자주 쓰는 비밀번호는 설정에 적어 두면 알아서 넣어 봅니다.'), style: ts(12.5, app.pal.soft, h: 1.5)),
        const SizedBox(height: 12),
        Row(children: [
          Expanded(child: field(app.pal, app.t('password_placeholder'), on: (t) => v = t, done: (_) => go())),
          const SizedBox(width: 8),
          Btn(tr('압축 풀기'), pal: app.pal, onTap: go),
        ]),
      ]);
    });

/// 압축 파일이면 지금 할 수 있는 동작의 아이콘, 이름, 할 일입니다.
(String, String, VoidCallback)? unpackAction(BuildContext context, App app, Unit u) {
  final i = u.pack;
  if (i == null || !app.canUnpack) return null;
  if (i.unpacking) return ('stop', tr('압축 풀기 취소'), () => app.stopUnpack(i));
  if (i.exPw) return ('key', tr('비밀번호 넣고 풀기'), () => askUnpack(context, app, i));
  return ('todo', tr('압축 풀기'), () => app.unpack(i));
}

/// 줄의 주 단추에 쓸 아이콘과 이름입니다.
(String, String) mainAction(App app, Unit u) {
  final i = u.item;
  if (i != null && i.retrying) return ('stop', app.t('action_cancel_retry'));
  final x = app.canUnpack && u.st == 'done' ? u.pack : null;
  if (x != null && x.unpacking) return ('stop', tr('압축 풀기 취소'));
  if (x != null && x.exPw) return ('key', tr('비밀번호 넣고 풀기'));
  return switch (u.st) {
    'stop' => ('play', app.t(u.p > 0 ? 'action_resume' : 'action_start')),
    'fail' => ('retry', app.t(i?.kind == 'auth_required' ? 'retry_blocked_auth_required' : 'action_retry')),
    'done' => ('retry', app.t('redownload')),
    _ => ('pause', app.t('action_pause')),
  };
}

void copyLink(App app, Unit u) {
  copyText([for (final i in u.all) i.origin.isEmpty ? i.url : i.origin].join('\n'));
  app.say(app.t('copy_success'), 'ok', false);
}

/// 다운로드 표입니다. 열 제목을 누르면 정렬하고, 경계를 끌면 너비가, 제목을 끌면 차례가 바뀝니다.
class DownGrid extends StatelessWidget {
  const DownGrid({super.key, required this.app, required this.rows, required this.blank});
  final App app;
  final List<Unit> rows;
  final Widget blank;

  @override
  Widget build(BuildContext context) => LayoutBuilder(builder: (context, box) {
        final p = app.pal;
        final cols = [for (final k in app.colOrder) if (!(k == 'speed' && app.filter == 'done')) k];
        double used() => _pickW + _actsW + cols.fold(0.0, (a, k) => a + app.colWidth(k));
        for (final k in _drop) {
          if (used() + _nameMin <= box.maxWidth) break;
          cols.remove(k);
        }
        final room = box.maxWidth - used() - _nameMin;
        return Container(
          clipBehavior: Clip.antiAlias,
          decoration: BoxDecoration(color: p.card, borderRadius: BorderRadius.circular(10)),
          foregroundDecoration: BoxDecoration(border: Border.all(color: p.up), borderRadius: BorderRadius.circular(10)),
          child: Column(children: [
            _head(p, cols, max(0, room)),
            Expanded(
              child: rows.isEmpty
                  ? blank
                  : ListView(key: ValueKey('${app.filter}-${app.page}-${app.pageSize}'), children: [
                      for (final u in rows) ...[
                        _Line(key: ValueKey(u.id), app: app, u: u, cols: cols),
                        if (u.grp && app.open.contains(u.id))
                          for (final i in u.kids) _Line(key: ValueKey('k${i.id}'), app: app, u: app.single(i), cols: cols, kid: true),
                      ],
                    ]),
            ),
          ]),
        );
      });

  Widget _head(Pal p, List<String> cols, double room) {
    final ids = rows.map((u) => u.id).toSet(), on = ids.where(app.sel.contains).length;
    return Container(
      height: 38,
      decoration: BoxDecoration(color: Color.lerp(p.card, p.up, .45), border: Border(bottom: BorderSide(color: p.up))),
      child: Row(children: [
        SizedBox(
          width: _pickW,
          child: _Check(
            p: p,
            state: on == 0 ? 0 : (on == ids.length ? 2 : 1),
            label: app.t('all_downloads_short', {'count': ids.length}),
            onTap: () => app.pick(() => on == ids.length ? app.sel.removeAll(ids) : app.sel.addAll(ids)),
          ),
        ),
        Expanded(child: _title(p, 'name', app.t('table_header_file_name'), left: true)),
        for (final k in cols)
          SizedBox(
            width: app.colWidth(k),
            child: Stack(children: [
              Positioned.fill(
                child: DragTarget<String>(
                  onAcceptWithDetails: (d) => app.moveCol(d.data, k),
                  builder: (context, over, _) => Container(
                    color: over.isEmpty || over.first == k ? null : hit.withValues(alpha: .3),
                    child: Draggable<String>(
                      data: k,
                      axis: Axis.horizontal,
                      feedback: Material(
                        color: Colors.transparent,
                        child: Container(
                          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                          decoration: BoxDecoration(color: p.ink, borderRadius: BorderRadius.circular(8)),
                          child: Text(app.t(gridCols[k]!.$1), style: ts(12, p.bg, w: FontWeight.w700)),
                        ),
                      ),
                      child: _title(p, k, app.t(gridCols[k]!.$1)),
                    ),
                  ),
                ),
              ),
              // 왼쪽 경계를 끌면 이 열이 넓어지고 파일명 열이 그만큼 줄어듭니다.
              Positioned(
                left: 0,
                top: 0,
                bottom: 0,
                width: 9,
                child: MouseRegion(
                  cursor: SystemMouseCursors.resizeColumn,
                  child: GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    dragStartBehavior: DragStartBehavior.down,
                    onHorizontalDragUpdate: (d) => app.sizeCol(k, (app.colWidth(k) - d.delta.dx).clamp(_minCol, app.colWidth(k) + room)),
                    onHorizontalDragEnd: (_) => app.saveCols(),
                    child: Align(alignment: Alignment.centerLeft, child: Container(width: 1, height: 16, color: Color.lerp(p.up, p.soft, .35))),
                  ),
                ),
              ),
            ]),
          ),
        SizedBox(width: _actsW, child: Center(child: Text(app.t('table_header_actions'), style: ts(12, p.soft, w: FontWeight.w700)))),
      ]),
    );
  }

  Widget _title(Pal p, String key, String text, {bool left = false}) {
    final on = app.sort == key;
    return Press(
      label: text,
      scale: 1,
      onTap: () => app.sortBy(key),
      child: Padding(
        padding: EdgeInsets.only(left: left ? 4 : 10, right: 6),
        child: Row(mainAxisAlignment: left ? MainAxisAlignment.start : MainAxisAlignment.center, children: [
          Flexible(child: Text(text, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(12, on ? p.ink : p.soft, w: FontWeight.w700))),
          if (on) Padding(padding: const EdgeInsets.only(left: 4), child: RotatedBox(quarterTurns: app.asc ? 0 : 2, child: Ico('up', size: 11, color: p.ink))),
        ]),
      ),
    );
  }
}

class _Line extends StatefulWidget {
  const _Line({super.key, required this.app, required this.u, required this.cols, this.kid = false});
  final App app;
  final Unit u;
  final List<String> cols;
  final bool kid;

  @override
  State<_Line> createState() => _LineState();
}

class _LineState extends State<_Line> {
  bool hot = false;

  Future<void> _menu(Offset at) async {
    final app = widget.app, u = widget.u, p = app.pal, i = u.head, a = mainAction(app, u);
    final place = (u.pack ?? i).place, x = unpackAction(context, app, u);
    final saved = app.local && u.st == 'done' && place.isNotEmpty, out = u.pack?.ex == 'done';
    final items = <(String, VoidCallback)>[
      (a.$2, () => actOn(context, app, u)),
      if (x != null && x.$2 != a.$2) (x.$2, x.$3),
      if (saved && (out || !u.grp)) (tr(out ? '푼 것 열기' : '파일 열기'), () => app.tell(openFile(place))),
      if (saved) (tr('폴더 열기'), () => app.tell(reveal(place))),
      (app.t('copy_download_link'), () => copyLink(app, u)),
      (app.t('action_details'), () => detail(context, app, u)),
      if (!u.grp) (tr('이 링크 검수'), () => app.probe(i)),
      (app.t('action_delete'), () => askDelete(context, app, u)),
    ];
    final size = MediaQuery.sizeOf(context);
    final n = await showMenu<int>(
      context: context,
      color: p.up,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(10)),
      position: RelativeRect.fromLTRB(at.dx, at.dy, size.width - at.dx, size.height - at.dy),
      items: [for (var k = 0; k < items.length; k++) PopupMenuItem(value: k, height: 36, child: Text(items[k].$1, style: ts(13, k == items.length - 1 ? stColor('fail', p) : p.ink)))],
    );
    if (n != null && mounted) items[n].$2();
  }

  /// 지난번에 그린 줄과 그때의 값입니다.
  Object? _was;
  Widget? _line;

  /// 줄에 나오는 값이 그대로면 지난번 것을 돌려줍니다. 플러터는 같은 위젯이면 그 아래를 건너뜁니다.
  @override
  Widget build(BuildContext context) {
    final app = widget.app, u = widget.u;
    // 받는 중이거나 재시도를 기다리는 줄은 시간이 흐르기만 해도 글이 바뀝니다.
    final moving = u.live || u.all.any((i) => i.retryAt.isNotEmpty);
    final now = (
      widget.kid ? (u.head.id, u.head.rev) : u,
      hot,
      app.sel.contains(u.id),
      app.open.contains(u.id),
      u.all.any((i) => app.audits.contains(i.id)),
      app.pal,
      app.words,
      app.canUnpack,
      widget.cols.map((k) => '$k${app.colWidth(k)}').join(),
    );
    if (moving || _line == null || now != _was) _line = _draw(context);
    _was = now;
    return _line!;
  }

  Widget _draw(BuildContext context) {
    final app = widget.app, u = widget.u, p = app.pal, kid = widget.kid, cols = widget.cols;
    final picked = app.sel.contains(u.id), isOpen = app.open.contains(u.id);
    final a = mainAction(app, u), warn = u.item?.kind == 'auth_required' && u.st == 'fail';
    final bust = u.st == 'done' && u.pack?.ex == 'failed';
    final sub = [
      u.host,
      if (!cols.contains('prog') && u.st != 'done') '${u.p.toStringAsFixed(0)}%',
      if (!cols.contains('speed') && u.v > 0) '${u.v.toStringAsFixed(1)} MB/s',
      if (!cols.contains('size') && u.size.isNotEmpty) u.size,
      if (!cols.contains('route')) app.t(u.route == 'proxy' ? 'proxy_title' : 'local_title'),
      if (!cols.contains('date') && !kid) u.req,
      if (u.grp) u.note else if (u.st == 'fail' && u.head.note.isNotEmpty) u.head.note,
      if (bust) u.pack!.exWhy,
    ].where((s) => s.isNotEmpty).join(' · ');
    return MouseRegion(
      onEnter: (_) => setState(() => hot = true),
      onExit: (_) => setState(() => hot = false),
      child: GestureDetector(
        onSecondaryTapUp: desktop ? (d) => _menu(d.globalPosition) : null,
        child: Container(
          height: kid ? 42 : 52,
          decoration: BoxDecoration(
            color: picked ? Color.lerp(p.card, hit, .13) : hot ? Color.lerp(p.card, p.up, .35) : kid ? Color.lerp(p.card, p.bg, .5) : p.card,
            border: Border(bottom: BorderSide(color: Color.lerp(p.card, p.up, .8)!)),
          ),
          child: Row(children: [
            SizedBox(
              width: _pickW,
              child: kid ? null : _Check(p: p, state: picked ? 2 : 0, label: u.name, onTap: () => app.pick(() => picked ? app.sel.remove(u.id) : app.sel.add(u.id))),
            ),
            Expanded(
              child: Press(
                label: u.name,
                scale: 1,
                onTap: () => detail(context, app, u),
                child: Row(children: [
                  if (kid) const SizedBox(width: 14) else HostIcon(u.host, size: 28),
                  const SizedBox(width: 11),
                  Expanded(
                    child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
                      Tooltip(message: u.name, waitDuration: const Duration(milliseconds: 600), excludeFromSemantics: true, child: MidText(u.name, ts(13.5, p.ink, w: FontWeight.w600, h: 1.3))),
                      if (!kid && sub.isNotEmpty) Text(sub, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(11.5, u.st == 'fail' || bust ? stColor('fail', p) : p.soft, h: 1.35)),
                    ]),
                  ),
                  if (u.grp)
                    _Act(isOpen ? 'up' : 'up', tr('분할 파일 펼치기'), p, () => app.set(() => isOpen ? app.open.remove(u.id) : app.open.add(u.id)), turns: isOpen ? 0 : 2)
                  else
                    const SizedBox(width: 8),
                ]),
              ),
            ),
            for (final k in cols) SizedBox(width: app.colWidth(k), child: Padding(padding: const EdgeInsets.symmetric(horizontal: 6), child: Center(child: _cell(k, p)))),
            SizedBox(
              width: _actsW,
              child: Row(mainAxisAlignment: MainAxisAlignment.center, children: [
                _Act(a.$1, a.$2, p, () => actOn(context, app, u), color: warn ? stColor('down', p) : null),
                _Act('link', app.t('copy_download_link'), p, () => copyLink(app, u)),
                _Act('info', app.t('action_details'), p, () => detail(context, app, u)),
                _Act('trash', app.t('action_delete'), p, () => askDelete(context, app, u), color: stColor('fail', p)),
              ]),
            ),
          ]),
        ),
      ),
    );
  }

  Widget _cell(String k, Pal p) {
    final app = widget.app, u = widget.u;
    switch (k) {
      case 'state':
        return StatePill(app: app, u: u);
      case 'size':
        return Text(u.size.isEmpty ? '-' : u.size, maxLines: 1, style: ts(12.5, p.ink, num: true));
      case 'date':
        return Tooltip(message: u.head.asked.replaceFirst('T', ' ').split('.').first, child: Text(u.req.isEmpty ? '-' : u.req, maxLines: 1, style: ts(12, p.soft, num: true)));
      case 'prog':
        final full = u.st == 'done';
        return Row(children: [
          Expanded(
            child: ClipRRect(
              borderRadius: BorderRadius.circular(3),
              child: SizedBox(
                height: 6,
                child: Stack(children: [
                  Positioned.fill(child: ColoredBox(color: p.up)),
                  Grow(
                    full ? 1 : u.p / 100,
                    child: ColoredBox(color: full ? p.good : u.st == 'fail' ? stColor('fail', p) : u.st == 'stop' ? p.soft : hit, child: const SizedBox.expand()),
                  ),
                ]),
              ),
            ),
          ),
          SizedBox(width: 42, child: Text(full ? '100%' : '${u.p.toStringAsFixed(0)}%', textAlign: TextAlign.right, style: ts(12, full ? p.good : p.ink, w: FontWeight.w700, num: true))),
        ]);
      case 'speed':
        if (u.v <= 0) return Text(u.live || u.st == 'wait' ? '•••' : '-', style: ts(12, p.soft));
        final left = u.all.where((i) => i.st == 'down').fold(0, (a, i) => a + max(0, i.total - i.got));
        final hist = app.speeds[u.head.id] ?? const <double>[];
        return Row(children: [
          Expanded(
            child: Column(mainAxisAlignment: MainAxisAlignment.center, crossAxisAlignment: CrossAxisAlignment.start, children: [
              FittedBox(fit: BoxFit.scaleDown, child: Text(fmtSpeed(u.v), style: ts(12, p.ink, w: FontWeight.w700, num: true, h: 1.25))),
              if (left > 0) Text(mmss((left / 1048576 / u.v).round()), maxLines: 1, style: ts(11, p.soft, num: true, h: 1.25)),
            ]),
          ),
          if (!u.grp && hist.length > 1) SizedBox(width: 42, height: 20, child: CustomPaint(painter: _Wave(hist, u.route == 'proxy' ? p.good : hit))),
        ]);
      default:
        final px = u.route == 'proxy', done = u.st == 'done';
        return Tooltip(
          message: app.t(px ? 'proxy_mode' : 'local_mode'),
          child: Press(
            label: app.t(px ? 'proxy_mode' : 'local_mode'),
            onTap: done ? null : () => app.toggleRoute(u),
            child: Container(
              height: 26,
              alignment: Alignment.center,
              decoration: BoxDecoration(color: done ? null : p.up, borderRadius: BorderRadius.circular(7)),
              child: FittedBox(fit: BoxFit.scaleDown, child: Text(app.t(px ? 'proxy_title' : 'local_title'), style: ts(12, px ? p.good : p.ink, w: FontWeight.w700))),
            ),
          ),
        );
    }
  }
}

/// 상태를 글로 보여 줍니다. 재시도 시각, 대기 순서, 한도처럼 기다리는 까닭도 여기에 나옵니다.
class StatePill extends StatelessWidget {
  const StatePill({super.key, required this.app, required this.u});
  final App app;
  final Unit u;

  @override
  Widget build(BuildContext context) {
    final p = app.pal, i = u.item ?? (u.st == 'done' && u.pack?.ex.isNotEmpty == true ? u.pack : null);
    final (text, tone) = i == null ? (tr(stLabel[u.st]!), u.st) : app.stateOf(i);
    final c = switch (tone) { 'gone' => p.soft, 'human' => stColor('down', p), 'refused' => p.light ? const Color(0xFF8A4B9C) : const Color(0xFFD9A3E8), _ => stColor(tone, p) };
    final tip = i == null ? text : app.stateTip(i);
    return Tooltip(
      message: tip,
      waitDuration: const Duration(milliseconds: 400),
      child: Container(
        height: 26,
        padding: const EdgeInsets.symmetric(horizontal: 9),
        decoration: BoxDecoration(color: c.withValues(alpha: p.light ? .1 : .16), borderRadius: BorderRadius.circular(7)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (i != null && (app.audits.contains(i.id) || i.ex == 'running') || u.live) ...[Spin(size: 10, color: c), const SizedBox(width: 6)],
          Flexible(child: FittedBox(fit: BoxFit.scaleDown, child: Text(text, maxLines: 1, style: ts(12, c, w: FontWeight.w700, num: true)))),
        ]),
      ),
    );
  }
}

/// 켜짐(2), 일부만 켜짐(1), 꺼짐(0)이 있는 선택 칸입니다.
class _Check extends StatelessWidget {
  const _Check({required this.p, required this.state, required this.label, required this.onTap});
  final Pal p;
  final int state;
  final String label;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) => Press(
        label: label,
        onTap: onTap,
        child: SizedBox.expand(
          child: Center(
            child: Container(
              width: 17,
              height: 17,
              alignment: Alignment.center,
              decoration: BoxDecoration(color: state > 0 ? hit : Colors.transparent, border: Border.all(color: state > 0 ? hit : p.soft, width: 1.4), borderRadius: BorderRadius.circular(4)),
              child: state == 2 ? const Ico('check', size: 11, color: deep, spot: deep) : state == 1 ? Container(width: 8, height: 2, color: deep) : null,
            ),
          ),
        ),
      );
}

/// 표 안의 작은 아이콘 단추입니다. 마우스를 올리면 바탕과 이름이 나옵니다.
class _Act extends StatefulWidget {
  const _Act(this.icon, this.label, this.p, this.onTap, {this.color, this.turns = 0});
  final String icon, label;
  final Pal p;
  final VoidCallback onTap;
  final Color? color;
  final int turns;

  @override
  State<_Act> createState() => _ActState();
}

class _ActState extends State<_Act> {
  bool hot = false;

  @override
  Widget build(BuildContext context) {
    final p = widget.p, c = hot ? (widget.color ?? p.ink) : p.soft;
    return Tooltip(
      message: widget.label,
      waitDuration: const Duration(milliseconds: 400),
      excludeFromSemantics: true,
      child: MouseRegion(
        onEnter: (_) => setState(() => hot = true),
        onExit: (_) => setState(() => hot = false),
        child: Press(
          label: widget.label,
          onTap: widget.onTap,
          child: Container(
            width: 32,
            height: 32,
            alignment: Alignment.center,
            decoration: BoxDecoration(color: hot ? p.up : Colors.transparent, borderRadius: BorderRadius.circular(8)),
            child: RotatedBox(quarterTurns: widget.turns, child: Ico(widget.icon, size: 15, color: c, spot: c)),
          ),
        ),
      ),
    );
  }
}

class _Wave extends CustomPainter {
  _Wave(this.v, this.color);
  final List<double> v;
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final top = max(.1, v.reduce(max));
    final line = Path();
    for (var i = 0; i < v.length; i++) {
      final x = i / (v.length - 1) * size.width, y = 2 + (size.height - 4) * (1 - v[i] / top);
      i == 0 ? line.moveTo(x, y) : line.lineTo(x, y);
    }
    final area = Path.from(line)
      ..lineTo(size.width, size.height)
      ..lineTo(0, size.height)
      ..close();
    canvas.drawPath(area, Paint()..color = color.withValues(alpha: .2));
    canvas.drawPath(line, Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.5);
  }

  @override
  bool shouldRepaint(_Wave old) => true;
}
