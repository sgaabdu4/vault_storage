# Requirements

Each Hard Eng rule is defined once here, under a stable ID. Code, tests, skills and docs name the ID instead of restating the rule. `python3 .hooks/hard-eng.py check` fails on a repeated, unknown or retired ID; a `Proof: check` rule without an enforcing source and a test that name it; a `Proof: guidance` rule without a skill or `AGENTS.md` link; and a definition sentence copied into other Markdown.

In Hard Eng itself (a checkout with no source record), `check` also fails an `HE-` `Proof: check` rule with no row in `RULE_PROOFS` (`.hooks/requirement_registry.py`). Each row names its check and a fixture that the check refuses with text naming the fix. It fails an `HE-` `Proof: guidance` rule that lacks a non-empty `No check because:` line or a non-empty `Example:` failure line.

A project may add its own rules as `REQ-` IDs in `docs/requirements.md`, in the same format. An ID is a prefix and parts joined by hyphens; each part holds only capital letters and digits. An `HE-` ID has one or more parts, and a `REQ-` ID has two or more. A test names an ID in its name string (JavaScript, Dart) or the first line of its docstring (Python). Never reuse an ID; a retired entry keeps its heading and holds only `Status: Retired — use <ID>`.

## HE-REQUIREMENT-REGISTRY

Every rule has one definition in a requirement registry, under an ID that is never reused. Other files name the ID instead of repeating the rule.

Proof: check

## HE-COVERAGE-MIN

A language package's tests cover at least 70% of its executable lines. The tests gate fails when its coverage report shows less.

Proof: check

## HE-FILE-LENGTH

A handwritten source or test file holds at most 1000 physical lines. A larger file needs an exact, reviewed file-size exception with a reason and evidence.

Proof: check

## HE-PERFORMANCE-SUITE

Each language package runs a performance suite with a real workload, a time budget and a native report. A package without a meaningful workload records a nonblank, reviewed `performance_exception` instead.

Proof: check

## HE-DEBT-SHRINK-ONLY

The install's `adopt` records old findings in `hard-eng.debt.json`. `update-pr` runs `adopt --update` to start a new schedule of rule findings and new lines of gates whose entry, tool pin or config changed. CI rescans the update PR; a mismatch fails. An `update-pr` too old to scan leaves a waiting mark on the base; the next PR owes no tenth but fails before any gate until it runs `adopt`. Each later PR runs `adopt`, keeps at most each schedule's first count less a tenth per counted PR; a dependency bump or a branch adding only a valid `Hotfix:` plan and its fix is not counted; an empty file goes; only an install or update adds it. These fail: a rule hit not in the record or on a changed line, more gate lines of a form (digits as N) than recorded, a listed line gone. Tests, lockfiles, secrets and switched-off checks hold no debt.

Proof: check

## HE-COMMENT-LINES

A source file holds no comment block longer than one line, and no comment holds a `TODO`, `FIXME`, `HACK` or `XXX` marker (the same words inside a string do not count). The changed-file check judges changed source files. The full check judges every tracked source file and every new source file that Git does not ignore. Both checks skip generated output and `.agents/`. In an installed project, the full check also skips files named by the install record. Fix each case at its cause, then remove the comment; never suppress it.

Write no comment by default; add a why-line only for a constraint that names, types or tests cannot carry. In both checks, an added comment that holds any of the constraint phrases `do not remove`, `do not change`, `keep in sync`, `must match` or `must stay` also fails; prove the constraint with a type, test or lint, then delete the comment.

Proof: check

## HE-NO-SWITCH-OFF

Switch-offs of a check: [switch-offs.md](switch-offs.md).

Proof: check

## HE-NAMED-MARKDOWN

The full check fails a Markdown file that no other file names, old files too. It reads tracked files and new files that Git does not ignore. A file names it when its text holds the file name. The folders that Hard Eng installs are exempt. Some other files need no link, because tools and people open them by a fixed name or path; that list lives only in the `NEEDS_NO_LINK` and `NEEDS_NO_LINK_FOLDERS` constants of `.hooks/whole_project.py`. Name the file where a reader opens it, or delete it. Review, not the check, refuses an excuse for a shortcut inside a named document.

