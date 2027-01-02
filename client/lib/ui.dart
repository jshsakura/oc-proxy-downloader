import 'dart:async';
import 'dart:math';

import 'package:flutter/material.dart';
import 'package:flutter_svg/flutter_svg.dart';

import 'app.dart';
import 'icons.dart';

const _hosts = {'1fichier', 'akirabox', 'bowfile', 'bunkr', 'buzzheavier', 'clickndownload', 'clicknupload', 'datanodes', 'datavaults', 'doodrive', 'filekeeper', 'frdl', 'gofile', 'googledrive', 'mediafire', 'mega', 'megaup', 'mixdrop', 'multiup', 'ouo', 'pixeldrain', 'rapidgator', 'rootz', 'sendcm', 'sendnow', 'teraboxapp', 'tusfiles', 'vikingfile'};

String _hex(Color c) => '#${(c.toARGB32() & 0xFFFFFF).toRadixString(16).padLeft(6, '0')}';

/// 먹선 한 줄과 버터색 한 조각으로 된 아이콘입니다.
class Ico extends StatelessWidget {
  const Ico(this.name, {super.key, this.size = 18, required this.color, this.spot = hit});
  final String name;
  final double size;
  final Color color, spot;

  @override
  Widget build(BuildContext context) {
    final ink = _hex(color), sp = _hex(spot);
    final p = (icP[name] ?? '').replaceAll('INK', ink).replaceAll('SPOT', sp);
    final s = (icS[name] ?? '').replaceAll('INK', ink).replaceAll('SPOT', sp);
    return SvgPicture.string(
      '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="$ink" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">$p<g stroke="$sp" stroke-width="2.3">$s</g></svg>',
      width: size,
      height: size,
    );
  }
}

bool isMob(BuildContext c) => MediaQuery.sizeOf(c).width < 700;

TextStyle ts(double size, Color color, {FontWeight w = FontWeight.w500, bool num = false, double? h}) => TextStyle(
      fontFamily: 'Plex',
      fontSize: size,
      fontWeight: w,
      color: color,
      height: h,
      letterSpacing: num ? -size * .03 : 0,
      fontFeatures: num ? const [FontFeature.tabularFigures()] : null,
    );

/// 누르면 살짝 줄어드는 단추입니다.
class Press extends StatefulWidget {
  const Press({super.key, required this.child, this.onTap, this.label, this.scale = .95});
  final Widget child;
  final VoidCallback? onTap;
  final String? label;
  final double scale;

  @override
  State<Press> createState() => _PressState();
}

class _PressState extends State<Press> {
  bool down = false;

  @override
  Widget build(BuildContext context) => Semantics(
        button: true,
        label: widget.label,
        child: MouseRegion(
          cursor: widget.onTap == null ? MouseCursor.defer : SystemMouseCursors.click,
          child: GestureDetector(
            behavior: HitTestBehavior.opaque,
            onTapDown: (_) => setState(() => down = true),
            onTapCancel: () => setState(() => down = false),
            onTapUp: (_) => setState(() => down = false),
            onTap: widget.onTap,
            child: AnimatedScale(scale: down ? widget.scale : 1, duration: const Duration(milliseconds: 110), child: widget.child),
          ),
        ),
      );
}

/// 테두리 없는 둥근 타일입니다.
class Box extends StatelessWidget {
  const Box({super.key, required this.pal, required this.child, this.color, this.radius = 12, this.padding});
  final Pal pal;
  final Widget child;
  final Color? color;
  final double radius;
  final EdgeInsets? padding;

  @override
  Widget build(BuildContext context) => AnimatedContainer(
        duration: const Duration(milliseconds: 350),
        clipBehavior: Clip.antiAlias,
        padding: padding,
        decoration: BoxDecoration(color: color ?? pal.card, borderRadius: BorderRadius.circular(radius)),
        child: child,
      );
}

/// 동그란 아이콘 단추입니다.
class Round extends StatelessWidget {
  const Round(this.icon, {super.key, required this.pal, this.onTap, this.label, this.size = 30, this.solid = false, this.turn = 0});
  final String icon;
  final Pal pal;
  final VoidCallback? onTap;
  final String? label;
  final double size, turn;
  final bool solid;

  @override
  Widget build(BuildContext context) => label == null ? _button() : Tooltip(message: label!, waitDuration: const Duration(milliseconds: 400), excludeFromSemantics: true, child: _button());

