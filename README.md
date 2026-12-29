# Vault Storage

Secure, fast key-value and file storage for Flutter. Built on Hive and flutter_secure_storage, with AES-256 encryption, full web support, and background isolates for heavy work.

**v6.0.0** has nine breaking changes, each with a step in the [migration guide](#migration-guide-5x---60) and before and after code in the CHANGELOG. It requires `freerasp` 9, which needs Android Gradle Plugin 8.3 or newer.

Data from v2.x and v3.x is read automatically. After new entries are written, a downgrade is not supported: v4 and later to v3.x, or v3.x to v2.x.

## Table of Contents

- [Features](#features)
- [Security Features](#security-features)
- [Production Notes](#production-notes)
- [Getting Started](#getting-started)
- [Migration Guide: 5.x -> 6.0](#migration-guide-5x---60)
- [Migration Guide: 1.x -> 2.0](#migration-guide-1x---20)
- [Quick Start](#quick-start)
- [Platform Setup](#platform-setup)
- [Usage](#usage)
- [Error Handling](#error-handling)
- [Storage Management](#storage-management)
- [Performance Tuning](#performance-tuning)
- [Troubleshooting](#troubleshooting)
- [Platform Support](#platform-support)

## Features

- **Clear-intent API**: `saveSecure`, `saveNormal`, `get`, `delete`, `clear` — plus `keys()` to list stored keys by type
- **Smart lookups**: `get()` finds a key in normal, secure, and custom boxes; constrain with `isSecure` or `box`
- **AES-256 encryption**: AES-GCM for secure files, Hive's AES-CBC cipher for secure key-value data and encrypted custom boxes
- **Normal and secure file storage** with one API across all platforms
- **Optional runtime security**: FreeRASP integration detects jailbreaks, rooting, debugging, and tampering (Android/iOS)
- **Web compatible**: Native file system on devices; web stores bytes in Hive with auto-download on retrieval
- **Background processing**: File encryption, and large JSON and base64 work, run in isolates; chunked encryption for big files
- **Configurable thresholds**: Tune isolate cutoffs via `VaultStorageConfig`
- **Custom boxes**: Isolated storage per tenant, feature, or data lifecycle
- **Typed errors**: `VaultStorageError` subclasses for every failure mode

Works with any state management solution or none.

## Security Features

Optional runtime security monitoring via [FreeRASP](https://freerasp.talsec.app/). Detects jailbreaks, tampering, hooking, and more on Android and iOS. Other platforms ignore the configuration and work normally.

### What's Protected

- Jailbreak/root detection
- App tampering and repackaging
- Debug detection in production builds
- Runtime manipulation (Frida, Xposed, etc.)
- Emulator and simulator detection
- Unofficial store installation
- Screen capture monitoring
- System VPN detection
- Device passcode and secure hardware checks

### Quick Start with Security

```dart
import 'package:vault_storage/vault_storage.dart';

// Create storage with security enabled (Android/iOS only)
final storage = VaultStorage.create(
  securityConfig: VaultSecurityConfig.production(
    watcherMail: 'security@mycompany.com',
    androidPackageName: 'com.mycompany.myapp',
    androidSigningCertHashes: ['your_cert_hash'],
    iosBundleId: 'com.mycompany.myapp',
    iosTeamId: 'YOUR_TEAM_ID',
    threatCallbacks: {
      SecurityThreat.jailbreak: () {
        // Custom handling - log event, show warning, etc.
        print('Warning: Jailbreak detected - limiting functionality');
      },
      SecurityThreat.tampering: () {
        // Handle app tampering - could exit app
        print('Alert: App integrity compromised');
        exit(0);
      },
    },
  ),
);

await storage.init();

// Use normally - security runs automatically in background
await storage.saveSecure(key: 'api_key', value: 'secret');
```

### Security Configuration Options

| Configuration | Blocks | Logs threats |
| --- | --- | --- |
| `VaultSecurityConfig.development(...)` | Nothing | Yes |
| `VaultSecurityConfig.production(...)` | Jailbreak, tampering, hooks, debugging, unofficial stores | No |
| `VaultSecurityConfig(...)` | Jailbreak, tampering and hooks, unless you change it | Off by default |

The plain `VaultSecurityConfig(...)` watches nothing until you set `enableRaspProtection: true`.

`development` and `production` take the same callbacks and app identifiers. `watcherMail` is required for `production`.

#### Custom Configuration

```dart
final customConfig = VaultSecurityConfig(
  enableRaspProtection: true,
  isProd: true,
  watcherMail: 'security@mycompany.com',
  
  // Granular control over blocking
  blockOnJailbreak: true,
  blockOnTampering: true,
  blockOnHooks: true,
  blockOnDebug: false,          // Allow debugging
  blockOnEmulator: false,       // Allow emulators for testing
  blockOnUnofficialStore: true,
  
  enableLogging: true,
  threatCallbacks: {
    SecurityThreat.jailbreak: () => handleJailbreak(),
    SecurityThreat.tampering: () => handleTampering(),
    SecurityThreat.screenshot: () => logScreenCapture(),
    // ... handle other threats as needed
  },
);
```

### Security Error Handling

After a jailbreak, tampering, debugging, hooks, emulator, or unofficial store threat, `saveSecure`, `saveSecureFile`, `clearSecure`, and `clearAll` throw a `SecurityThreatException` if any `blockOn` option is on, also when the option of that one threat is off. Reads and normal writes are not blocked. To react to one kind of threat, use `threatCallbacks`.

```dart
try {
  await storage.saveSecure(key: 'sensitive_data', value: data);
} on SecurityThreatException catch (e) {
  print('Security threat detected: ${e.threatType} - ${e.message}');
}
```

### Getting Your App Certificates

Get your signing certificate hash (Base64):

```bash
# For debug builds
keytool -list -v -keystore ~/.android/debug.keystore -alias androiddebugkey -storepass android -keypass android

# For release builds  
keytool -list -v -keystore your-release-key.keystore -alias your-key-alias

# Look for SHA256 fingerprint, convert to Base64
```

For iOS, get your Team ID from Apple Developer Console.

### Security Monitoring Dashboard

FreeRASP provides a free monitoring dashboard at [https://freerasp.talsec.app/](https://freerasp.talsec.app/). Register with the same email as `watcherMail` to view security events, compare threat levels, and export reports.

### Without Security Features

Security is optional. Without a `securityConfig`, storage works on all platforms with no security overhead:

```dart
final storage = VaultStorage.create();
await storage.init();
```

`VaultStorage.create(storageDirectory: ...)` names the folder for the data, passed to `Hive.initFlutter`.

## Production Notes

No software guarantees absolute security. Audit independently before deploying with sensitive data.

- Verify your implementation meets your regulatory requirements (GDPR, HIPAA, PCI DSS, etc.)
- Secure storage quality varies by platform — test encryption and decryption in your target environment
- FreeRASP adds runtime protection but may produce false positives; test in your environment
- Store only what you need and add access controls at the application layer
- Handle storage failures explicitly and plan for backup and recovery
- Keep the package and dependencies updated for security patches
- Obtain required user consent for data collection and storage

## Getting Started

Add to your `pubspec.yaml`:

```yaml
dependencies:
  # ... other dependencies
  vault_storage: ^6.1.0 # Replace with the latest version
```

Then run:
```bash
flutter pub get
```

## Migration Guide: 5.x -> 6.0

Nine breaking changes. The CHANGELOG lists each one with before and after code.

1. Replace the seven removed error aliases (`StorageError`, `StorageReadError` and so on) with their `Vault` named types, such as `VaultStorageError` and `VaultStorageReadError`.
2. Replace the global setters on `VaultStorageConfig` with a `const VaultStorageConfig(...)` passed as `VaultStorage.create(config: ...)`.
3. Stop null checking `VaultSecurityConfig.androidSigningCertHashes` and `threatCallbacks`. Both default to an empty collection.
4. Implement `IVaultStorage` instead of extending it. It is now an `abstract interface class`.
5. Build Android apps with Android Gradle Plugin 8.3 or newer. `freerasp` 9 applies the Talsec Gradle plugin. Its Android namespace is now `app.talsec.rasp.flutter`.
6. Catch `UnsupportedPlatformError` where you caught `UnsupportedError` or `VaultStorageReadError` for web file access. Add a case for it to every `switch` over `VaultStorageError`.
7. Replace any class that extends or implements `BoxConfig`. It is now `sealed`.
8. Use `Object?` where you get or open a vault storage box with Hive, such as `Hive.lazyBox<Object?>('my_box')`. Hive treats `dynamic` and `Object?` as different types.
9. Do not extend or implement `VaultStorage`. It is `abstract final` and only holds `VaultStorage.create`. Implement `IVaultStorage` for fakes.

## Migration Guide: 1.x -> 2.0

This release drops `BoxType` and `Either`, simplifying the API surface.

1) Initialisation and errors
- Before: `await storage.init()` returned `Either`, handled via `.fold()`
- After: `await storage.init()` throws on failure. Use try/catch.

2) Key-value API
- Before:
  - `await storage.set(BoxType.secure, 'k', 'v')`
  - `final v = await storage.get<String>(BoxType.secure, 'k')`
- After:
  - `await storage.saveSecure(key: 'k', value: 'v')`
  - `final v = await storage.get<String>('k', isSecure: true)`
  - Normal data: `saveNormal(...)` and `get(..., isSecure: false)`
  - Delete: `await storage.delete('k')` (removes from both storages)
  - Clear: `await storage.clearNormal()`, `await storage.clearSecure()`

3) File storage
- Before:
  - `saveSecureFile(fileBytes, fileExtension)` returned metadata Map you stored and later passed to `getSecureFile(metadata, downloadFileName: ...)`
- After:
  - `await saveSecureFile(key: 'profile', fileBytes: bytes, originalFileName: 'x.jpg', metadata: {...})`
  - Retrieve with `await getFile('profile')` (auto-detect secure/normal); optionally constrain via `isSecure`
  - Delete with `await deleteFile('profile')`
  - Web: files auto-download on `getFile()`; custom filenames are not configurable in this API

4) Error handling
- Before: `Either<StorageError, T>` results
- After: methods throw `VaultStorageError` subclasses (`VaultStorageReadError`, `VaultStorageWriteError`, etc.)

See CHANGELOG for full details.

## Quick Start

Use the factory to create an instance and initialise at app start:

```dart
import 'package:vault_storage/vault_storage.dart';

final storage = VaultStorage.create();
await storage.init();

// Save values
await storage.saveSecure(key: 'api_key', value: 'my_secret_key');
await storage.saveNormal(key: 'theme', value: 'dark');

// Read values from any box
final token = await storage.get<String>('api_key');
final theme = await storage.get<String>('theme');

// Constrain lookup to secure or normal storage
final secureOnly = await storage.get<String>('api_key', isSecure: true);
final normalOnly = await storage.get<String>('theme', isSecure: false);
```

Without `isSecure` or `box`, `get()` searches normal, secure, and custom boxes. A key found in more than one throws `AmbiguousKeyError`. `saveSecure` removes a normal value with the same key.

The factory returns `IVaultStorage`, hiding implementation details. App code
should not import `package:hive_ce/hive.dart` or any `package:vault_storage/src/...`
files for vault_storage internals; `VaultStorage.create()` and `init()` own
adapter registration and box setup.

### Custom Boxes

Create isolated storage boxes for multi-tenancy or feature separation:

```dart
import 'package:vault_storage/vault_storage.dart';

// Create storage with custom boxes
final storage = VaultStorage.create(
  customBoxes: [
    BoxConfig(name: 'user_123', encrypted: true),
    BoxConfig(name: 'workspace_abc', encrypted: true),
    BoxConfig(name: 'cache', encrypted: false),
  ],
);

// Initialize storage
await storage.init();

// Use specific boxes
await storage.saveSecure(
  key: 'api_key',
  value: 'secret',
  box: 'user_123', // Store in custom box
);

// Read from specific box
final value = await storage.get<String>(
  'api_key',
  box: 'user_123',
);

// Each box is completely isolated
await storage.saveNormal(
  key: 'preferences',
  value: {'theme': 'dark'},
  box: 'workspace_abc',
);
```

The `encrypted` flag of the box decides encryption, not the method: `saveSecure` into a box with `encrypted: false` stores plain data. Set `lazy: true` to load values only when they are read.

## Platform Setup

This package uses `flutter_secure_storage` for key management, which needs platform-specific setup:

### Android

In `android/app/build.gradle`, set the minimum SDK to 24 or higher, which `flutter_secure_storage` 11 requires:

```gradle
android {
    defaultConfig {
        minSdkVersion 24
    }
}
```

#### Security Features (FreeRASP) - Additional Setup

Add to `android/src/main/AndroidManifest.xml`:

```xml
<!-- For screenshot and screen recording detection (optional) -->
<uses-permission android:name="android.permission.DETECT_SCREEN_CAPTURE" />
<uses-permission android:name="android.permission.DETECT_SCREEN_RECORDING" />
```

In `android/settings.gradle`:

```gradle
plugins {
    id "dev.flutter.flutter-plugin-loader" version "1.0.0"
    id "com.android.application" version "8.8.1" apply false
    id "org.jetbrains.kotlin.android" version "2.1.0" apply false
}
```

To prevent backup-related keystore issues, disable auto-backup in `AndroidManifest.xml`:

```xml
<application
    android:allowBackup="false"
    android:fullBackupContent="false"
    android:dataExtractionRules="@xml/data_extraction_rules"
    ...>
```

### iOS

No additional setup needed for basic storage. The package uses iOS Keychain.

#### Security Features (FreeRASP) - Additional Setup

For apps using security features, ensure Xcode 15+ is installed.

### macOS

Add Keychain entitlements and configure codesigning. Without these, `VaultStorageInitializationError` is thrown because macOS blocks Keychain access.

#### 1. Create or update entitlement files

**`macos/Runner/DebugProfile.entitlements`:**
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>com.apple.security.app-sandbox</key>
    <true/>
    <key>com.apple.security.cs.allow-jit</key>
    <true/>
    <key>com.apple.security.network.server</key>
    <true/>
    <key>com.apple.security.files.user-selected.read-write</key>
    <true/>
    <key>com.apple.security.files.downloads.read-write</key>
    <true/>
    <key>keychain-access-groups</key>
    <array>
        <string>$(AppIdentifierPrefix)$(CFBundleIdentifier)</string>
    </array>
</dict>
</plist>
```

**`macos/Runner/Release.entitlements`:**
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>com.apple.security.app-sandbox</key>
    <true/>
    <key>com.apple.security.files.user-selected.read-write</key>
    <true/>
    <key>com.apple.security.files.downloads.read-write</key>
    <true/>
    <key>keychain-access-groups</key>
    <array>
        <string>$(AppIdentifierPrefix)$(CFBundleIdentifier)</string>
    </array>
</dict>
</plist>
```

#### 2. Configure Codesigning

1. Open `macos/Runner.xcworkspace` in Xcode
2. Select the Runner project in the navigator
3. Go to "Signing & Capabilities" tab
4. Ensure:
   - **Team** is selected (required for keychain access)
   - **Bundle Identifier** matches your app's identifier
   - **Signing Certificate** is valid
   - **Keychain Sharing** capability is added (appears with the entitlements)

#### 3. Clean and rebuild after setup

```bash
flutter clean
flutter pub get
flutter run -d macos
```

#### 4. Troubleshooting macOS Issues

If `VaultStorageInitializationError` persists:

1. **Check Console app** for detailed error messages from your app
2. **Verify codesigning**: `codesign -dv --verbose=4 /path/to/your/app.app`
3. **Reset Keychain** (development only): Delete your app's keychain entries if corrupted
4. **Check entitlements**: `codesign -d --entitlements - /path/to/your/app.app`

### Linux

Install required system dependencies:

```bash
sudo apt-get install libsecret-1-dev
```

For runtime: `libsecret-1-0` and a keyring service, which most desktops include.

### Windows

No additional setup needed.

`flutter_secure_storage` encrypts the master key with **DPAPI (Data Protection API)**, which ties it to your Windows user account. The key is in `flutter_secure_storage.dat` in the app support directory, typically `C:\Users\<username>\AppData\Roaming\<app_name>\`, not in Windows Credential Manager.

To find that file, use the "Show Storage Location" button of the example app (`cd example && flutter run -d windows`), or `path_provider`:
```dart
import 'package:path_provider/path_provider.dart';
import 'dart:io';

final appSupportDir = await getApplicationSupportDirectory();
final encryptedKeyFile = File('${appSupportDir.path}${Platform.pathSeparator}flutter_secure_storage.dat');
print('Encrypted key location: ${encryptedKeyFile.path}');
print('File exists: ${await encryptedKeyFile.exists()}');
```

### Web

The package uses WebCrypto on web:

- Works only on HTTPS or localhost
- Data is browser/domain specific and non-portable
- Auto-downloads on file retrieval

Recommended header:
```
Strict-Transport-Security: max-age=31536000; includeSubDomains
```

## Usage

Vault Storage has no state management dependency. Use it with Riverpod, Bloc, Provider, GetX, or direct instantiation.

### Initialise in main()

```dart
import 'package:flutter/material.dart';
import 'package:vault_storage/vault_storage.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  // Initialise the vault storage
  final storage = VaultStorage.create();
  try {
    await storage.init();
    runApp(MyApp(storage: storage));
  } on VaultStorageError catch (e) {
    // Handle initialisation error appropriately
    debugPrint('Failed to initialise storage: ${e.message}');
    runApp(const ErrorApp());
  }
}

class MyApp extends StatelessWidget {
  final IVaultStorage storage;
  
  const MyApp({super.key, required this.storage});
  
  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'My App',
      home: MyHomePage(storage: storage),
    );
  }
}
```

### Using with Riverpod

Add `flutter_riverpod` and `riverpod_annotation` (version 3 or later of Riverpod), and `build_runner` and `riverpod_generator` as dev dependencies.

Create your provider file: `lib/providers/storage_provider.dart`

```dart
import 'package:riverpod_annotation/riverpod_annotation.dart';
import 'package:vault_storage/vault_storage.dart';

part 'storage_provider.g.dart';

@Riverpod(keepAlive: true)
Future<IVaultStorage> vaultStorage(Ref ref) async {
  final implementation = VaultStorage.create();
  await implementation.init();
  ref.onDispose(() async => implementation.dispose());
  return implementation;
}
```

Run code generation:
```bash
dart run build_runner build
```

Use in your widgets:

```dart
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'providers/storage_provider.dart';

class MyWidget extends ConsumerWidget {
  @override
  Widget build(BuildContext context, WidgetRef ref) {
    return ref.watch(vaultStorageProvider).when(
      data: (storage) => YourWidget(storage: storage),
      loading: () => CircularProgressIndicator(),
      error: (error, stack) => Text('Error: $error'),
    );
  }
}
```

Update your main.dart:

```dart
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'providers/storage_provider.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();

  final container = ProviderContainer();
  try {
    await container.read(vaultStorageProvider.future);
    runApp(
      UncontrolledProviderScope(
        container: container,
        child: const MyApp(),
      ),
    );
  } catch (error) {
    runApp(const ErrorApp());
  }
}
```

### Key-Value Storage

```dart
// Secure data (encrypted)
await storage.saveSecure(key: 'user_token', value: 'jwt_token_here');
await storage.saveSecure(key: 'user_credentials', value: {
  'username': 'john_doe',
  'password': 'hashed_password',
});

// Normal data (faster, unencrypted)
await storage.saveNormal(key: 'theme_mode', value: 'dark');
await storage.saveNormal(key: 'language', value: 'en');

// Retrieve data
final token = await storage.get<String>('user_token', isSecure: true);
final theme = await storage.get<String>('theme_mode', isSecure: false);
```

### File Storage

For images, documents, or binary data:

```dart
import 'dart:typed_data';

Future<void> handleFileStorage(IVaultStorage storage) async {
  final Uint8List imageData = /* from picker/network */ Uint8List(0);

  // Save a secure file (encrypted)
  await storage.saveSecureFile(
    key: 'profile_image',
    fileBytes: imageData,
    originalFileName: 'avatar.jpg',
    metadata: {'userId': '123'}, // optional user metadata
  );

  // Save a normal file (unencrypted)
  await storage.saveNormalFile(
    key: 'cached_document',
    fileBytes: imageData,
    originalFileName: 'document.pdf',
  );

  // Retrieve file bytes by key
  final secureBytes = await storage.getFile('profile_image'); // web auto-downloads
  final normalBytes = await storage.getFile('cached_document', isSecure: false);

  // Delete files
  await storage.deleteFile('profile_image');
  await storage.deleteFile('cached_document');
}
```

On web, `getFile()` auto-downloads using a filename made from the file id and the stored extension. Custom download filenames are not supported in this API.

### Platform-Specific Behaviour

The package handles platform differences automatically:

- **File storage (native)**: Files saved in the app's documents directory
- **File storage (web)**: File bytes stored as `Uint8List` in Hive boxes (browser storage). Legacy base64 data from v3.x is read automatically.
- **MIME types (web)**: Inferred from file extensions for downloads. Unknown types default to `application/octet-stream`.

## Error Handling

All methods throw typed `VaultStorageError` subclasses:

```dart
try {
  await vaultStorage.saveSecure(key: 'k', value: 'v');
  final v = await vaultStorage.get<String>('k', isSecure: true);
} on VaultStorageInitializationError catch (e) {
  debugPrint('Storage not initialised: ${e.message}');
} on VaultStorageReadError catch (e) {
  debugPrint('Read failed: ${e.message}');
} on VaultStorageWriteError catch (e) {
  debugPrint('Write failed: ${e.message}');
} on VaultStorageSerializationError catch (e) {
  debugPrint('Serialization failed: ${e.message}');
}
```

`VaultStorageError` also covers `VaultStorageDeleteError`, `VaultStorageDisposalError`, `UnsupportedPlatformError`, `BoxNotFoundError`, and `AmbiguousKeyError`. Threats throw `SecurityThreatException`, which is not a `VaultStorageError`.

## Storage Management

```dart
// Delete a key from normal, secure, and custom boxes
await vaultStorage.delete('api_key');

// Clear storages
await vaultStorage.clearNormal();
await vaultStorage.clearSecure();
await vaultStorage.clearAll(); // everything, with files; the master key stays

// Inspect keys
final keys = await vaultStorage.keys(includeFiles: true);

// Dispose (e.g., on shutdown)
await vaultStorage.dispose();
```

### Start empty when the key is lost

When the key store loses the master key, the secure data can never be read again, and `init` throws at every start. An app that can load its data from a server can start with empty secure storage instead:

```dart
final storage = VaultStorage.create(startEmptyIfKeyIsLost: true);
```

It is off by default. **Turn it on only when a server holds the data**, and when your app keeps these conditions:

- No other code writes to `secure_box` and `secure_files_box`, the two encrypted boxes of this package.
- Only one Flutter engine or isolate opens the storage. A background isolate that opens it too can lose data.
- All `VaultStorage` objects of the app are created with the same setting of this option.

It works on iPhone and Android, in the documents folder of the app or a folder below it. Everywhere else, and with a `storageDirectory` that is a whole path or holds `..`, it does nothing, because another app can keep files there.

After the two boxes failed to open, `init` looks at their first two records. When at least two records show the same other key and nothing is in doubt, the files get another name in the same folder, such as `secure_box.unreadable-1`, and empty boxes take their place. The renamed files stay encrypted, and nothing reads or deletes them. The encrypted content of files saved with `saveSecureFile` stays in the documents folder too. Normal storage and custom boxes stay as they are. An encrypted custom box whose key is lost still makes `init` throw.

In doubt `init` throws as without the option and renames nothing: a key store that throws, damage at the start of a file, a single record in all, or a first record of more than 1 MiB.

Two rare cases also stay an error, or need a second start, because the app must have stopped at one exact moment: between the renaming of the two files, or while Hive compacted `secure_files_box` before the key was lost, which leaves a `secure_files_box.hivec`. The next start repairs them when two or more records are left in that box, and with one record `init` keeps throwing.

## Performance Tuning

### Configurable Thresholds

Defaults suit most workloads. Override if needed:

```dart
// Optional: customize performance thresholds when creating the storage
final storage = VaultStorage.create(
  config: const VaultStorageConfig(
    jsonIsolateThreshold: 15000, // chars, default 10000
    primitiveStringThreshold: 2000, // chars, default 1000
    base64IsolateThreshold: 100000, // bytes, default 50000
    secureFileStreamingThresholdBytes: 1 * 1024 * 1024, // default 2MB
    secureFileStreamingChunkSizeBytes: 1 * 1024 * 1024, // default 2MB
  ),
);
```

### Background Processing

On native platforms, background isolates handle:
- **JSON**: For values larger than the threshold
- **Base64**: For data larger than the threshold
- **Secure files**: Encryption and decryption; files above the streaming threshold are encrypted in chunks

## Troubleshooting

### Common Initialisation Errors

#### "Failed to get/create secure key"

This happens when `flutter_secure_storage` cannot access the platform's secure storage:

**macOS**: Ensure keychain entitlements are configured (see Platform Setup above)

**Android**: Check that minSdkVersion >= 24 and consider disabling auto-backup

**Solution**: Verify platform setup and restart after changes

#### App Crashes on First Launch

Check that all platform requirements are met, and catch `VaultStorageError` around `init()` as in [Initialise in main()](#initialise-in-main).

#### Web Storage Issues

For web applications:
- Ensure HTTPS is enabled
- Check browser compatibility with WebCrypto
- Verify that local storage is enabled

## Testing

To run tests:

```bash
flutter test
```

## Dependencies

- **`hive_ce_flutter`**: Local storage database
- **`flutter_secure_storage`**: Secure key storage
- **`cryptography_plus`**: AES-GCM encryption of files
- **`web`**: Modern web APIs for web downloads
- **`freerasp`**: Optional runtime security monitoring and jailbreak detection (Android/iOS only)

## Platform Support

- Android
- iOS
- Web
- macOS
- Windows
- Linux

## License

This project is licensed under the MIT License.
