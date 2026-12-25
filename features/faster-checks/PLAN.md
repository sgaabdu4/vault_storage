# Remove tests that are copies of other tests

Status: Complete

## Outcome + scope

Thirty-eight tests that repeat another test word for word are gone. The kept test of `deleteFile` now also proves that the stored files are deleted, which no test proved before. The settings name the folder of the shared screen parts. Non-goals: a change to the package, a new version.

## Sources + coverage

Sources: N/A — the owner's request for faster checks and no tests of low value is the only source.
Deliverables: None

## Repository context

Owners: `test/src/` (tests), `hard-eng.gates.json` (settings), `hard-eng.debt.json` (record of the old findings).
Same cause: N/A — no bug in the package. A copy counts only when its body and every `setUp` and `tearDown` around it are the same text.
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

- `file_operations_comprehensive_test.dart`: should preserve original VaultStorageError types → `file_operations_comprehensive_test.dart`: should throw FileNotFoundError when file does not exist on web
- `v2_backward_compatibility_test.dart`: should handle numeric conversions (int ↔ double) → `v2_backward_compatibility_test.dart`: should handle numeric type conversions
- `vault_storage_impl_clear_and_helpers_test.dart`: should clear normal storage successfully → `vault_storage_impl_additional_test.dart`: should clear normal box successfully
- `vault_storage_impl_clear_and_helpers_test.dart`: should clear secure storage successfully → `vault_storage_impl_additional_test.dart`: should clear secure box successfully
- `vault_storage_impl_comprehensive_files_test.dart`: should save secure file successfully → `vault_storage_file_cleanup_test.dart`: should save secure file successfully
- `vault_storage_impl_comprehensive_files_test.dart`: should save normal file successfully → `vault_storage_file_cleanup_test.dart`: should save normal file successfully
- `vault_storage_impl_comprehensive_files_test.dart`: should return null when file does not exist → `vault_storage_file_cleanup_test.dart`: should return null when file does not exist
- `vault_storage_impl_comprehensive_files_test.dart`: should delete file from both storages when it exists in both → `vault_storage_file_cleanup_test.dart`: should delete file from both storages when it exists in both
- `vault_storage_impl_comprehensive_files_test.dart`: should dispose successfully when initialized → `vault_storage_impl_clear_and_helpers_test.dart`: should dispose successfully when initialized
- `vault_storage_impl_comprehensive_files_test.dart`: should handle disposal gracefully when not initialized → `vault_storage_impl_clear_and_helpers_test.dart`: should handle disposal gracefully when not initialized
- `vault_storage_impl_comprehensive_files_test.dart`: should get value from normal box correctly → `vault_storage_impl_clear_and_helpers_test.dart`: should get value from normal box
- `vault_storage_impl_comprehensive_files_test.dart`: should return null when key does not exist in box → `vault_storage_impl_clear_and_helpers_test.dart`: should return null when key does not exist
- `vault_storage_impl_comprehensive_files_test.dart`: should set value in normal box correctly → `vault_storage_impl_clear_and_helpers_test.dart`: should set value in normal box
- `vault_storage_impl_comprehensive_files_test.dart`: should throw VaultStorageInitializationError when box is not opened → `vault_storage_impl_clear_and_helpers_test.dart`: should throw VaultStorageInitializationError when box is not opened
- `vault_storage_impl_comprehensive_files_test.dart`: should return the correct box for given type → `vault_storage_impl_clear_and_helpers_test.dart`: should return the correct box for given type
- `vault_storage_impl_comprehensive_files_test.dart`: should handle JSON serialization errors gracefully → `vault_storage_impl_clear_and_helpers_test.dart`: should handle JSON serialization errors gracefully
- `vault_storage_impl_comprehensive_files_test.dart`: should maintain state consistency after errors → `vault_storage_impl_clear_and_helpers_test.dart`: should maintain state consistency after errors
- `vault_storage_impl_comprehensive_files_test.dart`: should handle concurrent access gracefully → `vault_storage_impl_clear_and_helpers_test.dart`: should handle concurrent access gracefully
- `vault_storage_impl_comprehensive_test.dart`: should clear normal storage successfully → `vault_storage_impl_additional_test.dart`: should clear normal box successfully
- `vault_storage_impl_comprehensive_test.dart`: should clear secure storage successfully → `vault_storage_impl_additional_test.dart`: should clear secure box successfully
- `vault_storage_impl_comprehensive_test.dart`: should throw VaultStorageDeleteError when clear fails → `vault_storage_impl_clear_and_helpers_test.dart`: should throw VaultStorageDeleteError when clear fails
- `vault_storage_impl_test.dart`: should not reinitialize when already initialized → `vault_storage_impl_comprehensive_test.dart`: should not reinitialize when already initialized
- `vault_storage_impl_test.dart`: should throw VaultStorageInitializationError when initialization fails → `vault_storage_impl_comprehensive_test.dart`: should handle initialization failure gracefully
- `vault_storage_impl_test.dart`: should return existing key when it exists → `vault_storage_impl_comprehensive_test.dart`: should return existing key when it exists
- `vault_storage_impl_test.dart`: should create new key when it does not exist → `vault_storage_impl_comprehensive_test.dart`: should create new key when it does not exist
- `vault_storage_impl_test.dart`: should throw VaultStorageInitializationError when key creation fails → `vault_storage_impl_comprehensive_test.dart`: should throw VaultStorageInitializationError when key creation fails
- `vault_storage_impl_test.dart`: should get value from normal storage when isSecure is false → `vault_storage_impl_comprehensive_test.dart`: should get value from normal storage when isSecure is false
- `vault_storage_impl_test.dart`: should get value from secure storage when isSecure is true → `vault_storage_impl_comprehensive_test.dart`: should get value from secure storage when isSecure is true
- `vault_storage_impl_test.dart`: should check both storages when isSecure is null → `vault_storage_impl_comprehensive_test.dart`: should check both storages when isSecure is null
- `vault_storage_impl_test.dart`: should return null when key does not exist → `vault_storage_impl_comprehensive_test.dart`: should return null when key does not exist
- `vault_storage_impl_test.dart`: should throw VaultStorageInitializationError when not initialized → `vault_storage_impl_comprehensive_test.dart`: should throw VaultStorageInitializationError when not initialized
- `vault_storage_impl_test.dart`: should throw VaultStorageReadError when reading fails → `vault_storage_impl_comprehensive_test.dart`: should throw VaultStorageReadError when reading fails
- `vault_storage_impl_test.dart`: should remove from normal storage if key exists there → `vault_storage_impl_comprehensive_test.dart`: should remove from normal storage if key exists there
- `vault_storage_impl_test.dart`: should throw VaultStorageWriteError when save fails → `vault_storage_impl_comprehensive_test.dart`: should throw VaultStorageWriteError when save fails
- `vault_storage_impl_test.dart`: should save value to normal storage successfully → `vault_storage_impl_comprehensive_test.dart`: should save value to normal storage successfully
- `vault_storage_impl_test.dart`: should delete from both storages when key exists in both → `vault_storage_impl_comprehensive_test.dart`: should delete from both storages when key exists in both
- `vault_storage_impl_test.dart`: should only delete from storage where key exists → `vault_storage_impl_comprehensive_test.dart`: should only delete from storage where key exists
- `vault_storage_impl_test.dart`: should throw VaultStorageDeleteError when deletion fails → `vault_storage_impl_comprehensive_test.dart`: should throw VaultStorageDeleteError when deletion fails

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
Evidence: All 430 tests pass. Sixteen faults were planted in `lib/src/vault_storage_impl.dart`, one for each behavior that the copies looked at. The kept tests noticed fifteen. The last one, a deletion that leaves the stored secure file, was noticed by neither the old nor the kept tests; the repaired test notices it.
E2E: N/A — no product code changes.
Real service: N/A — no changed code calls an outside service.
Retro: No repeated failure.

Delivery target: Merge
Delivery: Pending — PR checks green, merge. No release follows, because the version stays the same.
