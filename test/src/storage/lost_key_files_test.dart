@TestOn('browser')
library;

import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:vault_storage/src/storage/lost_key_files.dart';

void main() {
  test('a browser never renames files, also one that says it is a phone', () {
    addTearDown(() => debugDefaultTargetPlatformOverride = null);
    for (final platform in TargetPlatform.values) {
      debugDefaultTargetPlatformOverride = platform;
      expect(LostKeyFiles.isFolderOfThisAppAlone(null), isFalse, reason: platform.name);
    }
  });
}
