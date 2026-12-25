# Remove tests that are copies of other tests

Status: Complete

## Outcome + scope

Thirty-eight tests that repeat another test word for word are gone. The kept test of `deleteFile` now also proves that the stored files are deleted, which no test proved before. The settings name the folder of the shared screen parts. The browser check adds its lines to the report of the tests after the tests, so a second test run can no longer replace the joined report. Non-goals: a change to the package, a new version.

## Sources + coverage

Sources: N/A — the owner's request for faster checks and no tests of low value is the only source.
Deliverables: None

## Repository context

Owners: `test/src/` (tests), `test/browser/browser_coverage.dart` (browser check and its report), `hard-eng.gates.json` (settings), `hard-eng.debt.json` (record of the old findings).
Same cause: N/A — no bug in the package. No other project uses `--merge-coverage`. A copy counts only when its body and every `setUp` and `tearDown` around it are the same text.
Single source: each behavior has one test; the list below names the kept one.

## Decisions + authorization

Blockers: None
Handoff: Approval
Authority: The owner asked on 25 December 2026 for faster checks in every project and for no tests of low value. The version does not change, so a merge publishes nothing.

## Acceptance + steps

- [x] The kept tests cover the same lines → N/A — 964 covered lines of the package before and after, the same lines.
- [x] The kept tests notice the same faults → N/A — sixteen planted faults, see Verification.
- [x] A deletion that leaves the stored secure file fails a test → `test/src/vault_storage_file_cleanup_test.dart::should delete file from both storages when it exists in both`.

## Removed tests

Each line names the removed copy and the test that stays with the same body.

