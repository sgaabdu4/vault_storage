import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';

/// The path of each file that [task] touches, in order, once for each `File` it makes.
Future<List<String>> filesTouchedIn(AsyncCallback task) async {
  final paths = <String>[];
  await IOOverrides.runZoned(
    task,
    createFile: (path) {
      paths.add(path);
      return _realFile(path);
    },
  );
  return paths;
}

/// Counts the bytes that [task] reads through [File.openSync]. Another way to read throws.
int bytesReadIn(VoidCallback task) {
  final counter = _Counter();
  IOOverrides.runZoned(task, createFile: (path) => _CountedFile(_realFile(path), counter));
  return counter.bytes;
}

File _realFile(String path) => Zone.root.run(() => File(path));

class _Counter {
  int bytes = 0;
}

class _CountedFile extends Fake implements File {
  _CountedFile(this._file, this._counter);

  final File _file;
  final _Counter _counter;

  @override
  String get path => _file.path;

  @override
  bool existsSync() => _file.existsSync();

  @override
  int lengthSync() => _file.lengthSync();

  @override
  File renameSync(String newPath) => _file.renameSync(newPath);

  @override
  RandomAccessFile openSync({FileMode mode = .read}) =>
      _CountedReader(_file.openSync(mode: mode), _counter);
}

class _CountedReader extends Fake implements RandomAccessFile {
  _CountedReader(this._reader, this._counter);

  final RandomAccessFile _reader;
  final _Counter _counter;

  @override
  Uint8List readSync(int count) {
    final bytes = _reader.readSync(count);
    _counter.bytes += bytes.length;
    return bytes;
  }

  @override
  void closeSync() => _reader.closeSync();
}
