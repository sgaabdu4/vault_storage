/// A utility class that holds constant values for storage keys.
abstract final class StorageKeys {
  /// The secure storage key that holds the master encryption key for the secure Hive box.
  static const secureKey = 'hive_encryption_key';

  // Box names
  static const secureBox = 'secure_box';

  /// The name of the Hive box used for storing non-sensitive, unencrypted key-value pairs.
  static const normalBox = 'normal_box';

  /// The name of the Hive box used for storing file data, such as images or documents.
  static const secureFilesBox = 'secure_files_box';

  /// The name of the Hive box used for storing non-sensitive file data without encryption.
  static const normalFilesBox = 'normal_files_box';

  /// The folder [name] in the documents folder [documents].
  static String folderIn(String documents, String name) => '$documents/$name';

  /// The file that Hive gives the box [name], in its folder.
  static String boxFile(String name) => '/$name.hive';

  /// The file of the box [name] once its key is lost. Hive does not open it.
  static String unreadableBoxFile(String name, int number) => '/$name.unreadable-$number';
}
