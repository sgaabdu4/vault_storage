# Plan stage checks

## Plan checks

Load for planning-stage checks or plan validation failures. Use [HE Plan](../../he-plan/SKILL.md) for readiness + authorization; [PLAN.md](../../he-plan/templates/PLAN.md) owns required fields.

Ready/Complete plans need an explicit `E2E:` disposition and a `Real service:` line ([HE-REAL-SERVICE-RUN](requirements.md#he-real-service-run)). When reopening or validating an older plan, derive it from that plan's recorded runtime evidence or a concrete inapplicability reason; missing evidence remains pending. Do not relabel historical tests as fresh execution or turn local proof into remote delivery.

| Command                                                  | Required declaration                                                                                                                                                             |
| -------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `python3 .hooks/hard-eng.py check --plan-stage Draft`    | Filled plan; permits pending baseline/intermediate verification.                                                                                                                 |
| `python3 .hooks/hard-eng.py check --plan-stage Ready`    | Ready or Complete; baseline Passed with evidence; UX Passed with a rendered Existing/New/Mock proposal image or reasoned N/A; explicit E2E disposition; no declared blockers.    |
| `python3 .hooks/hard-eng.py check --plan-stage Complete` | Complete; above requirements + implementation evidence, no unchecked requirements, and no pending local E2E. Deployment-only E2E requires Deploy and configured delivery checks. |

Each command also runs native project checks, [HE-COMMENT-LINES](requirements.md#he-comment-lines), [HE-NO-SWITCH-OFF](requirements.md#he-no-switch-off), [HE-UI-SOURCE](requirements.md#he-ui-source), [HE-ENV-CONFIG](requirements.md#he-env-config) and the [requirement registry](requirements.md#he-requirement-registry) check (`--quick` runs them too), except in CI when the same tree already passed the required checks (a push that lands one merged PR that passed, or a release PR from the `shipping.base` branch whose head commit passed), or when the change is a verified scaffold-only update. Without `--base`, a plan-stage command compares with the commit the branch left on the `shipping.base` remote branch when that commit's required CI checks passed, so only changed packages and their dependents run; otherwise every package runs. `check --quick`, used only by the Stop hook, runs just the gates whose role is `format`, `lint`, `format-lint`, `types`, `annotations`, `typing-style`, `imports`, `focused-tests` or `secrets-files`, so no test suites, over the files changed since the later of the session's start and the last commit already on any remote branch (pushed commits passed pre-push); it checks the text of a plan as the full check does. When a `Regression:` row names a file that the branch changed, `check --quick` also judges the [branch checks](../../he-plan/references/branch-checks.md), and fails on each fault. It does not repeat a pass for the same commit and rows. It gives no fault for a row whose test no commit of the branch adds; the full check judges that row. `check --quick` also proves each `Regression:` row whose test is committed and whose fix is written; the fix can still be uncommitted. It starts no test for a Dart row and prints `regression proof owed` for it; the full check proves that row. It skips a row whose test is not committed, and prints nothing for it. For the proof it runs only that test: first on the present code and, when the test passes there, on the code before the fix. It fails when the test passes on the code before the fix, or when the test runner reports an error, not a failure, for the test or its file on the code before the fix. A missing import inside the test body is a failure of the test, so it proves the row. It also fails when the test runs and fails on the present code, or when the test runner reports it there as an expected failure, such as a pytest `xfail`; with `--plan-stage Ready` these two results print `regression proof owed` and do not fail. It also prints `regression proof owed` with the reason, and does not fail, when the test is skipped here, when the test runner reports the test as an expected failure on the code before the fix, when the present code gives an error in the set-up of the test or when its file does not load, when the test passes on the present code but its run ends with an exit code other than 0, when the run gives no report or does not end within the time limit, or when this check cannot run that one test, such as an Xcode test off macOS. An owed row is not proved; it stays open until a later check proves it. It reuses a passed proof, but not in a Bun project with no Bun lock file or with an installed package that it cannot read. It runs the whole proof again after a change of the test or of another test file that the branch changed, of the tests gate in `hard-eng.gates.json`, of a settings file that an option of the gate's command names (such as `pytest -c`), or of the installed Hard Eng, and after an install or removal of a package in `.venv` or `node_modules`. It does the same when one of these files changes or is added in the folder of the test, in the folder of its package or in a folder above them: a pytest settings file (such as `pyproject.toml`), `uv.toml`, `uv.lock`, `poetry.lock`, `package.json`, `bunfig.toml` or a Bun lock file. It also does this after a rebase that changes a fix file of the row, or a file that a commit of the branch changed before the fix. When a commit changes a fix file of the row, it runs the test again on the present code only. It can keep the proof after a change of another file or of a variable that the test uses, also after a rebase; only the full check sees that change. Ordinary `check` runs every gate and requires Complete for non-Markdown changes; Markdown-only planning can stop at Draft/Ready. A passing `check --plan-stage Ready` without `--quick`, `--static`, `--gate` or `--shard` prints the limits of each gate kind it judged. When the remote base branch's `hard-eng.gates.json` sets `shipping.pre_push_checks` to `"ci"`, pre-push runs no full check, and a local `check` skips the test, security, performance and coverage-reading (Fallow, dart-decimate) gates, prints their names and, when the check passes, prints `no gate failed here; owed to CI: <names>`. Setup writes that value [under set conditions](../../he-ship/references/checks.md). The PR's CI run is then the full-check proof, and `check --full` runs every gate locally. Stop checks at Ready while every unfinished applicable plan is Ready with Verification Pending (a build in progress), unless a line of the turn opens with the HE Build handoff `Ready for ship —`. Changed root/feature plans take precedence; otherwise active plans apply. An unchanged historical Complete plan cannot cover new work relative to a known base. Missing bases fail plan validation; a new branch's zero base, or a rewritten branch whose old remote tip is not an ancestor (such as a reused `hard-eng/update`), compares with its merge base on the `shipping.base` remote branch, and an unborn repository or missing remote branch uses Git's empty tree (the whole initial snapshot; HE-UI-SOURCE judges nothing there). Unchanged Complete plans keep their recorded rules: a missing `E2E:` field fails only once the plan is edited. Unchanged repositories can still be audited without inventing a task plan. Without an applicable plan, `check` prints `Size: small` and waives only the plan requirement when the whole branch change is documentation or small (README, Plan); otherwise it prints `Size: big, because …` and fails.

A full and a static run (`--static`, also with `--quick`) name every rule finding and every gate failure in one run; `--quick` alone, as at the end of a turn, stops at the first group of rule findings. A run that asks for no Complete stage also lists the changed screens that no clean `look` judged.

When you end your turn, the Stop hook runs `check --quick`, which judges the taken plans too. When that first check refuses, no gate failed and there is a taken plan, the hook runs `check --quick` a second time without the taken plans. When the second check passes, the turn can end. When it refuses too, the hook shows the first refusal and below it what the second check found: fix only what is below, and do not edit the taken plans.

The first refusal also stays when a file changed after the first check or when the second check cannot run. This is the one exception to the unchanged plan validation of `check --quick`.

A refusal by a plan rule or by a rule such as HE-COMMENT-LINES is not a failed gate. The hook does not remember a pass of the second check, so it checks again at the end of your next turn.

A taken plan is a Ready or Complete plan that your branch got from the branch that it was made from, and did not change: its text is the same as at the commit where your branch started. Another branch must still hold that commit; a pushed copy of your own branch does not count. A Draft plan is never a taken plan. When Git cannot tell where your branch started, no plan is a taken plan.

A plan that this checkout committed after your session started is your own, also on a new branch. So is one that you changed while you finished a stopped merge or rebase. When you only finish a merge or a rebase that stopped at another file, the plan stays a taken plan. When `git reflog` lost lines after your session started, no plan is a taken plan.

When the base branch holds the commit where your branch started, only a Ready plan is a taken plan. So a branch that was made from the base branch takes no Complete plan, also when the base branch changed that plan later. Also, a Complete plan is not a taken plan when the tip of the base branch holds the same text.

For these two rules, the base branch is the `shipping.base` branch, the local one and the one on `origin`. A project with no shipping policy has these base branches: the local `main`, `main` on `origin`, the default branch of `origin` as it is on `origin`, and the local `master`. No other name counts. A rule applies when any one of these branches holds the commit, or has the same text at its tip.

The second check judges your branch as if the taken plans did not exist. So a taken plan covers no change there: a change that needs a plan needs one that your branch wrote or changed, or the second check refuses too. It still judges, as the first check does, each parent plan that a [step plan](#step-plans) names in its `Parent:` line, when your branch wrote or changed that step plan or when that step plan is Draft. Only the Stop hook runs a second check. A `check` that you start, pre-push and CI judge a taken plan like any other plan.

Draft Stop requires an explicit `Handoff: Clarification` with a real prerequisite question, or `Handoff: Approval` with baseline, UX and E2E planning evidence. Missing/invalid declarations and incomplete approval evidence block; a clarification does not waive another plan's requirements. This is a declared handoff check, not a trusted approval record, proof of the conversation's meaning or host compliance. See [HE Plan](../../he-plan/SKILL.md#readiness--authorization).

Plan-only edits after a matching passed baseline → use the same stage command with `--base HEAD` to validate the plan and affected checks. The baseline must cover the current code/configuration/environment; `--base HEAD` cannot substitute for that proof. Uncommitted code/config changes remain in the comparison, unknown impact retains full scope, and required pre-push/CI checks still run. Do not repeat the whole application suite solely for plan wording or a Draft-to-Ready declaration change.

The check validates structure + declarations, not evidence truth, approval, relevance or delivery chronology. A passing Draft/Ready run is not implementation completion. Baseline Exception is rejected. If the Ready or Complete command fails, return the same plan to Draft with the actual blocker; do not replace failure with N/A or leave a false Ready/Complete claim. Starting failures follow [baseline repair](#baseline-repair); build regressions stay in their current effort. Neither route may weaken checks to bypass actual findings.

## Affected selection

The check compares `hard-eng.gates.json` with its version at the base.

- Changed entries: when no rule below selects every package, the check selects each package whose own entry is new or changed, the root package `.`, and each package with an `impact_inputs` path that is or contains the file.
- Dependents: CI also selects the packages that depend on a selected package. Before push, the check leaves them to CI.
- Every package that the changed file still lists, in CI and before push: an entry was removed or its path changed, the existing entries have another order, a top-level key other than `packages` changed, one of the two versions cannot be read, or spaces or key order changed and nothing else did.
- Unknown key: when the file has a top-level key that Hard Eng does not know, each change of the file selects every package, even when that key did not change. The known keys are the fields of `GateConfig` in `.hooks/gate_config.py`.
- Hard Eng update: these rules also apply when the update changed this file. An installed file selects no package while it equals the verified release; the shared checks run as for any other changed file. After a hand edit, a file in `.hooks/` or `.agents/skills/he/` selects every package, also when it is a Markdown file.
- Cause: when one of these rules selects every package, the check prints `Checking every package:` with the cause.
- Tests that stay full: before push, the related-tests rule does not narrow Python and Dart tests, a test command that chains scripts, or `bun test` with a coverage threshold in `bunfig.toml`. When a selected package has a Fallow gate that reads coverage, the rule narrows no JavaScript tests.

## Cited CI run

The `E2E:` line may cite the CI run of the full suite instead of a local run: `E2E: Passed — CI <run URL> on <40-character commit>: <journey and result>`. A changed Complete plan that cites a run is checked from this machine: Hard Eng asks GitHub about the run with the call that `ship ready` makes, so `gh` must be signed in. Write the run URL as `https://github.com/<owner>/<repo>/actions/runs/<id>`, with no `/attempts` or `/job` ending. The cite passes only when all of these hold:

- The owner and repository in the URL match the `origin` remote.
- The run finished, passed and tested the cited commit.
- Every `shipping.checks` check passed on that commit within `ci_seconds`, with none skipped.
- When `shipping.checks` lists `local-stack`, or a workflow has the step named below, the run's `local-stack` job ran and passed its step `Start the local stack and run the E2E suite on environments/local.json`. Use that step name only in the generated `local-stack` job. The job skips that step when the impact step proved the commit or nothing it covers changed, so such a run is not proof. A project's own job is checked like any other required check.
- The cited commit is `HEAD`, or an earlier commit of this branch from which `HEAD` differs only in `PLAN.md` files (at the root or under `features/`). A rebase after the run changes the commits, so the cite then needs a new CI run of the rebased commit.

A run of another commit, a failed or unfinished run, or a skipped check is not proof. A run exists only after a push. So write the line with the focused test result, push, let CI finish, then replace the line in a commit that changes only plan files. A big change needs a `challenge` record for that commit before the next push; when the latest completed review of the branch is clean and only `PLAN.md` files changed since that reviewed commit, running `challenge` writes a carried clean record for HEAD directly without calling a reviewer model. The cite works only for a GitHub run; the check does not read any other link. Inside CI this check is skipped. A passing proof is saved in the git folder, so the next check does not ask GitHub again.

## Dated real-service run

A real-service run can be due on a later date, for example on a staging project that opens next week. The finished code can then go to a PR before the run. Write the due date at the end of the line, in this one form:

`Real service: Required — <service>: <the calls that will run>, due <YYYY-MM-DD>`

- Plan = `Status: Ready`, with `Result: Pending` and real `Evidence:` text in Verification. Every other row meets the Complete rules: ticked boxes, `Blockers: None`, E2E evidence, `Retro:` and `Delivery target:`.
- Passes = at a push to a task branch, and in the CI run of a PR into `shipping.base`. The date must be today or later, in UTC. A plan that has step plans never passes by a date.
- Refused = a line with no date, a past date or another date form, and any other open row. A local `check` that asks for Complete refuses the plan too. A push to the base branch, or a PR into any other branch such as a release, also refuses it. A merge queue and a merge train also refuse it.
- Merge = `ship` refuses the branch at `ready`, `merge` and `delivered` until the run is done. Then write `Passed`, set the plan to Complete and push. When the first PR is already merged, make that change in a new PR; `delivered` then passes for the first one. The date never moves the run to after the merge ([HE-REAL-SERVICE-RUN](requirements.md#he-real-service-run)).
- Review = a big change needs its `challenge` record before this push, as with a Complete plan.

## Delivery target and later facts

- `check --plan-stage Ready` without `--quick` prints a changed plan's target when it is `PR` and the shipping settings deliver with `Merge` or `Deploy`. The line refuses nothing. If the user asked for the merge, correct the target before the review.
- Facts that arrive after the merge go in a comment on the merged PR. Examples are a deploy ID, a phone check and a store review. Open no PR that only adds them to the plan.

## Cited proof in Usability lines

The full local check reads the `Pass` lines under `Rules:` that the branch adds or changes in a Complete plan. It refuses a line that cites proof which is not there. Only these two forms are citations:

- Capture = one path in backticks, with a folder and no space, that ends in a picture, PDF or video suffix. Example: `captures/home-390.png`. The file must exist under the repository root or the plan's folder, or at the branch point, as a file that the branch replaces does. A path that starts with `/` is a served address and no citation. The `No clutter` line names removed things, so a path there is no citation.
- Look = `judged in the look run`. `by` or `from` can replace `in`, `record` can replace `run`, and one word can stand before `look`. A clean `look` record must back the current head and show a screen of this plan. The record names the plan (`look --plan <plan>`), or it read an image from a route on the `Surface:` line. With no route on that line, the record must name the plan.

All other text keeps its result, so judge that evidence yourself. CI, the Stop hook, pre-push and `ship` do not check these citations.

## Baseline repair

```mermaid
flowchart TD
  F[Failed baseline: feature stays Draft + blocked] --> A{Repair + main delivery authorized?}
  A -->|No| Q[Resolve only missing scope or prerequisite]
  A -->|Yes| R[Separate repair plan + task branch]
  R --> B[HE Build: baseline repairs only from truthful Draft]
  B --> C[All native checks pass + repair plan Complete]
  C --> S[HE Ship: merge repairs + verify main CI and delivery]
  S --> N[Fresh feature branch from verified main + new baseline]
  click B "../../he-build/SKILL.md"
  click S "../../he-ship/SKILL.md"
```

- Repair scope = all actual enforced baseline failures, including pre-existing debt and findings unrelated to the task or surfaced by a newer tool release; age, effort or relevance is not an exemption. Correct proven false positives only under the existing [native exception rule](gates.md#adapt--repair-checks). Reuse valid user authorization; otherwise ask for the missing repair/delivery scope.
- Repair is the sole failed-baseline implementation route: record failures, bounded repair steps + intended proof before edits. The repair plan stays `Status: Draft` with `Handoff: Clarification`, and its Blockers name the failed gates. The Stop check refuses a Draft plan beside code edits, so run `python3 .hooks/hard-eng.py check --plan-stage Draft --full` after each fix; `--full` also runs the gates that a default check leaves to CI. Set the plan Ready only after reruns pass every gate and package that Blockers names. Preserve the original failed evidence; after repair, record the passing rerun as current baseline and complete normal build checks. Never declare Ready while checks fail.
- Feature resumes only after the repair revision is on the intended main branch and required CI/delivery checks pass. An open PR or local pass is insufficient. Keep repair and feature plans/diffs separate; apply the feature's original authorization and readiness rules after updating its baseline.

## Freshness repairs

- A freshness failure lists every pin that today's cutoff reaches, at today's targets, not only the pins that fail at the merge base. One repair then clears what the next move of the merge base would flag.
- A pin that the merge base already holds: upgrade it in a separate PR before other work, as a [baseline repair](#baseline-repair). The check prints `in a separate PR first (baseline repair)`.
- A pin that this branch added or moved: fix it in this PR. The check prints `in this PR`. When no failing pin is on the merge base, every listed pin is fixed in this PR.

## Step plans

- One effort over several PRs keeps one parent plan, Ready until the last step. Each step PR carries its own Complete plan at `features/<slug>/<step>/PLAN.md` with only that step's boxes, and a `Parent:` line under Status with the parent plan's path.
- The check needs the parent to exist, sit in a folder above the step's folder, have no `Parent:` line and be Ready or Complete. A Complete parent needs every step Complete.
- No-screen steps (schema, server code, pipeline, config) do not wait for the screens' design proof. A step may be Ready or Complete under a Draft parent when all of these hold: the parent has `Blockers: None` and its only fault is its `ux_reference`; the step's `ux_reference` is `N/A — <reason>`; `shipping.ui_paths` names the screen files; the change touches no file under `ui_paths` and no `tailwind.config.*`. A change that touches one waits for the parent's design proof, and so does every step of a project without `ui_paths`.
- Steps that do not depend on each other run side by side, each in its own worktree and PR. State an order only where one step needs another's result.
- A step PR may add or edit its Ready parent, or its Draft parent under the no-screen rule; the Complete stage ignores that parent when the PR holds a Complete step of it.
- A change that adds or edits a Ready parent or one of its Complete steps ticks each parent row that the [Progress](../../he-plan/references/branch-checks.md#progress) rule counts as proven. `check` fails it for each proven row without a tick, also when the Complete stage ignores that parent. So the PR that sets a step Complete ticks the rows that step proves, in the same change. The row's test names and `REQ-` IDs may come from this step and from steps merged before. The last step's PR ticks each row still open from the steps' results and sets the parent Complete, because a Complete plan with an open box fails.
