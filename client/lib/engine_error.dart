/// 엔진을 켜지 못한 까닭입니다. 글은 lang.dart 의 한국어 문구입니다.
class EngineError implements Exception {
  const EngineError(this.text);
  final String text;
}