  Widget _button() => Press(
        onTap: onTap,
        label: label,
        scale: .88,
        child: Container(
          width: size,
          height: size,
          decoration: BoxDecoration(color: solid ? pal.ink : pal.up, borderRadius: BorderRadius.circular(size * .28)),
          alignment: Alignment.center,
          child: Transform.rotate(angle: turn * 6.283185, child: Ico(icon, size: size * .46, color: solid ? pal.bg : pal.ink, spot: solid ? pal.bg : hit)),
        ),
      );
}

/// 자리가 모자라면 가운데를 줄입니다. 파일 이름은 끝의 버전과 확장자가 보여야 구분됩니다.
class MidText extends StatelessWidget {
  const MidText(this.text, this.style, {super.key});
  final String text;
  final TextStyle style;
  static final _memo = <(String, int), String>{};

  String _fit(double width) {
    final tp = TextPainter(textDirection: TextDirection.ltr, maxLines: 1);
    bool ok(String s) {
      tp.text = TextSpan(text: s, style: style);
      tp.layout();
      return tp.width <= width;
    }

    if (ok(text)) return text;
    final c = text.characters.toList();
    var lo = 2, hi = c.length - 1, best = '…';
    while (lo <= hi) {
      final n = (lo + hi) ~/ 2, tail = min(n - 1, max(12, (n * .45).floor()));
      final s = '${c.take(n - tail).join()}…${c.skip(c.length - tail).join()}';
      if (ok(s)) {
        best = s;
        lo = n + 1;
      } else {
        hi = n - 1;
      }
    }
    tp.dispose();
    return best;
  }

  @override
  Widget build(BuildContext context) => LayoutBuilder(builder: (_, box) {
        if (_memo.length > 800) _memo.clear();
        final s = _memo.putIfAbsent((text, box.maxWidth.floor()), () => _fit(box.maxWidth));
        return Text(s, maxLines: 1, softWrap: false, overflow: TextOverflow.clip, semanticsLabel: text, style: style);
      });
}

/// 작은 라벨입니다.
class Tag extends StatelessWidget {
  const Tag(this.text, {super.key, required this.pal, this.icon});
  final String text;
  final Pal pal;
  final String? icon;

  @override
  Widget build(BuildContext context) => Container(
        height: 19,
        padding: const EdgeInsets.symmetric(horizontal: 6),
        decoration: BoxDecoration(color: pal.up, borderRadius: BorderRadius.circular(6)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (icon != null) ...[Ico(icon!, size: 11, color: pal.ink), const SizedBox(width: 3)],
          Text(text, style: ts(11, pal.ink, w: FontWeight.w700, num: true)),
        ]),
      );
}

/// 쉽캣 탭입니다. 고른 것만 면과 테두리가 생기고 끝에 상태 점이 붙습니다.
class TabChip extends StatelessWidget {
  const TabChip(this.text, {super.key, required this.pal, required this.on, this.count, this.dot, this.onTap, this.tight = false});
  final bool tight;
  final String text;
  final Pal pal;
  final bool on;
  final int? count;
  final Color? dot;
  final VoidCallback? onTap;

  @override
  Widget build(BuildContext context) => Press(
        onTap: onTap,
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 150),
          height: tight ? 32 : 36,
          padding: EdgeInsets.symmetric(horizontal: tight ? 9 : 13),
          decoration: BoxDecoration(
            color: on ? pal.card : Colors.transparent,
            border: Border.all(color: on ? pal.up : Colors.transparent),
            borderRadius: BorderRadius.circular(12),
          ),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            Text(text, style: ts(13, on ? pal.ink : pal.soft, w: FontWeight.w700)),
            if (count != null) ...[const SizedBox(width: 6), Text('$count', style: ts(11, pal.soft, w: FontWeight.w700, num: true))],
            if (dot != null) ...[const SizedBox(width: 6), Container(width: 6, height: 6, decoration: BoxDecoration(color: dot, shape: BoxShape.circle))],
          ]),
        ),
      );
}

/// 켜고 끄는 스위치입니다.
class Toggle extends StatelessWidget {
  const Toggle({super.key, required this.pal, required this.on, required this.onTap, required this.label});
  final Pal pal;
  final bool on;
  final VoidCallback onTap;
  final String label;

  @override
  Widget build(BuildContext context) => Semantics(
        toggled: on,
        label: label,
        child: GestureDetector(
          onTap: onTap,
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 200),
            width: 38,
            height: 22,
            padding: const EdgeInsets.all(3),
            decoration: BoxDecoration(color: on ? const Color(0xFF1F9D62) : pal.up, borderRadius: BorderRadius.circular(22)),
            child: AnimatedAlign(
              duration: const Duration(milliseconds: 250),
              curve: Curves.easeOutBack,
              alignment: on ? Alignment.centerRight : Alignment.centerLeft,
              child: Container(width: 16, height: 16, decoration: const BoxDecoration(color: Colors.white, shape: BoxShape.circle)),
            ),
          ),
        ),
      );
}