Proof: check

## HE-LIVING-DOCS

The full check fails a core doc for a dead link, a removed name, a missing package script, make target or Hard Eng command, or a starter README. It fails a project's own skill for a link to a missing file or heading, or frontmatter that does not load. Fix the doc at the cause; there is no waiver.

- Lists = only in `.hooks/doc_checks.py`: `CORE_NAMES` (core doc names), `PLAN_FOLDERS` (plan folders at the repository root), `HISTORY_FOLDERS` (handover, decision record and changelog folders).
- Dead link = the doc links a file the project lacks; links in unchanged lines count too. A listed file is one that Git tracks, or an untracked file that Git does not ignore. A link passes when it leads to:
  - a listed file that is still on disk, or a folder that holds such files at any depth;
  - a submodule, or a symbolic link whose target exists inside the repository;
  - a path that Git ignores.
- Link base = a link that starts with a slash is read from the repository root. A link that leaves the repository fails. A rule file has its own link check (HE-LEAN-RULE-FILES).
- Removed name = the doc names a path that the branch deleted or renamed, as a whole path or a bare file name in backticks. A link counts by the path it leads to from the folder of its doc. A lowercase long CLI flag (`--...`), or a backticked config key or top-level exported symbol (Python, JS/TS, Rust, Dart, Swift or Go), each of 3 or more characters, fails too when this branch removes it and no remaining non-Markdown, non-test source or config file still holds it.
- Update (a change of `.hooks/hard-eng-source.json`) = a removed line does not count when the update took it from a file that this record lists at the base, or from another file that the verified update wrote.
- Not a removed name = a markdown file; a path in a plan folder or dot-folder; a path still on disk; a path that Git ignores; a bare name in backticks for a root file when another folder's file still has that name.
- Git calls = `git check-ignore`, at most once per pass, after a doc names a removed file or a link misses. A named removed symbol also makes Git read the update's commits and may fetch a release.
- Starter README = a README at the repository root, or beside a package manifest, that keeps two or more different lines of a starter README word for word. Generic lines (`generic:` in the data) count only when the same README also keeps a line of that starter's own. Lines and starter versions live only in `.hooks/doc_starters.txt`, which a maintainer refreshes by hand from the starter packages; no network needed.
- `--new` = a new project drops the README that its starter wrote:
  - the repository held no README of its own: drop it only if it keeps starter lines;
  - the repository held a README of any extension: always drop it, and the project's own README stays.
- Script = a backticked `npm run <name>` or `pnpm run <name>`: a script of the nearest `package.json` at or above the doc's folder, or of any below it. `yarn run` and `bun run` also start package programs, so the check does not read them. `make <target>` names a target of such a Makefile. No such manifest, or a Makefile with `include`, `$` or `%` in a target, gives no finding. `hard-eng.py <command>` names a Hard Eng CLI command when `.hooks/hard-eng.py` exists.
- Project skill = a skill folder below `.agents/skills`, `.claude/skills` or `.codex/skills` that the source record does not list as installed. With no source record, the checkout is Hard Eng itself and has no project skill.
- Not read = a plan, an ADR, a changelog, a handover or a file in a dot-folder; the Copilot rule file and project skills are the exceptions.

Proof: check

## HE-UI-SOURCE

UI source rules: [ui-source.md](ui-source.md).

Proof: check

## HE-NO-TEXT-WALLS

