import 'dart:ui' show AppExitResponse, PlatformDispatcher;

import 'package:flutter/material.dart';

import 'app.dart';
import 'desk.dart';
import 'home.dart';
import 'lang.dart';
import 'pages.dart';
import 'plat.dart';
import 'ui.dart';

Future<void> main(List<String> args) async {
  WidgetsFlutterBinding.ensureInitialized();
  // 어디에서도 처리하지 못한 오류는 기록하고 앱은 계속 돕니다.
  FlutterError.onError = (d) => logError(d.exceptionAsString(), d.stack);
  PlatformDispatcher.instance.onError = (e, s) {
    logError(e, s);
    return true;
  };
  ErrorWidget.builder = (_) => Center(
        child: Padding(
          padding: const EdgeInsets.all(12),
          child: Text(tr('이 부분을 그리지 못했습니다.'), textDirection: TextDirection.ltr, textAlign: TextAlign.center, style: const TextStyle(fontFamily: 'Plex', fontSize: 13, color: Color(0xFF8A8A94), decoration: TextDecoration.none)),
        ),
      );
  try {
    await openDesk(args);
  } on Exception catch (e, s) {
    logError(e, s);
  }
  runApp(const Root());
}

class Root extends StatefulWidget {
  const Root({super.key});

  @override
  State<Root> createState() => _RootState();
}

class _RootState extends State<Root> {
  final app = App();
  final nav = GlobalKey<NavigatorState>();
  late final AppLifecycleListener life;
  late final desk = Desk(app, _mayQuit);

  @override
  void initState() {
    super.initState();
    life = AppLifecycleListener(onExitRequested: () async => await _mayQuit() ? AppExitResponse.exit : AppExitResponse.cancel);
    desk.start();
  }

  /// 엔진도 함께 꺼지므로, 받는 중이면 창을 닫기 전에 묻습니다.
  Future<bool> _mayQuit() async {
    final n = app.items.where((i) => ['down', 'parse', 'wait'].contains(i.st)).length;
    if (!app.local || n == 0) return true;
    var ok = false;
    await notice(nav.currentContext!, icon: 'alert', title: tr('받는 중인 파일이 {n}개 있습니다', {'n': n}), text: tr('앱을 닫으면 다운로드도 멈춥니다.'), ok: tr('닫기'), danger: true, onOk: () => ok = true);
    return ok;
  }

  @override
  void dispose() {
    life.dispose();
    desk.dispose();
    app.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => ListenableBuilder(
        listenable: app,
        builder: (context, _) => MaterialApp(
          navigatorKey: nav,
          title: app.title,
          debugShowCheckedModeBanner: false,
          theme: ThemeData(
            useMaterial3: true,
            fontFamily: 'Plex',
            brightness: app.pal.light ? Brightness.light : Brightness.dark,
            scaffoldBackgroundColor: app.pal.bg,
            splashFactory: NoSplash.splashFactory,
            highlightColor: Colors.transparent,
          ),
          builder: (context, child) => DeskFrame(app: app, child: child!),
          home: Shell(app: app, desk: desk),
        ),
      );
}

const _toastBg = Color(0xFF171717);
const _toastInk = Color(0xFFFFFAF0);
Color _kindColor(String k) => switch (k) { 'ok' => const Color(0xFF7EE2A0), 'fail' => const Color(0xFFFFB067), _ => const Color(0xFF8ECBFF) };
String _kindIcon(String k) => switch (k) { 'ok' => 'check', 'fail' => 'alert', 'busy' => 'retry', _ => 'info' };

class Shell extends StatelessWidget {
  const Shell({super.key, required this.app, required this.desk});
  final App app;
  final Desk desk;