/// 글자 단추입니다.
class Btn extends StatelessWidget {
  const Btn(this.text, {super.key, required this.pal, this.onTap, this.icon});
  final String text;
  final Pal pal;
  final VoidCallback? onTap;
  final String? icon;

  @override
  Widget build(BuildContext context) => Press(
        onTap: onTap,
        child: Container(
          height: 36,
          padding: const EdgeInsets.symmetric(horizontal: 14),
          decoration: BoxDecoration(color: pal.up, borderRadius: BorderRadius.circular(9)),
          child: Row(mainAxisSize: MainAxisSize.min, children: [
            if (icon != null) ...[Ico(icon!, size: 14, color: pal.ink), const SizedBox(width: 6)],
            Text(text, style: ts(13, pal.ink, w: FontWeight.w700)),
          ]),
        ),
      );
}

const stLabel = {'down': '다운로드중', 'parse': '파싱 중', 'wait': '대기중', 'fail': '실패', 'stop': '정지됨', 'done': '완료'};
const stIcon = {'down': 'down', 'parse': 'find', 'wait': 'clock', 'fail': 'alert', 'stop': 'pause', 'done': 'check'};
Color stColor(String st, Pal p) => switch (st) {
      'down' || 'parse' => p.light ? const Color(0xFF8F5A00) : hit,
      'done' => p.good,
      'fail' => p.light ? const Color(0xFFB5322A) : bad,
      _ => p.soft,
    };

/// 호스트의 파비콘입니다. 그림이 없는 호스트는 이름에서 정한 색과 첫 글자로 채웁니다.
class HostIcon extends StatelessWidget {
  const HostIcon(this.host, {super.key, this.size = 34});
  final String host;
  final double size;

  @override
  Widget build(BuildContext context) {
    final key = host.toLowerCase().replaceAll(RegExp('[^a-z0-9]'), '');
    final box = BorderRadius.circular(size * .29);
    if (_hosts.contains(key)) {
      return Container(
        width: size,
        height: size,
        padding: EdgeInsets.all(size * .16),
        decoration: BoxDecoration(color: Colors.white, borderRadius: box),
        child: Image.asset('assets/hosts/$key.png', filterQuality: FilterQuality.medium),
      );
    }
    final hue = key.codeUnits.fold<int>(7, (a, c) => (a * 31 + c) % 360).toDouble();
    return Container(
      width: size,
      height: size,
      alignment: Alignment.center,
      decoration: BoxDecoration(color: HSLColor.fromAHSL(1, hue, .45, .42).toColor(), borderRadius: box),
      child: Text(key.isEmpty ? '?' : key[0].toUpperCase(), style: ts(size * .46, Colors.white, w: FontWeight.w700, h: 1)),
    );
  }
}

/// 눌러서 고르는 단추입니다.
Widget menu(Pal p, String cur, List<String> opts, ValueChanged<int> on, {String? icon, Color? back, double maxWidth = 260, bool mini = false}) => PopupMenuButton<int>(
      tooltip: mini ? cur : '',
      color: p.up,
      padding: EdgeInsets.zero,
      constraints: const BoxConstraints(maxHeight: 420, minWidth: 120, maxWidth: 460),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
      onSelected: on,
      itemBuilder: (_) => [for (var i = 0; i < opts.length; i++) PopupMenuItem(value: i, height: 40, child: Text(opts[i], style: ts(13, p.ink, w: opts[i] == cur ? FontWeight.w700 : FontWeight.w500)))],
      child: Container(
        height: 36,
        constraints: BoxConstraints(maxWidth: maxWidth),
        padding: EdgeInsets.symmetric(horizontal: mini ? 10 : 13),
        decoration: BoxDecoration(color: back ?? p.card, borderRadius: BorderRadius.circular(12)),
        child: Row(mainAxisSize: MainAxisSize.min, children: [
          if (icon != null) ...[Ico(icon, size: mini ? 16 : 14, color: mini ? p.ink : p.soft), if (!mini) const SizedBox(width: 7)],
          if (!mini) ...[
            Flexible(child: Text(cur, maxLines: 1, overflow: TextOverflow.ellipsis, style: ts(12.5, p.ink, w: FontWeight.w700))),
            const SizedBox(width: 7),
            RotatedBox(quarterTurns: 2, child: Ico('up', size: 12, color: p.soft)),
          ],
        ]),
      ),
    );