On-screen text comes in short blocks: at most 25 words and 3 sentences in a block, and at most 20 words in a sentence. A project may change these three numbers, and limit the checked folders with `paths` (globs ending in `/**`), in the `text_walls` setting of `hard-eng.gates.json`; no setting names one file. Dates, times, names, amounts and counts stand on their own labelled lines, not inside a sentence; review judges this rule, not the check. A stored free-text field, such as a body or a description, renders only inside the `UserContent` component, or in an element clamped to 2 lines or fewer inside a control that opens the full text. The check sees the clamp and a tap target; review judges that the tap opens the full text. `UserContent` takes expressions only, never literal text. The check reads TSX and JSX files and, for each Flutter package listed in `hard-eng.gates.json`, the Dart files under its `lib/` and its template ARB file. An expression or placeholder counts as one word. A change is judged only on blocks it adds or edits; it is never judged on older blocks it leaves alone. Script (also the `Script` component), style, code and pre elements and structured data (`@context` or `@type`) are not judged; tests, stories, generated files and paths under `.hooks/`, `.agents/` and `.claude/` are exempt. `python3 .hooks/hard-eng.py text-walls` lists every current hit; `text-walls --stdin` judges server-built strings, one JSON string per line, against the three limits. Server-built screen text has a test that pipes it through `text-walls --stdin`.

Proof: check

## HE-TEST-RUNS

A GitHub workflow, a GitLab pipeline or a gate of `hard-eng.gates.json` runs each JavaScript, TypeScript, Python and Dart test file. A manual or scheduled workflow counts; a Git hook does not. The full check follows each command, through scripts and test settings, to the files that it selects. It refuses each test file that nothing reaches, and each `path::test` in a changed `PLAN.md` that names one. A command that the text cannot show, such as one with an unknown variable, excuses only the files that it may run; one output line names it. To fix a hit, add the file to a suite that runs.

Proof: check

## HE-UNTRUSTED-JSON

In JavaScript, TypeScript and Deno, parsed JSON has the type `unknown` until code validates it. TypeScript (`tsconfig.json`) and Deno (`deno.json` / `deno.jsonc`) configurations must load the Hard Eng declarations that set this type.

Proof: check

## HE-ADR-SCOPE

A changed, unsuperseded decision record names the paths it governs on an `Applies to:` line. A change that removes the last file under such a path must update or supersede the record.

Proof: check

## HE-OUTPUT-PLAIN

Agent replies, reports, PR texts and other text for people use plain, simplified technical English: one idea per sentence, active voice and common words. Reports state changes, proof and gaps. Text for agents (skills, AGENTS.md, briefs) keeps the Writing Great Skills style.

No check because: whether a word is plain depends on the reader; a list of banned words also flags names that the text needs.

Example: a PR summary says "refactored the polymorphic abstraction layer to facilitate extensibility" instead of naming what changed and how it was tested.

Proof: guidance

## HE-NO-FOREGROUND-POLL

An agent starts a long job in the background and reads the host's exit notice when the notice comes. While the job runs, the agent does other work that is ready, and it never ends its turn only to wait when other work is ready. No hook checks those two sentences. The agent never waits in a foreground sleep loop or a long foreground sleep, and in Claude Code and Antigravity a hook enforces that part. The hook denies a foreground shell command of the main session that holds a sleep of at least 1 second in the body of a `while`, `until` or `for` loop, or sleeps that add up to at least 30 seconds. The hook ignores comments. It also ignores text in quotes and heredoc bodies, with three exceptions: the text counts when `sh`, `bash`, `zsh`, `python`, `perl`, `ruby`, `node` or `ssh` runs it, when `eval` runs quoted text, or when double-quoted text holds a command substitution. A subagent may wait in the foreground, because nothing watches its background job after its turn ends. Codex has no such hook; it waits on a long command's session.

Proof: check

## HE-REAL-APP-PREVIEW

A proposed change to an existing screen = before and after captures of the real app from an isolated checkout, never a hand-made mock. Exception: a [free redesign mockup](../../he-plan/references/ux.md) that the person asked for in their own words. In Claude Code a hook notes this on each Artifact page call and refuses a false quote; Codex has no such tool.

Proof: check

## HE-HOT-PATH

