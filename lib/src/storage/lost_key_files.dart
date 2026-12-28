import 'package:flutter/foundation.dart';
import 'package:hive_ce_flutter/hive_flutter.dart';
import 'package:vault_storage/src/constants/storage_keys.dart';
import 'package:vault_storage/src/mock/file_io_mock.dart' if (dart.library.io) 'dart:io';
import 'package:vault_storage/src/mock/path_provider_mock.dart'
    if (dart.library.io) 'package:path_provider/path_provider.dart';
import 'package:vault_storage/src/storage/record_checksum.dart';

/// Records that must show the same other key. In one record, damage and another key look the same.
const _agreeingRecords = 2;

/// A longer record is not read, so that the work does not grow with the size of a box.
const longestRecordRead = 1 << 20;

const _parentFolder = '..';

/// Finds the two encrypted boxes of this package when their key is lost, and renames their files.
class LostKeyFiles {
  const LostKeyFiles(this.folder);

  /// The files of a storage with this `storageDirectory`, or null when another app can keep files
  /// in its folder.
  ///
  /// Only an iPhone and an Android phone give each app a documents folder of its own. A whole path
  /// or one with `..` can lead out of it, as to the folder of an app group.
  static Future<LostKeyFiles?> of(String? storageDirectory) async {
    if (!isFolderOfThisAppAlone(storageDirectory)) return null;
    final documents = await getApplicationDocumentsDirectory();
    return LostKeyFiles(switch (storageDirectory) {
      null => documents.path,
      final name => StorageKeys.folderIn(documents.path, name),
    });
  }

  @visibleForTesting
  static bool isFolderOfThisAppAlone(String? storageDirectory) {
    if (kIsWeb) return false;
    final isPhone = defaultTargetPlatform == .iOS || defaultTargetPlatform == .android;
    if (!isPhone || storageDirectory == null) return isPhone;
    return !File(storageDirectory).isAbsolute && !storageDirectory.contains(_parentFolder);
  }

  final String folder;

  File _file(String name) => File('$folder${StorageKeys.boxFile(name)}');

  File _asideFile(String name, int number) =>
      File('$folder${StorageKeys.unreadableBoxFile(name, number)}');

  /// Renames the files that [key] provably did not write. In any doubt about one, nothing changes.
  ///
  /// It waits for nothing, so that no other code of the app runs between the look and the renaming.
  void setAsideIfLost(List<int> key) {
    final ownChecksum = HiveAesCipher(key).calculateKeyCrc();
    final heads = {
      for (final name in const [StorageKeys.secureBox, StorageKeys.secureFilesBox])
        if (!Hive.isBoxOpen(name) && _file(name).existsSync() && _file(name).lengthSync() > 0)
          name: _firstKeyChecksums(_file(name)),
    }..removeWhere((_, head) => head.firstOrNull == ownChecksum);

    final shown = heads.values.expand((head) => head).toList();
    final isLost = shown.length >= _agreeingRecords && shown.toSet().length == 1;
    if (isLost && heads.values.every((head) => head.isNotEmpty)) _rename(heads.keys);
  }

  List<int> _firstKeyChecksums(File file) {
    final reader = file.openSync();
    try {
      final checksums = <int>[];
      while (checksums.length < _agreeingRecords) {
        final record = _nextRecord(reader);
        if (record.isEmpty) break;
        checksums.add(keyChecksumOf(record));
      }
      return checksums;
    } finally {
      reader.closeSync();
    }
  }

  /// The next record, or nothing when it is cut off, broken or too long.
  Uint8List _nextRecord(RandomAccessFile reader) {
    final start = reader.readSync(recordLengthBytes);
    if (start.length < recordLengthBytes) return .new(0);
    final length = ByteData.sublistView(start).getUint32(0, .little);
    if (length < shortestRecord || length > longestRecordRead) return .new(0);
    final rest = reader.readSync(length - recordLengthBytes);
    return rest.length < length - recordLengthBytes ? .new(0) : .fromList([...start, ...rest]);
  }

  /// All or none.
  void _rename(Iterable<String> names) {
    final moved = <({File aside, String path})>[];
    try {
      for (final name in names) {
        final file = _file(name);
        moved.add((aside: file.renameSync(_freePath(name)), path: file.path));
      }
    } catch (_) {
      for (final (:aside, :path) in moved) {
        aside.renameSync(path);
      }
      rethrow;
    }
  }

  String _freePath(String name) {
    int number = 1;
    while (_asideFile(name, number).existsSync()) {
      number++;
    }
    return _asideFile(name, number).path;
  }
}