  @override
  Widget build(BuildContext context) {
    final p = app.pal, mob = isMob(context);
    if (!app.ready || app.base.isEmpty || app.bootError.isNotEmpty || !app.logged) {
      return Scaffold(
        backgroundColor: p.bg,
        body: Stack(children: [
          Center(
            child: !app.ready
                ? Column(mainAxisSize: MainAxisSize.min, children: [
                    const SizedBox(width: 22, height: 22, child: CircularProgressIndicator(strokeWidth: 2.5, color: hit)),
                    if (hasEngine && app.base.isEmpty) Padding(padding: const EdgeInsets.only(top: 14), child: Text(tr('다운로드 엔진을 켜는 중입니다.'), style: ts(13, p.soft))),
                  ])
                : app.bootError.isNotEmpty
                    ? Column(mainAxisSize: MainAxisSize.min, children: [
                        Ico('alert', size: 22, color: stColor('fail', p), spot: stColor('fail', p)),
                        const SizedBox(height: 8),
                        ConstrainedBox(constraints: const BoxConstraints(maxWidth: 420), child: Text(app.bootError, textAlign: TextAlign.center, style: ts(13, p.ink, h: 1.5))),
                        const SizedBox(height: 10),
                        Btn(tr('다시 연결'), pal: p, icon: 'retry', onTap: app.retry),
                        if (hasEngine && app.base.isEmpty) ...[
                          const SizedBox(height: 8),
                          Btn(tr('기록 보기'), pal: p, icon: 'note', onTap: () => app.tell(revealLog())),
                        ],
                        if (installed && app.base.isNotEmpty) ...[
                          const SizedBox(height: 8),
                          Btn(tr(hasEngine ? '이 PC에서 받기' : '서버 주소 바꾸기'), pal: p, icon: 'link', onTap: app.useLocal),
                        ],
                      ])
                    : app.base.isEmpty
                        ? ServerPage(app: app)
                        : LoginPage(app: app),
          ),
          if (app.toast != null) Positioned(left: 16, right: 16, bottom: 24, child: Center(child: _Pill(children: [Flexible(child: Text(app.toast!.text, style: ts(13, _toastInk, h: 1.45)))]))),
        ]),
      );
    }
    final page = switch (app.view) { 'dash' => DashPage(app: app), 'proxy' => ProxyPage(app: app), 'set' => SetPage(app: app, desk: desk), _ => Home(app: app) };
    final body = AnimatedSwitcher(
      duration: const Duration(milliseconds: 240),
      switchInCurve: Curves.easeOutCubic,
      transitionBuilder: (child, a) => FadeTransition(opacity: a, child: SlideTransition(position: Tween(begin: const Offset(0, .012), end: Offset.zero).animate(a), child: child)),
      child: KeyedSubtree(key: ValueKey(app.view), child: page),
    );
    // 답을 기다리는 카드는 떠 있지 않고 본문 위에 자리를 차지합니다. 그래야 단추를 가리지 않습니다.
    final asks = AnimatedSize(
      duration: const Duration(milliseconds: 200),
      curve: Curves.easeOutCubic,
      alignment: Alignment.topCenter,
      child: Column(mainAxisSize: MainAxisSize.min, children: [
        const SizedBox(width: double.infinity),
        if (app.afterIn != null)
          _Ask(
            icon: const Ico('timer', size: 20, color: _toastInk),
            title: '${tr(afters[app.after]!)} · ${tr('{n}초 뒤', {'n': app.afterIn!})}',
            text: tr('다운로드가 모두 끝났습니다.'),
            no: tr('취소'),
            onNo: app.cancelAfter,
          ),
        if (app.offer.isNotEmpty)
          _Ask(
            icon: HostIcon(hostOf(app.offer.first).split('.').reversed.elementAtOrNull(1) ?? '', size: 34),
            title: tr('다운로드 링크 {n}개를 찾았습니다', {'n': app.offer.length}),
            text: app.offer.first,
            yes: tr('받기'),
            onYes: app.takeOffer,
            no: tr('닫기'),
            onNo: () => app.set(() => app.offer = []),
          ),
      ]),
    );
    final main = Column(children: [asks, Expanded(child: body)]);
    final meter = app.auditing;
    // 홈에서는 쪽 번호를 가리지 않게 그 위로 올립니다.
    final home = app.view == 'home';
    final lift = mob ? (home ? 132.0 : 78.0) : (home ? 78.0 : 28.0);
    return Scaffold(
      backgroundColor: p.bg,
      body: AnimatedContainer(
        duration: const Duration(milliseconds: 350),
        color: p.bg,
        child: SafeArea(
          child: Stack(children: [
            Padding(
              padding: EdgeInsets.all(mob ? 12 : 18),
              child: mob
                  ? Column(children: [Expanded(child: main), const SizedBox(height: 10), Dock(app: app, mob: true)])
                  : Row(children: [Dock(app: app, mob: false), const SizedBox(width: 18), Expanded(child: main)]),
            ),
            if (app.inbox) Positioned(left: mob ? 12 : 112, right: mob ? 12 : null, bottom: mob ? 78 : 18, child: Inbox(app: app, width: mob ? null : 360)),
            if (meter != null)
              Positioned(
                left: 0,
                right: 0,
                bottom: lift,
                child: Center(
                  child: _Pill(children: [
                    SizedBox(width: 22, height: 22, child: CircularProgressIndicator(value: meter.total == 0 ? null : meter.done / meter.total, strokeWidth: 2.5, color: hit, backgroundColor: const Color(0x29FFFAF0), strokeCap: StrokeCap.round)),
                    const SizedBox(width: 10),
                    Text(tr('링크 검수 중'), style: ts(13, _toastInk)),
                    const SizedBox(width: 10),
                    Text('${meter.done} / ${meter.total}', style: ts(13, const Color(0x9EFFFAF0), num: true)),
                  ]),
                ),
              ),
            Positioned(
              left: 16,
              right: 16,
              bottom: lift + (meter != null ? 52 : 0),
              child: IgnorePointer(
                child: AnimatedSwitcher(
                  duration: const Duration(milliseconds: 180),
                  transitionBuilder: (child, a) => FadeTransition(opacity: a, child: SlideTransition(position: Tween(begin: const Offset(0, .35), end: Offset.zero).animate(a), child: child)),
                  child: app.toast == null
                      ? const SizedBox.shrink()
                      : Center(
                          key: ValueKey(app.toastSeq),
                          child: Semantics(
                            liveRegion: true,
                            child: _Pill(children: [
                              app.toast!.kind == 'busy'
                                  ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2, color: Color(0xFF8ECBFF)))
                                  : Ico(_kindIcon(app.toast!.kind), size: 17, color: _kindColor(app.toast!.kind), spot: _kindColor(app.toast!.kind)),
                              const SizedBox(width: 8),
                              Flexible(child: Text(app.toast!.text, style: ts(13, _toastInk, h: 1.45))),
                            ]),
                          ),
                        ),
                ),
              ),
            ),
          ]),
        ),
      ),
    );
  }
}

