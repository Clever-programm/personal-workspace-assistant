/// Очередь озвучки: один `speech_chunk` за раз, без наложения.
class SpeechQueue {
  SpeechQueue(this.speak);

  final Future<void> Function(String text) speak;
  final List<String> _pending = [];
  bool _busy = false;

  Future<void> enqueue(String text) {
    final spoken = text.trim();
    if (spoken.isEmpty) {
      return Future<void>.value();
    }
    _pending.add(spoken);
    return _drain();
  }

  Future<void> _drain() async {
    if (_busy) {
      return;
    }
    _busy = true;
    try {
      while (_pending.isNotEmpty) {
        final next = _pending.removeAt(0);
        await speak(next);
      }
    } finally {
      _busy = false;
      if (_pending.isNotEmpty) {
        await _drain();
      }
    }
  }
}