Code must not build a constant regex inside a function (outside `LazyLock` or `OnceLock` in Rust), allocate an array of booleans, read whole rows or entities (`SELECT *`, an ORM query without a column list), add an in-process cache, await inside a loop, await independent calls in sequence, parse the same URL on each loop pass, build a set or map from the same input on each loop pass, use a JSON column (Postgres `auth.jwt()` reads are excluded), call bare `auth.uid()`, `auth.jwt()` or `auth.role()` inside a Postgres `CREATE POLICY` without `(SELECT ...)` caching, or defer work to the next tick or frame. The deferral rule refuses JavaScript and TypeScript `setTimeout` with no delay or under 17 ms, `setImmediate`, `requestAnimationFrame`, `requestIdleCallback`, `queueMicrotask`, `process.nextTick`, `Promise.resolve().then(…)`, `await Promise.resolve()` and `await null`, and Dart `scheduleMicrotask`, `Timer.run`, the `Future(…)` constructor, `Future.microtask`, `await null`, and `Timer` or `Future.delayed` with a delay under 17 ms; fix the order of events at its cause. Flutter frame calls (`addPostFrameCallback` and its kin) fail in the `avoid_frame_deferral` rule of the flutter_skill_lints plugin, which every Flutter package must list in its `analysis_options.yaml`; that finding is never debt either. Every Semgrep `security` gate runs these rules on the whole repository, so old code fails too; only an install or Hard Eng update can record them as debt, except the deferral findings, which are never debt. Each rule skips the shapes that need the slow form, such as calls on one database session, async streams, worker loops and loops that stop early; generated and vendored files are not scanned. When Semgrep can parse only part of a file, the gate scans the parsed part and prints the lines it skipped, and it fails when the text around a skipped part holds a deferral call; every other scan error fails. `python3 .hooks/hard-eng.py hot-paths` lists the findings.

Proof: check

## HE-YAGNI

Add a file, dependency, abstraction, configuration or stored state only for a current agreed requirement that existing code or a direct command cannot meet. Content that operators own and will change or repeat (message text, dates, send windows, prices, audiences) is a current requirement for stored data, not code; when unclear, ask whether the task is one-time.

No check because: whether a need is current and agreed lives in the request, not in the code.

Example: adding a plugin registry and schema for one hardcoded adapter instead of calling that adapter directly.

Proof: guidance

## HE-PR-COMMITS

A PR holds at most 100 commits; GitHub can refuse to rebase more. `ship` refuses above the cap, and so does pre-push when it leaves the full check to CI; every `check` except `--quick` warns from 80. Above the cap, move the oldest finished commits to a branch and PR of their own. Merge it, then rebase the rest onto the base. Or join neighbour commits on the same base commit; `git diff <old head> <new head>` must then print nothing. Push the joined branch with `--force-with-lease`, and never pull the old commits back in. Pre-push counts from `shipping.base` and skips what the default branch holds; in `ship`, the cap skips a release from `shipping.base` to the default branch and the join back, and the Hard Eng update PR never reaches it.

Proof: check

## HE-SOURCE-COVERAGE

A plan may use material that the user gave, such as a call record, documents or sheets. Material from another party that the user pastes into the chat is a source too. The client is the party that the work is for, when that party is not the user. The `Sources:` line names each source. For each source that you read in full, write "read in full". If you cannot read a part, name that part in the entry of its source on the `Sources:` line. Also name it in Blockers and set `Handoff: Clarification`. After the user excludes the part, add `excluded by the user`, then the user's own sentence that excludes it, copied exactly, in double quotes, from the user's message in the current session. For a short answer such as `yes`, write your question too: `excluded by the user, asked "<your question>", the user said "yes"`. When the user decided it in another place, ask the user to confirm it in the current session first. A coordinator that runs builders may exclude a part, or put a row off, under the person's standing words: write `excluded by the coordinator — Authority: "<the words>" (<place>)`, or `Later — coordinator — Authority: "<the words>" (<place>)`. Copy the words exactly from `AGENTS.md`, `AGENTS.override.md` or a decision record in `docs/adr/`. The `Sources + coverage` section has one row for each item that the sources name. An item is a person or role, team, screen, rule or requested outcome. Build the rows from the sources themselves, not from your notes or summaries of them.