class _Pill extends StatelessWidget {
  const _Pill({required this.children});
  final List<Widget> children;

  @override
  Widget build(BuildContext context) => Container(
        constraints: const BoxConstraints(maxWidth: 440),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
        decoration: BoxDecoration(color: _toastBg, borderRadius: BorderRadius.circular(12), boxShadow: const [BoxShadow(color: Color(0x47000000), blurRadius: 24, offset: Offset(0, 8))]),
        child: Row(mainAxisSize: MainAxisSize.min, children: children),
      );
}

/// 본문 위에서 답을 기다리는 카드입니다.
class _Ask extends StatelessWidget {
  const _Ask({required this.icon, required this.title, required this.text, required this.no, required this.onNo, this.yes, this.onYes});
  final Widget icon;
  final String title, text, no;
  final String? yes;
  final VoidCallback onNo;
  final VoidCallback? onYes;

  Widget _btn(String t, VoidCallback on, bool main) => Padding(
        padding: const EdgeInsets.only(left: 6),
        child: Press(
          onTap: on,
          child: Container(
            height: 34,
            padding: const EdgeInsets.symmetric(horizontal: 13),
            decoration: BoxDecoration(color: main ? hit : const Color(0x24FFFAF0), borderRadius: BorderRadius.circular(10)),
            child: Center(widthFactor: 1, child: Text(t, style: ts(13, main ? deep : _toastInk, w: FontWeight.w700))),
          ),
        ),
      );

  @override
  Widget build(BuildContext context) => Container(
        margin: const EdgeInsets.only(bottom: 10),
        padding: const EdgeInsets.fromLTRB(14, 12, 12, 12),
        decoration: BoxDecoration(color: _toastBg, borderRadius: BorderRadius.circular(14)),
        child: Row(children: [
          icon,
          const SizedBox(width: 12),
          Expanded(
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Text(title, maxLines: 2, overflow: TextOverflow.ellipsis, style: ts(13, _toastInk, w: FontWeight.w700, h: 1.35)),
              Text(text, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(11.5, const Color(0x9EFFFAF0), h: 1.45)),
            ]),
          ),
          _btn(no, onNo, false),
          if (yes != null) _btn(yes!, onYes!, true),
        ]),
      );
}

/// 왼쪽 독입니다. 폰에서는 아래 막대가 됩니다.
class Dock extends StatelessWidget {
  const Dock({super.key, required this.app, required this.mob});
  final App app;
  final bool mob;

  @override
  Widget build(BuildContext context) {
    final p = app.pal;
    const menu = [('home', '홈', 'down'), ('dash', '대시보드', 'apps'), ('proxy', '프록시', 'net'), ('set', '설정', 'slide')];
    final items = <Widget>[
      for (final m in menu) _item(tr(m.$2), m.$3, app.view == m.$1, app.dots.contains(m.$1), () => app.go(m.$1), logo: m.$1 == 'home'),
      if (!mob) const Spacer(),
      _item(tr('알림'), 'bell', app.inbox, app.unread > 0, () => app.set(() {
            app.inbox = !app.inbox;
            app.unread = 0;
          })),
      if (!mob)
        Padding(
          padding: const EdgeInsets.only(top: 4, bottom: 6),
          child: Column(children: [
            Container(width: 8, height: 8, decoration: BoxDecoration(color: app.online ? p.good : bad, shape: BoxShape.circle)),
            const SizedBox(height: 4),
            Text(tr(app.online ? '연결됨' : '끊김'), style: ts(10.5, p.soft)),
          ]),
        ),
    ];
    return Box(
      pal: p,
      radius: mob ? 15 : 16,
      child: mob
          ? SizedBox(height: 56, child: Row(children: [for (final w in items) Expanded(child: w)]))
          : SizedBox(width: 76, child: Padding(padding: const EdgeInsets.symmetric(vertical: 12), child: Column(children: items))),
    );
  }

