import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:hive_ce_flutter/hive_flutter.dart';
import 'package:vault_storage/src/constants/storage_keys.dart';
import 'package:vault_storage/src/errors/errors.dart';
import 'package:vault_storage/src/storage/lost_key_files.dart';
import 'package:vault_storage/src/vault_storage_impl.dart';

import '../helpers/phone.dart';
import '../helpers/watched_files.dart';

const _secureFile = '${StorageKeys.secureBox}.hive';
const _aside = '${StorageKeys.secureBox}.unreadable-1';
const _filesAside = '${StorageKeys.secureFilesBox}.unreadable-1';
final Matcher _isStartError = throwsA(isA<VaultStorageInitializationError>());

/// A closed storage with [count] secure values and one plain value.
Future<Phone> _closedPhone({int count = 3, String? folder = 'hive'}) async {
  final phone = await Phone.create();
  final storage = phone.storage(folder: folder);
  await storage.init();
  for (int index = 0; index < count; index++) {
    await storage.saveSecure(key: 'secret$index', value: 'a value of some length $index');
  }
  await storage.saveNormal(key: 'plain', value: 'kept');
  await Hive.close();
  return phone;
}

void _giveOtherKey(Phone phone) =>
    phone.keys[StorageKeys.secureKey] = base64Url.encode(Hive.generateSecureKey());

/// Starts with the option on.
Future<VaultStorageImpl> _start(Phone phone) => phone.restart(startEmptyIfKeyIsLost: true);

/// The start fails, twice, and no file and no key changes.
Future<void> _expectUntouchedError(Phone phone) async {
  final files = phone.contents();
  final keys = {...phone.keys};
  await expectLater(_start(phone), _isStartError);
  await expectLater(_start(phone), _isStartError);
  await Hive.close();
  expect(phone.contents(), equals(files));
  expect(phone.keys, equals(keys));
}

/// The start works with nothing secret in it, keeps plain values, and holds new values.
Future<void> _expectEmptyStart(Phone phone) async {
  final storage = await _start(phone);
  expect(await storage.keys(isSecure: true), isEmpty);
  expect(await storage.get<String>('plain', isSecure: false), 'kept');
  await storage.saveSecure(key: 'new', value: 'new value');
  final again = await _start(phone);
  expect(await again.get<String>('new', isSecure: true), 'new value');
}

/// A start with a lost key on [platform] fails and renames nothing.
Future<void> _expectNothingRenamed(TargetPlatform platform, {String? folder}) async {
  debugDefaultTargetPlatformOverride = platform;
  addTearDown(() => debugDefaultTargetPlatformOverride = null);
  final phone = await _closedPhone(folder: folder);
  _giveOtherKey(phone);
  final storage = phone.storage(folder: folder, startEmptyIfKeyIsLost: true);
  await expectLater(storage.init(), _isStartError);
  await Hive.close();
  final files = [...phone.allFiles(), if (folder != null) ..._filesIn(folder)];
  expect(files.where((path) => path.contains('unreadable')), isEmpty);
}

/// Starts two objects shortly one after the other, and saves through both, one value so
/// often that Hive compacts the box.
Future<void> _startTwoAndSave(Phone phone, {required int seed}) async {
  phone.answerSlowly(seed);
  final one = phone.storage(startEmptyIfKeyIsLost: true);
  final other = phone.storage(startEmptyIfKeyIsLost: true);
  final started = one.init();
  await phone.pauseUpTo(4000);
  await Future.wait([started, other.init()]);
  await one.saveSecure(key: 'first', value: 'x');
  await other.saveSecure(key: 'second', value: 'x');
  for (int count = 0; count < 45; count++) {
    await one.saveSecure(key: 'often', value: 'value $count');
  }
}

List<String> _filesIn(String folder) {
  final directory = Directory(folder);
  return directory.isAbsolute ? [for (final file in directory.listSync()) file.path] : const [];
}

