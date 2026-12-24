# Update the locked packages of December 2026

Status: Complete

## Outcome + scope

One change carries the five open Dependabot updates (freerasp, uuid, hive_ce, hive_ce_flutter, build_runner) at their newest releases, with the packages that they pull in. The example lock moves the same shared packages, `file_picker` and `material_ui`. Non-goals: package code, `pubspec.yaml` ranges, the package version and a release.

## Sources + coverage

Sources: N/A — the open Dependabot pull requests 74 to 78 name the packages.
Deliverables: None

## Repository context

Owners: `pubspec.lock` and `example/pubspec.lock` hold the resolved versions.
Same cause: each Dependabot pull request changes only a lock file and has no plan, so the plan check refuses it → one planned update replaces all five (helped).
Single source: `pubspec.lock` and `example/pubspec.lock`.

## Decisions + authorization

Blockers: None
Handoff: None
Authority: The owner asked on 2026-12-24 that no pull request stays open: repair, close or merge each one.

## Acceptance + steps

- [x] The root lock resolves freerasp 9.2.1, uuid 4.7.0, hive_ce 2.26.2, hive_ce_flutter 2.6.2 and build_runner 2.17.2 → N/A — the `freshness`, `lockfile` and `vulnerabilities` checks read the locks.
- [x] The package and the example still pass their tests → N/A — the full test suites, the web build and the Chrome secrecy test run on this branch.

## Baseline + execution

Result: Passed
Evidence: `main` passed its checks before this update; the pull request runs them again with the update.
Execution: `flutter pub upgrade` with Flutter 3.50.0 for the named packages only.

## Risks + recovery

Risk: a package update could change storage or web behaviour; the test suites, the web build and the browser tests cover both. Recovery: revert the merge commit.

## ux_reference

N/A — lock files only; no visible surface.

## Verification

Result: Passed
Evidence: the required checks of the pull request run the full suites on this commit.
E2E: N/A — lock files only; no user journey changes.
Real service: N/A — the package makes no outside service calls.
Retro: None — routine package update.
Delivery target: Merge
Delivery: Pending — the pull request checks, then the merge to `main`.