  Widget _item(String label, String icon, bool hot, bool dot, VoidCallback onTap, {bool logo = false}) {
    final p = app.pal;
    final w = mob ? 32.0 : 38.0, h = mob ? 23.0 : 28.0;
    final mark = logo
        ? Container(
            width: mob ? 27 : 34,
            height: mob ? 19 : 23,
            decoration: BoxDecoration(color: hit, border: Border.all(color: deep, width: 2), borderRadius: BorderRadius.circular(7)),
            alignment: Alignment.center,
            child: Ico('down', size: mob ? 11 : 13, color: deep, spot: deep),
          )
        : AnimatedContainer(
            duration: const Duration(milliseconds: 150),
            width: w,
            height: h,
            decoration: BoxDecoration(color: hot && mob ? p.ink : Colors.transparent, borderRadius: BorderRadius.circular(9)),
            alignment: Alignment.center,
            child: Ico(icon, size: mob ? 16 : 19, color: hot ? p.bg : p.ink, spot: hot ? const Color(0xFFC47C00) : hit),
          );
    return Press(
      onTap: onTap,
      label: label,
      scale: .92,
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 150),
        width: mob ? null : 60,
        height: mob ? 56 : 60,
        margin: mob ? null : const EdgeInsets.symmetric(vertical: 4),
        decoration: BoxDecoration(color: hot && !mob ? p.ink : Colors.transparent, borderRadius: BorderRadius.circular(14)),
        child: Column(mainAxisAlignment: MainAxisAlignment.center, children: [
          Stack(clipBehavior: Clip.none, children: [
            SizedBox(width: w, height: h, child: Center(child: mark)),
            if (dot)
              Positioned(
                right: -3,
                top: -3,
                child: Container(width: 8, height: 8, decoration: BoxDecoration(color: hit, shape: BoxShape.circle, border: Border.all(color: p.card, width: 1.5))),
              ),
          ]),
          SizedBox(height: mob ? 1 : 2),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 3),
            child: FittedBox(fit: BoxFit.scaleDown, child: Text(label, maxLines: 1, style: ts(mob ? 10 : 11.5, hot && !mob ? p.bg : p.ink, w: hot ? FontWeight.w700 : FontWeight.w500))),
          ),
        ]),
      ),
    );
  }
}

/// 지난 알림을 모아 둔 자리입니다.
class Inbox extends StatelessWidget {
  const Inbox({super.key, required this.app, this.width});
  final App app;
  final double? width;

  @override
  Widget build(BuildContext context) => Container(
        width: width,
        padding: const EdgeInsets.all(8),
        decoration: BoxDecoration(color: _toastBg, borderRadius: BorderRadius.circular(16), boxShadow: const [BoxShadow(color: Color(0x59000000), blurRadius: 28, offset: Offset(0, 8))]),
        child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.stretch, children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(10, 6, 10, 8),
            child: Row(children: [
              Text(tr('알림'), style: ts(13, const Color(0x9EFFFAF0), w: FontWeight.w700)),
              const Spacer(),
              Press(onTap: () => app.set(app.log.clear), child: Text(tr('전체 삭제'), style: ts(13, const Color(0xFF8ECBFF)))),
            ]),
          ),
          ConstrainedBox(
            constraints: const BoxConstraints(maxHeight: 320),
            child: SingleChildScrollView(
              child: Column(children: [
                if (app.log.isEmpty) Blank('bell', tr('새 알림이 없습니다.'), pal: pals[1], small: true, hint: tr('완료, 실패, 검수 결과가 여기에 쌓입니다.')),
                for (final n in app.log)
                  Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                    child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
                      Padding(padding: const EdgeInsets.only(top: 1), child: Ico(_kindIcon(n.kind), size: 17, color: _kindColor(n.kind), spot: _kindColor(n.kind))),
                      const SizedBox(width: 10),
                      Expanded(child: Text(n.text, style: ts(13, _toastInk, h: 1.45))),
                      const SizedBox(width: 8),
                      Text(n.at, style: ts(11.5, const Color(0x80FFFAF0), num: true)),
                    ]),
                  ),
              ]),
            ),
          ),
        ]),
      );
}
