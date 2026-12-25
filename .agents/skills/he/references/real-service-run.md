# Real service runs (HE-REAL-SERVICE-RUN)

Reference specification for [HE-REAL-SERVICE-RUN](requirements.md#he-real-service-run).

An outside service is a separate program outside the project's code, reached over a network or through a client program such as a vendor CLI. Examples are a hosted database, payment provider, message service, public data API and the project's own hosted backend. Local file tools (compiler, test runner, local Git) are not outside services. A local database server that tests start is a test copy, not the real service: run against the deployed app's test or staging project. Fakes can share the code's wrong assumption, so tests pass while the real service fails.

A change can add or change a call to an outside service, or the code that builds its request or reads its reply. Before the plan is Complete, run the journey through each changed call one time against the real service. For a change with a plan, write the calls as one command, and run it through `python3 .hooks/hard-eng.py real-service --plan <plan> --target <test project> -- <command>`. A run by hand, such as in a vendor dashboard, makes no record. Do not add the command to the test suite.

Run a write as the code runs it: the same order, and the same transaction if the code uses one. Compare the reply with the fake, for each field that the project's code reads. A field also counts as read when other code of the project reads it after the reply is passed on. If the project's code stores the reply whole, or sends it whole to a place outside the project, each field counts as read.

Among the fields that are read, find the ones that the service sets by itself, the ones that are empty in the reply, and the ones that the fake has and the reply lacks. If the reply differs from the fake in a field that is read, correct the fake in the same change. A field that no code of the project reads can stay out of the fake.

The changed code can also handle a refusal that it tells apart by its error, such as a duplicate record or a missing record. Cause each such refusal one time in the real run, with test records only. Compare which call the service refuses, and its error, with the fake: a service can accept a wrong write and refuse later, when the transaction commits. If they differ, correct the fake in the same change. Do not cause a refusal that can harm other users of the account, such as a rate limit.

Use the project's own test or staging project: one that `environments/`, the project's rules or its documents on the base branch name for tests. A name that your own change adds is no approval. Else use only a test account or a sandbox that the user approved. A key in a file outside `environments/` is not an approval. A test project that a file in `environments/` names counts as approved, with the keys in that file.

The files `local.json`, `production.json`, `prod.json` and `live.json`, and any file that points at production, give no approval. Never run a changed call against a production account or production data. Send a write only to test records and test recipients.

Run a payment only in the test mode of the provider. A call that only reads public data, such as a currency rate, needs no test account. After the run, delete the records that the run made, unless the user said to keep them.

While a plan of the change is Draft or Ready, the full and the static `check` list the changed calls that they know by the name of a client, with file and line. The list helps you to plan the run before the push; a call that it does not name needs the run too.

The Verification section of the plan has one `Real service:` line, in one of three forms:

- `Required — <service>: <the calls that will run>` is valid until Complete.
- `Passed — <service>: <what ran and what the service returned>` records the run. Say there if the reply matched the fake in the fields that count as read. Name each refusal that you caused. Name each handled refusal that you did not cause, with the reason.
- `N/A — <reason>` is for a change that calls no outside service, or for a skip that the user decided, as below.

A run on a fake, a mock, a stub, a test double or an in-memory copy is not a real run. Such a run is not a reason for `N/A`. A run after the release is too late. Do not plan the real run for after a merge, deploy or release.

Only when no such project and no approved test account exists, keep the line `Required`, set the plan to Draft with that blocker and ask the user for one. Never ask for a second test project beside one that exists. The run needs a new optional database field that the test project gets only through a deploy: ship the field first, in a small change with no code that uses it. After its deploy, make the real run there, then push the code.

Only the user can decide to skip the real run: write `N/A — user, this session: <reason>, "<the user's own sentence from the current session that decides the skip>"`.

For a short answer such as `yes`, write your question too: `N/A — user, this session: <reason>, asked "<your question>", the user said "yes"`. If the user decided it in another place, first ask the user to confirm it in the current session. The user cannot skip a service that has a test project in `environments/`.

Names in `environments/` show that a test project exists. Each `.json` file there is a test project file, except `local`, `production`, `prod`, `live`, `schema` and `*.schema`. In a test project file, each top-level key that holds an object with at least one non-empty value is a name, such as the service key `supabase`. The file's own name, such as `staging`, is not a name. Run the calls in the test project that such a file names. The check treats `production.json`, `prod.json` and `live.json` as production files, not test projects.

Never run the calls against production. If another file in `environments/` points at production, rename it to `production.json`. If `production.json` exists, merge the file into it. Update each place that reads the old file name. The full `check` and `ship` refuse an `N/A — user` line whose text holds one of these names, in upper or lower case, also inside the user's quoted sentence. The full `check` reads only the plan files that the change adds or edits. The quick check does not read these names. The check matches whole words only:

`supabase-db` and `supabase_db` do not match the name `supabase`. Never remove a name to skip a service that has a test project.

An `N/A — user` reason that puts the run off is also wrong. The plan check does not catch it, but `ship` refuses it after the merge. Examples are "after the deploy", "post-deploy", "once it is live" and "later". `ship` reads the plan on the base branch at `--stage delivered`, at the end of `--stage merge` and at `--stage cleanup`. If `ship` refuses, run the calls now in an approved test project. If you have none, ask the user. Never use production. After the run, change the line to `Passed — <service>: <what ran and what the service returned>`.

If the user skips it again, write the `N/A — user, this session:` line above, with the user's own sentence; the reason must not put the run off. Merge that plan change into the base branch through a PR. After the plan PR merges, run `ship` again for the PR it refused. If `--stage merge` refused, the merge is already done: use `--stage delivered`. Otherwise run the stage that refused.

Name the test project with `--target`: a test project file in `environments/` without `.json`, such as `staging`. A project with no test project file names its approved test account instead, such as `test-patient`. `local`, `production`, `prod` and `live` are refused. With a file, `real-service` sets `HARD_ENG_TARGET` to its path, such as `environments/staging.json`, for the command to read.

`real-service` records only a command that exits 0 or, for a service only MCP reaches, the last call of the tool: `-- mcp__<server>__<tool>`. That is the call whose result came last in this Claude Code session and its subagents, or in this Codex session. It must have started after the last commit and must not be marked as an error. Only this last call is read, so cause each refusal first and make the good call last.

When you run `real-service`, only Markdown files may be uncommitted. A call that Claude Code moved to the background does not count: wait until it ends, delete the test records that it made, then make the call again from a subagent, where it runs to its end. In Codex, make the call in the main thread; a call in a child thread is not found.

A command that causes a refusal must catch it and still exit 0. The record holds the commit, the branch, the plan, the target, and the command with an output digest or the MCP tool with its call time. It stays in the shared Git folder, never pushed.

`check --plan-stage Complete` and, on GitHub, `ship ready` read the records. They refuse a plan whose `Real service: Passed` line, in the Verification section, is new or changed against that plan, or a plan that the branch moved, on the base branch, when no record names the plan at the head commit, a commit before it, or the same branch. A rebase rewrites the commits, so the branch keeps the record. The Stop hook and pre-push do not read the records. CI has none, so it skips this check.

A record proves only that a command exited 0 or that Claude Code or Codex did not mark an MCP call as an error. It cannot prove that the changed calls ran, or that no outside service is used. A small change has no plan, so no `Real service:` line. The rule still applies: run each changed call once against the real service, and tell the user what it returned.
