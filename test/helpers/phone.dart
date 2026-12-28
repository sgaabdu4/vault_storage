import 'dart:io';
import 'dart:math';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:hive_ce_flutter/hive_flutter.dart';
import 'package:vault_storage/src/constants/storage_keys.dart';
import 'package:vault_storage/src/interface/i_secure_key_store.dart';
import 'package:vault_storage/src/storage/file_operations.dart';
import 'package:vault_storage/src/storage/uuid_id_generator.dart';
import 'package:vault_storage/src/vault_storage_impl.dart';

/// Waits for less than a timer can, while other code goes on.
Future<void> shortPause(int microseconds) async {
  final watch = Stopwatch()..start();
  while (watch.elapsedMicroseconds < microseconds) {
    await Future<void>.delayed(.zero);
  }
}

/// A phone in memory: its key store, and a folder with the files of the storage.
final class Phone implements ISecureKeyStore {
  Phone(this.folder);

  /// A phone with an empty folder that goes away after the test.
  static Future<Phone> create() async {
    TestWidgetsFlutterBinding.ensureInitialized();
    final phone = Phone(await Directory.systemTemp.createTemp('vault_phone_'));
    final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    const paths = MethodChannel('plugins.flutter.io/path_provider');
    messenger.setMockMethodCallHandler(paths, (_) async {
      await phone.pauseUpTo(2000);
      return phone.folder.path;
    });
    addTearDown(() async {
      await Hive.close();
      messenger.setMockMethodCallHandler(paths, null);
      await phone.folder.delete(recursive: true);
    });
    return phone;
  }

  final Directory folder;
  final Map<String, String> keys = {};

  /// Thrown by each read, as by a key store that is locked.
  Exception? readFailure;

  /// Thrown by each write.
  Exception? writeFailure;

  Random? _chance;

  /// From now on answers take a random time, as on a real phone, the same in each run of [seed].
  void answerSlowly(int seed) => _chance = .new(seed);

  /// Nothing to wait for, unless the phone answers slowly.
  Future<void> pauseUpTo(int microseconds) => shortPause(_chance?.nextInt(microseconds) ?? 0);

  String? get masterKey => keys[StorageKeys.secureKey];

  @override
  Future<String?> read({required String key}) async {
    await pauseUpTo(1000);
    if (readFailure case final failure?) return Future.error(failure);
    return keys[key];
  }

  @override
  Future<void> write({required String key, required String? value}) async {
    await pauseUpTo(1000);
    if (writeFailure case final failure?) return Future.error(failure);
    if (value != null) keys[key] = value;
  }

  @override
  Future<void> delete({required String key}) async => keys.remove(key);

  /// What a stop of the app at this moment leaves on the phone.
  ({Map<String, List<int>> files, Map<String, String> keys}) snapshot() =>
      (files: contents(), keys: {...keys});

  /// Puts the phone back to [moment], while the storage is closed.
  void restore(({Map<String, List<int>> files, Map<String, String> keys}) moment) {
    for (final name in contents().keys) {
      file(name).deleteSync();
    }
    for (final MapEntry(key: name, value: bytes) in moment.files.entries) {
      file(name).writeAsBytesSync(bytes);
    }
    keys
      ..clear()
      ..addAll(moment.keys);
  }

  /// The storage as an app creates it, before its start.
  VaultStorageImpl storage({bool startEmptyIfKeyIsLost = false, String? folder = 'hive'}) =>
      VaultStorageImpl(
        secureStorage: this,
        uuid: const UuidIdGenerator(),
        fileOperations: FileOperations(),
        storageDirectory: folder,
        customBoxes: const [.new(name: 'Own_Box', encrypted: true)],
        startEmptyIfKeyIsLost: startEmptyIfKeyIsLost,
      );

  /// Closes what is open and starts the app again.
  Future<VaultStorageImpl> restart({bool startEmptyIfKeyIsLost = false}) async {
    await Hive.close();
    final started = storage(startEmptyIfKeyIsLost: startEmptyIfKeyIsLost);
    await started.init();
    return started;
  }

  /// The path of each file in the documents folder and below it.
  List<String> allFiles() => [
    for (final file in folder.listSync(recursive: true).whereType<File>()) file.path,
  ];

  File file(String name) => File('${folder.path}/hive/$name');

  /// The files of the storage with their bytes, without locks and empty files.
  Map<String, List<int>> contents() {
    final hive = Directory('${folder.path}/hive');
    return {
      for (final entry in hive.listSync().whereType<File>())
        if (!entry.path.endsWith('.lock') && entry.lengthSync() > 0)
          entry.uri.pathSegments.last: entry.readAsBytesSync(),
    };
  }
}