/// 보여 줄 것이 없는 자리입니다. 아이콘과 까닭, 다음에 할 일을 함께 보여 줍니다.
class Blank extends StatelessWidget {
  const Blank(this.icon, this.title, {super.key, required this.pal, this.hint, this.acts = const [], this.small = false});
  final String icon, title;
  final String? hint;
  final Pal pal;
  final List<Widget> acts;
  final bool small;

  @override
  Widget build(BuildContext context) => Center(
        child: SingleChildScrollView(
          padding: EdgeInsets.symmetric(horizontal: 20, vertical: small ? 14 : 24),
          child: Column(mainAxisSize: MainAxisSize.min, children: [
            Container(
              width: small ? 44 : 72,
              height: small ? 44 : 72,
              decoration: BoxDecoration(color: pal.up, borderRadius: BorderRadius.circular(small ? 13 : 20)),
              alignment: Alignment.center,
              child: Ico(icon, size: small ? 21 : 34, color: pal.ink),
            ),
            SizedBox(height: small ? 10 : 16),
            Text(title, textAlign: TextAlign.center, style: ts(small ? 13 : 16, pal.ink, w: FontWeight.w700)),
            if (hint != null) ...[const SizedBox(height: 5), Text(hint!, textAlign: TextAlign.center, style: ts(small ? 12 : 13, pal.soft, h: 1.5))],
            if (acts.isNotEmpty) ...[const SizedBox(height: 16), Wrap(spacing: 8, runSpacing: 8, alignment: WrapAlignment.center, children: acts)],
          ]),
        ),
      );
}

/// 입력칸의 여백이나 아이콘을 눌러도 커서가 들어가게 합니다.
class FocusArea extends StatelessWidget {
  const FocusArea({super.key, required this.node, required this.child});
  final FocusNode node;
  final Widget child;

  @override
  Widget build(BuildContext context) => MouseRegion(
        cursor: SystemMouseCursors.text,
        child: GestureDetector(behavior: HitTestBehavior.opaque, onTap: node.requestFocus, child: child),
      );
}

/// 화면에 있는 모든 [Spin] 이 함께 쓰는 시계입니다. 도는 것이 없으면 멈춥니다.
class _Beat extends ChangeNotifier {
  Timer? _timer;
  int step = 0;

  @override
  void addListener(VoidCallback listener) {
    super.addListener(listener);
    _timer ??= Timer.periodic(const Duration(milliseconds: 125), (_) {
      step++;
      notifyListeners();
    });
  }

  @override
  void removeListener(VoidCallback listener) {
    super.removeListener(listener);
    if (hasListeners) return;
    _timer?.cancel();
    _timer = null;
  }
}

final _beat = _Beat();

/// 도는 표시입니다. 몇 시간씩 켜져 있으므로 초당 60번이 아니라 8번만, 그것도 이 자리만 다시 그립니다.
class Spin extends StatelessWidget {
  const Spin({super.key, required this.size, required this.color});
  final double size;
  final Color color;

  @override
  Widget build(BuildContext context) => RepaintBoundary(child: CustomPaint(size: Size.square(size), painter: _Arc(color)));
}

class _Arc extends CustomPainter {
  _Arc(this.color) : super(repaint: _beat);
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final w = size.width * .15;
    canvas.drawArc((Offset.zero & size).deflate(w / 2), _beat.step % 8 * pi / 4, pi * 1.4, false, Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = w
      ..strokeCap = StrokeCap.round);
  }

  @override
  bool shouldRepaint(_Arc old) => old.color != color;
}

/// 왼쪽에서 차오르는 막대입니다. 눈에 띄게 늘 때만 부드럽게 움직입니다.
class Grow extends StatefulWidget {
  const Grow(this.to, {super.key, required this.child});
  final double to;
  final Widget child;

  @override
  State<Grow> createState() => _GrowState();
}

class _GrowState extends State<Grow> {
  bool far = false;

  @override
  void didUpdateWidget(Grow old) {
    super.didUpdateWidget(old);
    if (old.to != widget.to) far = (old.to - widget.to).abs() > .04;
  }

  @override
  Widget build(BuildContext context) => AnimatedFractionallySizedBox(
        duration: Duration(milliseconds: far ? 500 : 0),
        alignment: Alignment.centerLeft,
        widthFactor: widget.to.clamp(0.0, 1.0),
        child: widget.child,
      );
}
