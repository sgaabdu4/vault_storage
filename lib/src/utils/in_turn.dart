import 'dart:async';

import 'package:flutter/foundation.dart' show AsyncCallback;

/// Runs tasks one after another, also after one that failed.
class InTurn {
  final List<Completer<void>> _running = [];

  Future<void> run(AsyncCallback task) async {
    final before = _running.lastOrNull;
    final done = Completer<void>();
    _running.add(done);
    try {
      await before?.future;
      await task();
    } finally {
      _running.remove(done);
      done.complete();
    }
  }
}
