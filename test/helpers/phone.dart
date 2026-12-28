import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:hive_ce_flutter/hive_flutter.dart';
import 'package:vault_storage/src/constants/storage_keys.dart';
import 'package:vault_storage/src/interface/i_secure_key_store.dart';
import 'package:vault_storage/src/storage/file_operations.dart';
import 'package:vault_storage/src/storage/uuid_id_generator.dart';
import 'package:vault_storage/src/vault_storage_impl.dart';

/// A phone in memory: its key store, and a folder with the files of the storage.
final class Phone implements ISecureKeyStore {
  Phone(this.folder);

  /// A phone with an empty folder that goes away after the test.
  static Future<Phone> create() async {
    TestWidgetsFlutterBinding.ensureInitialized();
    final phone = Phone(await Directory.systemTemp.createTemp('vault_phone_'));
    final messenger = TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger;
    const paths = MethodChannel('plugins.flutter.io/path_provider');
    messenger.setMockMethodCallHandler(paths, (_) async => phone.folder.path);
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

  String? get masterKey => keys[StorageKeys.secureKey];

  @override
  Future<String?> read({required String key}) async {
    if (readFailure case final failure?) return Future.error(failure);
    return keys[key];
  }

  @override
  Future<void> write({required String key, required String? value}) async {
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
  VaultStorageImpl storage({bool isOwnBoxEncrypted = true, bool hasOwnBox = true}) =>
      VaultStorageImpl(
        secureStorage: this,
        uuid: const UuidIdGenerator(),
        fileOperations: FileOperations(),
        storageDirectory: 'hive',
        customBoxes: [if (hasOwnBox) .new(name: 'Own_Box', encrypted: isOwnBoxEncrypted)],
      );

  /// Closes what is open and starts the app again.
  Future<VaultStorageImpl> restart() async {
    await Hive.close();
    final started = storage();
    await started.init();
    return started;
  }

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
