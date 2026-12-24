# Move the workflows and the example to Flutter 3.50.4

Status: Complete

## Outcome + scope

The workflows use Flutter 3.50.4, and the example no longer lists `flutter_localizations`, which it does not use from Flutter 3.50.2 on. Non-goals: the package version, a release, the lowest Flutter version of the package, and library code.
Journeys: N/A — no taps, typed fields, screens or messages change.

## Sources + coverage

Sources: N/A — the request to repair what stops the next check of this project is the only source.
Deliverables: None

## Repository context

Owners: `.github/workflows/flutter.yml` and `.github/workflows/publish.yml` name the Flutter release; `example/pubspec.yaml` and `example/pubspec.lock` hold the packages of the example.
Same cause: N/A — a move to a newer tool release, no wrong behaviour.
Single source: The Flutter release stands in both workflow files; all five places move together. No other file sets it.

## Decisions + authorization

Blockers: None
Handoff: Approval
Authority: The owner asked on 2026-12-24 for all repairs in the projects. A merge publishes nothing, because the package version stays 6.0.0.

## Acceptance + steps

- [x] Logic: the example builds its texts without `flutter_localizations` → `example/test/core/widgets_accessibility_test.dart` and `example/test/app/my_app_test.dart::selecting a stored key from the dropdown retrieves its value` pass on Flutter 3.50.4.
- [x] Logic: the package keeps its behaviour → N/A — no library code changes; all package tests pass on Flutter 3.50.4.

## Baseline + execution

Result: Passed
Evidence: On `origin/main`, Flutter 3.50.4 generates the texts of the example from `material_ui`, so `flutter_localizations` has no reader left. Flutter 3.50.0 still generates an import of it, which is why the release moves in the same change.
Execution: One builder; a separate reviewer that did not write the change.

## Risks + recovery

An example user on Flutter 3.47 to 3.50.1 must update Flutter; the package itself still supports 3.38. Recovery: revert the merge commit.

## ux_reference

N/A — no visible surface changes.

## Verification

Result: Passed
Evidence: On Flutter 3.50.4 `dart analyze --fatal-infos .` reports nothing, 468 package tests and 19 example tests pass, `flutter pub get --enforce-lockfile` keeps both lock files, and `python3 .hooks/hard-eng.py check --base origin/main` passes. A separate reviewer also built the example for the web.
E2E: N/A — no journey changes; the app's own tests cover its screens.
Real service: N/A — no outside service is called.
AI calls: N/A — none.
Retro: None — no failed check or correction of the change.

Delivery target: Merge
Delivery: Pending — pull request to `main`; the merge publishes nothing.