Each row has one of four statuses. An `In scope` row copies exact words from one line of Acceptance + steps. That line names the item and proves its behavior. A `Later` row names who decided and the place of that decision. Write the word `client` or `user`, then a comma and the place. The name of the person can follow the word in brackets. For a `Later` row, the client decides, or the user when the work is for the user. A coordinator that puts a row off under the person's standing words uses the `Later — coordinator — Authority:` form above. A `Proposal` row holds a rule, a limit or an exclusion that no source decides. It is your idea, or a choice that the user makes for the work of a client. It needs a yes from the user or the client. After the yes, add who answered and the place of the answer. For a yes of the user, add their exact words in double quotes: `; yes — user, <place>, "<their words>"`. For a short answer, write `asked "<your whole question>", the user said "<the whole answer>"`. The Stop check compares these words with the words that the person typed. A yes whose place is `AGENTS.md`, `AGENTS.override.md` or `docs/adr/` needs no quote. An `Open` row holds a question for the client or the user. Write each open question and each proposal with no answer in Blockers, in the words of its row, and ask the user. The plan is not Ready before the answers. A proposal with a yes stays a `Proposal` row. After a no, or after the answer to an open question, give the row the status that the answer decides.

An acceptance line built on a rule names, in its own text, the place in the sources that states the rule. If no source states it, the rule is a `Proposal` row, and the acceptance line names the item of that row. Never show your own rule as a rule of the client.

A second reader is required before Ready for more than one source, and for one large source such as a call record or a long document. Start a reader and give it only the sources and the plan, not your notes and not this conversation. It lists each item that the plan lacks, each row with a wrong status and each acceptance line whose rule no source states. Repair each one. Then write what the reader found on the `Reviewer:` line. If no reader can start, set `Reviewer: Pending`, write that in Blockers and set `Handoff: Clarification`. Do not write `N/A` then, and do not write a result that no reader gave.

The `Deliverables:` line names each thing that you make for the client outside the repository, such as a walkthrough video, or `None`. Do not make one while a row is `Open` or a `Proposal` has no answer.

