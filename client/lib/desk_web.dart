import 'package:flutter/widgets.dart';

import 'app.dart';

/// 웹에는 창, 트레이, 시스템 알림이 없어 모두 빈 동작입니다. 실제 동작은 desk_io.dart 에 있습니다.
const desktop = false;

Future<void> openDesk(List<String> args) async {}

class Desk {
  Desk(this.app, this.confirmQuit);
  final App app;
  final Future<bool> Function() confirmQuit;

  void start() {}
  void dispose() {}
  bool flag(String k) => false;
  void setFlag(String k, bool on) {}
  Future<void> update() async {}
}

class DeskFrame extends StatelessWidget {
  const DeskFrame({super.key, required this.app, required this.child});
  final App app;
  final Widget child;

  @override
  Widget build(BuildContext context) => child;
}
