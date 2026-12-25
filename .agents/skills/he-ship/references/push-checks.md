# Push checks

Load before you set or change `shipping.pre_push_checks` or edit the CI workflow that runs `hard-eng.py check` under `"ci"`, and when `check` or pre-push refuses its value or your CI workflow. The key is part of the [project contract](checks.md#project-contract).

Optional `shipping.pre_push_checks`: `"local"` runs the full check before each push. `"ci"` leaves the full check to CI. With the key left out, the value is `"local"` and `check` and pre-push print one line: the full check runs here, and setup writes `"ci"` once the project meets the conditions in the next sentence.

Setup, and so an update, writes `"ci"` into a `shipping` block that lacks the key when all of these hold: the project has the `secrets-history` gate with `scan_git_history` on; the forge is not GitLab; and a workflow runs `hard-eng.py check` on every pull request by the rules below, counting the workflows that setup adds and not those that it removes. Setup never changes a key that is present, including `"local"`. Until the remote base branch holds the written value, the full check still runs here.

Under `"ci"`, a local `check` without `--quick`, `--shard` or `--full` skips the gates whose role is `tests`, `security` or `performance` and the gates that read test coverage (Fallow, dart-decimate). It prints their names and records no full pass. The PR's CI run is the full-check proof. `check --full` runs every gate locally. With `"ci"`, pre-push still refuses a push straight to the base branch. It still warns when origin uses SSH, and it still scans the pushed commits for secrets. With `"ci"`, pre-push runs no quick check and no mutation report.

The `"ci"` value takes effect only when `hard-eng.gates.json` on the remote base branch also says `"ci"`; the pushed commit cannot switch it on for itself. A `"ci"` policy makes `check` and pre-push fail with an error unless both of these hold. First, the project has the `secrets-history` gate and `scan_git_history` is on. Second, a workflow runs `hard-eng.py check` on every pull request. In that workflow, an `if:` of only `${{ !cancelled() }}` is allowed. A `branches` list that holds `'**'` and has no `!` entry is also allowed.

The job that runs the check must have no `if:`, and no job listed in its `needs:` may have one. The step that runs the check must have no `if:`. The one exception to the step rule is a pair of steps that run the check with the conditions `X == 'true'` and `X != 'true'`, where X is one dotted name such as `steps.impact.outputs.docs_only`; the installed workflow does this. The job rule still applies. The command may use only `--base`, `--shard` and `--plan-stage Complete`. A commented-out command does not count.

CI must run the whole check as the last line of a `run` step, so the step passes or fails with the check.

These do not count:

- the check inside a shell `if`, `case` or loop;
- the check text only printed by `echo`;
- the check on a line that also has `||`, `|`, `;`, `!` or a single `&`, before or after the check;
- the check in a `run` block that holds an `exit` or `return` above it with no number above zero right after it, such as `cond && exit 0`, a bare `exit`, `exit "$CODE"`, an `exit 0` inside a function, or `trap 'exit 0' EXIT`, because the judge cannot tell when that command runs;
- the check followed by any later line or command, except `&&` and one more command on the same line, with nothing after it;
- a check in a step or job that has `continue-on-error: true`.

Each of these lets CI pass when the check fails. When a package gate has `shards`, the workflow needs a job that runs `check --shard rest` and a job that runs `check --shard merge`, and neither job may have an `if`. A workflow with `check --shard rest` alone skips the sharded tests. The merge step fails when a numbered shard, such as `check --shard 1`, sent no report, so the judge needs no rule for the numbered shards.

A workflow whose only trigger is `workflow_call` counts when a `pull_request` workflow calls it from a job that has no `if:` and whose `needs:` jobs have none. Any other `pull_request` trigger with a `branches`, `branches-ignore`, `paths`, `paths-ignore` or `types` filter is refused. When `check` runs in CI without `--quick` and the base policy says `"ci"`, it fails if a gate, such as a formatter, changed a tracked file. Hard Eng does not enforce that CI must pass before merge. Branch protection cannot be read offline, so Hard Eng does not check it.

Before adding the key by hand, install a Hard Eng release that lists `pre_push_checks`. Older releases refuse unknown shipping keys.
