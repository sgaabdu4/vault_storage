/// A barrel file that exports the public-facing API of the vault storage.
library;

import 'package:vault_storage/src/constants/vault_storage_config.dart';
import 'package:vault_storage/src/entities/box_config.dart';
import 'package:vault_storage/src/interface/i_vault_storage.dart';
import 'package:vault_storage/src/security/vault_security_config.dart';
import 'package:vault_storage/src/storage/file_operations.dart';
import 'package:vault_storage/src/storage/flutter_secure_key_store.dart';
import 'package:vault_storage/src/storage/uuid_id_generator.dart';
import 'package:vault_storage/src/vault_storage_impl.dart';

export 'src/constants/vault_storage_config.dart';
export 'src/entities/box_config.dart';
export 'src/errors/errors.dart';
// Interfaces and Models
export 'src/interface/i_vault_storage.dart';
// Security features
export 'src/security/security_exceptions.dart';
export 'src/security/vault_security_config.dart';

/// Creates a new instance of [IVaultStorage].
abstract final class VaultStorage {
  /// Creates a new vault storage instance.
  ///
  /// With [startEmptyIfKeyIsLost], an iPhone or Android phone whose master key is lost starts with
  /// empty secure storage, in place of an error at each start. The app no longer sees the secure
  /// data that it had. Turn it on only when a server holds that data, and when all of this holds:
  /// - no other code writes to the two encrypted boxes of this package, `secure_box` and
  ///   `secure_files_box`,
  /// - only one Flutter engine or isolate opens this storage,
  /// - all objects are created with the same setting of this option.
  static IVaultStorage create({
    VaultSecurityConfig? securityConfig,
    List<BoxConfig>? customBoxes,
    String? storageDirectory,
    VaultStorageConfig config = const VaultStorageConfig(),
    bool startEmptyIfKeyIsLost = false,
  }) => VaultStorageImpl(
    secureStorage: const FlutterSecureKeyStore(),
    uuid: const UuidIdGenerator(),
    fileOperations: FileOperations(config: config),
    securityConfig: securityConfig,
    customBoxes: customBoxes,
    storageDirectory: storageDirectory,
    config: config,
    startEmptyIfKeyIsLost: startEmptyIfKeyIsLost,
  );
}