void main() {
  test('without the option a lost key is an error, and no other file is touched', () async {
    final phone = await _closedPhone();
    _giveOtherKey(phone);
    final files = phone.contents();
    final asHiveAlone = await filesTouchedIn(() async {
      final cipher = HiveAesCipher(base64Url.decode(phone.masterKey ?? ''));
      final opened = Hive.openBox<Object?>(StorageKeys.secureBox, encryptionCipher: cipher);
      await expectLater(opened, throwsA(isA<HiveError>()));
    });

    final storage = phone.storage();
    final touched = await filesTouchedIn(() => expectLater(storage.init(), _isStartError));
    expect(asHiveAlone, isNotEmpty);
    expect(touched, equals(asHiveAlone));
    await Hive.close();
    expect(phone.contents(), equals(files));
  });

  test('a good storage touches the same files with the option as without it', () async {
    final phone = await _closedPhone();
    final starts = <List<String>>[];
    for (final isOn in [false, true]) {
      await Hive.close();
      final storage = phone.storage(startEmptyIfKeyIsLost: isOn);
      starts.add(await filesTouchedIn(storage.init));
      expect(await storage.keys(isSecure: true), equals(['secret0', 'secret1', 'secret2']));
    }
    expect(starts.first, isNotEmpty);
    expect(starts.last, equals(starts.first));
  });

  for (final platform in [TargetPlatform.iOS, TargetPlatform.android]) {
    for (final isAbsent in [false, true]) {
      test(
        '${platform.name}, key absent: $isAbsent: starts empty, the old file stands aside',
        () async {
          debugDefaultTargetPlatformOverride = platform;
          addTearDown(() => debugDefaultTargetPlatformOverride = null);
          final phone = await _closedPhone();
          final old = phone.file(_secureFile).readAsBytesSync();
          isAbsent ? phone.keys.clear() : _giveOtherKey(phone);

          await _expectEmptyStart(phone);
          expect(phone.file(_aside).readAsBytesSync(), equals(old));
        },
      );
    }
  }

  test('one value and one file show a lost key together, and both boxes stand aside', () async {
    final phone = await _closedPhone(count: 1);
    final storage = await phone.restart();
    await storage.saveSecureFile(key: 'file', fileBytes: .fromList([1]));
    await Hive.close();
    _giveOtherKey(phone);

    await _expectEmptyStart(phone);
    expect(phone.contents().keys, containsAll([_aside, _filesAside]));
  });

  test('a storage in the documents folder itself starts empty too', () async {
    final phone = await _closedPhone(folder: null);
    _giveOtherKey(phone);
    final storage = phone.storage(folder: null, startEmptyIfKeyIsLost: true);
    await storage.init();
    expect(await storage.keys(isSecure: true), isEmpty);
    expect(phone.allFiles(), contains(endsWith(_aside)));
  });

  test('on Windows, Linux and macOS: an error, and nothing is renamed', () async {
    await _expectNothingRenamed(.windows);
    await _expectNothingRenamed(.linux);
    await _expectNothingRenamed(.macOS);
  });

  test('a folder that apps can share: an error, and nothing is renamed on a phone', () async {
    for (final platform in [TargetPlatform.iOS, TargetPlatform.android]) {
      final shared = await Directory.systemTemp.createTemp('vault_app_group_');
      addTearDown(() => shared.delete(recursive: true));
      await _expectNothingRenamed(platform, folder: shared.path);
      await _expectNothingRenamed(platform, folder: 'hive/../group');
    }
  });

  test('a custom box with a lost key: an error, and its file stays', () async {
    final phone = await _closedPhone(count: 0);
    final storage = await phone.restart();
    for (final key in ['a', 'b', 'c']) {
      await storage.saveSecure(key: key, value: 'secret', box: 'Own_Box');
    }
    await Hive.close();
    _giveOtherKey(phone);
    await _expectUntouchedError(phone);
  });

  test('a key store that throws: an error, and the data is there afterwards', () async {
    final phone = await _closedPhone();
    phone.readFailure = PlatformException(code: '-25308', message: 'interaction not allowed');
    await _expectUntouchedError(phone);

    phone.readFailure = null;
    final storage = await _start(phone);
    expect(await storage.get<String>('secret0', isSecure: true), 'a value of some length 0');
  });

  test('one value alone proves no lost key: an error, and nothing is touched', () async {
    final phone = await _closedPhone(count: 1);
    _giveOtherKey(phone);
    await _expectUntouchedError(phone);
  });

  test('a damaged file: an error, and nothing is touched', () async {
    for (final (:count, :positions) in const [
      (count: 3, positions: [40]),
      (count: 1, positions: [40]),
      (count: 3, positions: [40, 110]),
      (count: 3, positions: [0]),
    ]) {
      final phone = await _closedPhone(count: count);
      final file = phone.file(_secureFile);
      final bytes = file.readAsBytesSync();
      for (final position in positions) {
        bytes[position] ^= 0x55;
      }
      file.writeAsBytesSync(bytes);
      await _expectUntouchedError(phone);
    }
  });

  test('a first record that is too long to look at: an error, and nothing is touched', () async {
    final phone = await Phone.create();
    final storage = await phone.restart();
    await storage.saveSecure(key: 'big', value: 'x' * (longestRecordRead + 1));
    await storage.saveSecure(key: 'small', value: 'x');
    await Hive.close();
    _giveOtherKey(phone);
    await _expectUntouchedError(phone);
  });

  test('a large box is judged by its first records only', () async {
    final phone = await Phone.create();
    final storage = await phone.restart();
    for (int index = 0; index < 24; index++) {
      await storage.saveSecure(key: 'big$index', value: 'x' * (500 << 10));
    }
    await Hive.close();
    expect(phone.file(_secureFile).lengthSync(), greaterThan(11 << 20));

    final files = LostKeyFiles('${phone.folder.path}/hive');
    expect(
      bytesReadIn(() => files.setAsideIfLost(Hive.generateSecureKey())),
      inInclusiveRange(1, 2 * longestRecordRead),
    );
    expect(phone.contents().keys, contains(_aside));
  });

  test('a file that cannot be renamed: the other one goes back to its place', () async {
    final phone = await _closedPhone();
    final storage = await phone.restart();
    await storage.saveSecureFile(key: 'file', fileBytes: .fromList([1]));
    await Hive.close();
    _giveOtherKey(phone);
    final blocker = Directory(phone.file(_filesAside).path)..createSync();
    await _expectUntouchedError(phone);

    blocker.deleteSync();
    await _expectEmptyStart(phone);
  });

  test('a second lost key does not write over the first file aside', () async {
    final phone = await _closedPhone();
    final first = phone.file(_secureFile).readAsBytesSync();
    _giveOtherKey(phone);
    final storage = await _start(phone);
    await storage.saveSecure(key: 'one', value: 'a value of some length');
    await storage.saveSecure(key: 'two', value: 'a value of some length');
    _giveOtherKey(phone);

    await _expectEmptyStart(phone);
    expect(phone.file(_aside).readAsBytesSync(), equals(first));
    expect(phone.contents().keys, contains('${StorageKeys.secureBox}.unreadable-2'));
  });

  test('two objects that start at once keep what is saved, with a lost or an absent key', () async {
    for (final isAbsent in [false, true]) {
      for (int round = 0; round < 25; round++) {
        final phone = await _closedPhone(count: 40);
        isAbsent ? phone.keys.clear() : _giveOtherKey(phone);
        await _startTwoAndSave(phone, seed: round);

        final again = await _start(phone);
        expect(await again.keys(isSecure: true), equals(['first', 'often', 'second']));
        expect(await again.get<String>('often', isSecure: true), 'value 44');
        expect(phone.contents().keys, isNot(contains('${StorageKeys.secureBox}.unreadable-2')));
        await Hive.close();
      }
    }
  });

  test('two objects on a new phone share one key', () async {
    for (int round = 0; round < 10; round++) {
      final phone = await Phone.create();
      await _startTwoAndSave(phone, seed: round);
      final again = await _start(phone);
      expect(await again.keys(isSecure: true), equals(['first', 'often', 'second']));
      expect(phone.contents().keys.where((name) => name.contains('unreadable')), isEmpty);
      await Hive.close();
    }
  });

  test('a start that fails lets the next one go on', () async {
    final phone = await _closedPhone();
    phone.readFailure = PlatformException(code: 'locked');
    final first = phone.storage(startEmptyIfKeyIsLost: true).init();
    final second = phone.storage(startEmptyIfKeyIsLost: true).init();
    await Future.wait([expectLater(first, _isStartError), expectLater(second, _isStartError)]);

    phone.readFailure = null;
    final third = phone.storage(startEmptyIfKeyIsLost: true);
    await third.init();
    expect(await third.keys(isSecure: true), hasLength(3));
  });
}