Do not tell the user that the plan covers the sources while a row is `Open`, a `Proposal` has no answer or a required second reader has not run. The Participation rules of the [workflow](workflow.md#participation) say what follows when such a claim is later shown false.

When the request is the only source, write `Sources: N/A — reason`, with no `Reviewer:` line and no rows. The `Deliverables:` line can stay. The check reads only the form. It cannot prove that the rows are complete or true.

Proof: check

## HE-REAL-SERVICE-RUN

A change that adds or changes a call to an outside service, or the code that builds its request or reads its reply, needs one real run of each such call, and of each refusal the code handles, in an approved test account or project, never production. With a plan, do it before Complete; a small change without a plan needs it too. Open [real-service-run.md](real-service-run.md) before you plan or make the run, write or change a `Real service:` line, or skip the run.

Proof: check

## HE-SEND-LIMIT

Unattended code is code that can run again without a person starting each run: a timed job, queue worker, webhook handler, alarm or retry that continues after the person's request ends. A send is a message to a person (email, SMS, chat, push, page or new issue) or a call the provider bills or counts against a quota.

A CI pass does not prove a send is safe.

Unattended code that can send has a limit: a maximum number of sends for each period. A send that answers one outside event, such as one receipt for each payment, can use one send for each event ID instead of the maximum. This is allowed only when the ID stays the same each time the code runs again for the same event. The count lives outside the run, so the limit holds also when each run fails. An alarm sends one time for a fault, not one time for each failed run. It sends again only after the fault clears or after a set wait, and never more than the maximum for each period. For a change to unattended code or to what starts it, follow the failure path to each send, also to a send in code that the change did not touch.

Test data and staging data cause no real send through an account that a production app uses. They never reach a real person whom the user or the project's rules did not name as a test recipient. Use the capture mode or the sandbox mode of the provider, or an account that no production app shares. A message to a made-up address still counts against the limit of the account that sends it.

An agent that sends messages itself, not through unattended code, also stays under the send limit of the project and of the provider. Send a message to more than one person only through the project's own send path, never through a desktop or personal message app. A live row is a row in a deployed project that real users or other people use. Test records that your own run made in a test project are not live rows. Change more than one live row only with `python3 .hooks/hard-eng.py live-change`, in the [steps](integrations.md#live-rows). Never change live rows with a script that clicks through a screen.

The [CI-only send-limit scan](send-limit.md) covers a narrow shape of Appwrite email sends.

Example: a retry worker emails an alert on every failed tick instead of capping sends per period or deduplicating by fault.

Proof: check

## HE-SLOWNESS-BUG

Slowness is a bug. Stop a dragging build, test, check or script instead of waiting it out. Inspect logs and timings, isolate the bottleneck and fix it before rerunning. Record reusable findings in the existing plan, ADR or rule owner, never a new notes file.

No check because: a normal run time differs by project and machine, so no fixed limit tells slow from normal.

Example: waiting 20 minutes for a 30-second test run instead of stopping it and finding the stuck process.

Proof: guidance

## HE-TEST-SETUP-ONCE

Tests set up a costly thing once for the whole run and share it: a tool install, a browser download, a build, a container or a seeded database. A test function that needs its own copy has a name that says why, such as `test_each_run_starts_from_an_empty_database`.

Hard Eng measures the disk space that the tests leave in their temporary folders. It does this on a tests gate whose command has the exact word `pytest`, such as `uv run pytest` or `python -m pytest`; a path such as `.venv/bin/pytest` is not measured. It reads no test names, and a container or a database outside the temporary folder is not measured. It adds `--basetemp` with a folder that the gate owns. A command that already names its own `--basetemp` folder keeps it, and that folder is not measured. After the tests pass, the gate measures its folder once. Each run of the gate, and each part of a gate split into parts, has its own folder and its own limit. Over 2048 MB, the gate fails and names up to 5 large folders. The list of names leaves out a folder when one child folder holds 90% or more of its size, so the list names the copy itself, not only its parents; the size of that folder still counts in the total. A tests gate may set a smaller limit with the whole number `temp_budget_mb` (1 to 2048): the gate then fails above that number of MB. Check refuses the key on any other gate. Other test runners are not measured. [Cleanup](../../he-ship/references/cleanup.md) removes old run folders.
Proof: check

## HE-ENV-CONFIG

Declared per-environment config: [env-config.md](env-config.md).

Proof: check

## HE-LEAN-RULE-FILES

A rule file is an `AGENTS.md`, `AGENTS.override.md` or `CLAUDE.md` in any folder outside the folders that Hard Eng installs. Agents load it whole into every session, so it holds the rules for every task and one route for each topic: when to read it, and a link to the file that holds the detail. Sizes are the bytes on disk. A rule file that is a symbolic link counts the bytes of the file it leads to, and fails when it leads to no file that Git lists. A link to a folder of the repository that holds a rule file fails, because that file loads through the link and nothing measures it there. The full check fails a rule file whose own text holds more than 8,000 bytes. The one block between the `hard-eng` markers that Hard Eng writes at the start of the root `AGENTS.md` or `AGENTS.override.md` does not count; no other block counts out, and a block over 8,000 bytes fails. It fails the files that Codex loads together for a folder when they hold more than 32,768 bytes, because Codex drops the rest without a message: for each folder from the root down, that is the `AGENTS.override.md` when there is one and else the `AGENTS.md`, each counted whole with that block. It fails a link in the own text, or a reference definition line, that starts with `/` (also as `//`, or percent-encoded) or is a `file:` link, or whose real path is outside the repository, or leads to no tracked file, no new file that Git does not ignore and no folder of one; the repository folder itself passes. The Links row of rule-file.md lists the link forms the check reads. The quick and the full check fail an added line of an instruction file that holds a form current models over-apply; the Wording rows of rule-file.md list them. Review, not the check, judges whether an inline rule applies to every task, and how large a linked file may be. How to write and split one: [rule-file.md](../../writing-great-skills/references/rule-file.md).

In a rule file's own text, the full check also refuses a `; `- or `. `-separated clause naming a `Proof: check` ID with more than 5 non-ID words before it or any word after it besides another ID, `and` or `or`. In a changed skill reference outside the folders that Hard Eng installs, it also refuses adding more prose lines over 600 characters than the change removes.

Proof: check