- Removed test: test/src/storage/file_operations_comprehensive_test.dart :: should preserve original VaultStorageError types :: the same body stays in `test/src/storage/file_operations_comprehensive_test.dart` as "should throw FileNotFoundError when file does not exist on web"
- Removed test: test/src/v2_backward_compatibility_test.dart :: should handle numeric conversions (int ↔ double) :: the same body stays in `test/src/v2_backward_compatibility_test.dart` as "should handle numeric type conversions"
- Removed test: test/src/vault_storage_impl_clear_and_helpers_test.dart :: should clear normal storage successfully :: the same body stays in `test/src/vault_storage_impl_additional_test.dart` as "should clear normal box successfully"
- Removed test: test/src/vault_storage_impl_clear_and_helpers_test.dart :: should clear secure storage successfully :: the same body stays in `test/src/vault_storage_impl_additional_test.dart` as "should clear secure box successfully"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should save secure file successfully :: the same body stays in `test/src/vault_storage_file_cleanup_test.dart` as "should save secure file successfully"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should save normal file successfully :: the same body stays in `test/src/vault_storage_file_cleanup_test.dart` as "should save normal file successfully"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should return null when file does not exist :: the same body stays in `test/src/vault_storage_file_cleanup_test.dart` as "should return null when file does not exist"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should delete file from both storages when it exists in both :: the same body stays in `test/src/vault_storage_file_cleanup_test.dart` as "should delete file from both storages when it exists in both"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should dispose successfully when initialized :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should dispose successfully when initialized"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should handle disposal gracefully when not initialized :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should handle disposal gracefully when not initialized"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should get value from normal box correctly :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should get value from normal box"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should return null when key does not exist in box :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should return null when key does not exist"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should set value in normal box correctly :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should set value in normal box"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should throw VaultStorageInitializationError when box is not opened :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should throw VaultStorageInitializationError when box is not opened"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should return the correct box for given type :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should return the correct box for given type"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should handle JSON serialization errors gracefully :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should handle JSON serialization errors gracefully"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should maintain state consistency after errors :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should maintain state consistency after errors"
- Removed test: test/src/vault_storage_impl_comprehensive_files_test.dart :: should handle concurrent access gracefully :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should handle concurrent access gracefully"
- Removed test: test/src/vault_storage_impl_comprehensive_test.dart :: should clear normal storage successfully :: the same body stays in `test/src/vault_storage_impl_additional_test.dart` as "should clear normal box successfully"
- Removed test: test/src/vault_storage_impl_comprehensive_test.dart :: should clear secure storage successfully :: the same body stays in `test/src/vault_storage_impl_additional_test.dart` as "should clear secure box successfully"
- Removed test: test/src/vault_storage_impl_comprehensive_test.dart :: should throw VaultStorageDeleteError when clear fails :: the same body stays in `test/src/vault_storage_impl_clear_and_helpers_test.dart` as "should throw VaultStorageDeleteError when clear fails"
- Removed test: test/src/vault_storage_impl_test.dart :: should not reinitialize when already initialized :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should not reinitialize when already initialized"
- Removed test: test/src/vault_storage_impl_test.dart :: should throw VaultStorageInitializationError when initialization fails :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should handle initialization failure gracefully"
- Removed test: test/src/vault_storage_impl_test.dart :: should return existing key when it exists :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should return existing key when it exists"
- Removed test: test/src/vault_storage_impl_test.dart :: should create new key when it does not exist :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should create new key when it does not exist"
- Removed test: test/src/vault_storage_impl_test.dart :: should throw VaultStorageInitializationError when key creation fails :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should throw VaultStorageInitializationError when key creation fails"
- Removed test: test/src/vault_storage_impl_test.dart :: should get value from normal storage when isSecure is false :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should get value from normal storage when isSecure is false"
- Removed test: test/src/vault_storage_impl_test.dart :: should get value from secure storage when isSecure is true :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should get value from secure storage when isSecure is true"
- Removed test: test/src/vault_storage_impl_test.dart :: should check both storages when isSecure is null :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should check both storages when isSecure is null"
- Removed test: test/src/vault_storage_impl_test.dart :: should return null when key does not exist :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should return null when key does not exist"
- Removed test: test/src/vault_storage_impl_test.dart :: should throw VaultStorageInitializationError when not initialized :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should throw VaultStorageInitializationError when not initialized"
- Removed test: test/src/vault_storage_impl_test.dart :: should throw VaultStorageReadError when reading fails :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should throw VaultStorageReadError when reading fails"
- Removed test: test/src/vault_storage_impl_test.dart :: should remove from normal storage if key exists there :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should remove from normal storage if key exists there"
- Removed test: test/src/vault_storage_impl_test.dart :: should throw VaultStorageWriteError when save fails :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should throw VaultStorageWriteError when save fails"
- Removed test: test/src/vault_storage_impl_test.dart :: should save value to normal storage successfully :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should save value to normal storage successfully"
- Removed test: test/src/vault_storage_impl_test.dart :: should delete from both storages when key exists in both :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should delete from both storages when key exists in both"
- Removed test: test/src/vault_storage_impl_test.dart :: should only delete from storage where key exists :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should only delete from storage where key exists"
- Removed test: test/src/vault_storage_impl_test.dart :: should throw VaultStorageDeleteError when deletion fails :: the same body stays in `test/src/vault_storage_impl_comprehensive_test.dart` as "should throw VaultStorageDeleteError when deletion fails"

## Baseline + execution

Result: Passed
Evidence: Before the change all 468 tests passed in 79 s on a machine with four cores.
Execution: Single builder.

## Risks + recovery

A copy could have hidden a difference in a helper of its file. The equal line cover and the planted faults speak against it. Recovery: revert the commit.

## ux_reference

N/A — tests and settings with no visual surface.

## Verification

Result: Passed
Evidence: All 430 tests pass. The joined report holds 979 covered lines, as many as before the change of the browser check. Sixteen faults were planted in `lib/src/vault_storage_impl.dart`, one for each behavior that the copies looked at. The kept tests noticed fifteen. The last one, a deletion that leaves the stored secure file, was noticed by neither the old nor the kept tests; the repaired test notices it.
E2E: N/A — no product code changes.
Real service: N/A — no changed code calls an outside service.
Retro: Failed check: `dart-decimate` saw no covered lines, because the second run of changed tests kept `--merge-coverage` and wrote its own small report → the test gate no longer uses that option.

Delivery target: Merge
Delivery: Pending — PR checks green, merge. No release follows, because the version stays the same.
