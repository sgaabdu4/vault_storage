import 'package:flutter_test/flutter_test.dart';
import 'package:hive_ce_flutter/hive_flutter.dart';
import 'package:vault_storage/src/errors/errors.dart';
import 'package:vault_storage/src/vault_storage_impl.dart';

import '../helpers/phone.dart';

/// Starts the app again and reads [key], or says why the storage does not open.
Future<String?> _valueAfterRestart(Phone phone, String key) async {
  try {
    return await (await phone.restart()).get<String>(key, isSecure: true);
  } on VaultStorageInitializationError catch (error) {
    return 'not opened: $error';
  }
}

/// A clearAll that says when it is done.
class _Clearing {
  _Clearing(this._storage);

  final VaultStorageImpl _storage;
  bool isDone = false;

  Future<void> run() async {
    await _storage.clearAll();
    isDone = true;
  }
}

void main() {
  late Phone phone;
  late VaultStorageImpl storage;

  setUp(() async {
    phone = await Phone.create();
    storage = await phone.restart();
    await storage.saveSecure(key: 'old', value: 'old value');
    await storage.saveSecure(key: 'own', value: 'old value', box: 'Own_Box');
    await storage.saveNormal(key: 'plain', value: 'old value');
    await storage.saveSecureFile(key: 'file', fileBytes: .fromList([1, 2, 3]));
  });

  test('what is saved after clearAll is there at the next start', () async {
    await storage.clearAll();
    expect(await storage.keys(), isEmpty);
    await storage.saveSecure(key: 'new', value: 'new value');

    expect(await _valueAfterRestart(phone, 'new'), 'new value');
    expect(await _valueAfterRestart(phone, 'old'), isNull);
  });

  test('two calls of clearAll at once and a save between them keep the storage readable', () async {
    await Future.wait([
      storage.clearAll(),
      storage.saveSecure(key: 'between', value: 'x'),
      storage.clearAll(),
    ]);
    await storage.saveSecure(key: 'new', value: 'new value');

    expect(await _valueAfterRestart(phone, 'new'), 'new value');
  });

  test('an app that stops at any moment of clearAll starts again', () async {
    final moments = [phone.snapshot()];
    final clearing = _Clearing(storage);
    final cleared = clearing.run();
    while (!clearing.isDone) {
      await Future<void>.delayed(.zero);
      moments.add(phone.snapshot());
    }
    await cleared;
    await storage.saveSecure(key: 'after', value: 'x');
    moments.add(phone.snapshot());
    expect(moments.length, greaterThan(3));

    for (final (index, moment) in moments.indexed) {
      await Hive.close();
      phone.restore(moment);
      expect(await _valueAfterRestart(phone, 'nothing'), isNull, reason: 'moment $index');
    }
  });
}
