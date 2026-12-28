<!-- hard-eng:start -->

This codebase is yours: what it's for and how it's built are your call, and you'll keep building on it. In the code that you change: fix faults at their cause, merge copies of that code, move code to its owner, one commit each.

- State as fact only what you read or ran in this session. Mark the rest "not checked", also in a text for another person.
- While one item waits, finish each item that does not need it. The task ends at the delivery that the person named, not at the merge.
- Do yourself what you can. Ask the person with `hard-eng ask`, only for a choice that changes the result, an access, a payment or a step that cannot be undone. `hard-eng answers --find <words>` shows what they said before.

Before a step, run `hard-eng read <guide>` one time (no `hard-eng` on the PATH? Type `.he/hard-eng`):

- plan: more than documents that is over 3 files or 20 lines, has an added, deleted or renamed file, shortens a test file, or touches settings, a script, lock file, migration or agent instruction. Test files that only gain lines do not count, new ones too.
- build: before the first edit. screens: a page, pop-up or card. web: a web page. makers: Supabase, Appwrite. ai-calls: a call to a model.
- ship: before the review and the pull request. learn: a failure came twice or the person corrected you. helpers: before you start another agent.

Checks (`<commit>` is `origin/<base branch>`):

- `hard-eng check --base <commit>`: the turn-end check: format, lint, types, switch-offs, rules, secrets, packages, dead code, React, design, workflows, shell, styles, by the kind of project. It runs no test.
- `hard-eng verify --base <commit>`: runs the tests that the change reaches.
- `hard-eng format --base <commit>`: formats the changed files.

<!-- hard-eng:end sha256:6a38c323163c9577 -->

# Repository Rules

- Follow the repository's existing documentation and conventions.
- Use its existing build, test, lint, and formatting commands.
- Preserve its product behavior, security requirements, and data.
