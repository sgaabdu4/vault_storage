# Branch checks

These rules read the branch's commits, from the branch point to the tip. `check` and CI run them. `check --quick`, which the Stop hook runs, judges them only when a `Regression:` row of a plan names a file that the branch changed. It gives no fault for a row whose test no commit of the branch adds; the full check judges that row. When no `Regression:` row names a changed file, the quick check skips these rules.

A branch whose plan set is empty is not judged by them. A pass is kept in the git folder for its commit, base tip and plan text; a repeat `check` at that state, with no other uncommitted change, skips them. Plan and build so that each rule holds.

A test, screen change or new route, screen or message file never fails when its commit is older than the rules. Plan and mock lines in older commits still count. Mock first judges the first newer screen change. Older means that its author date is before the commit date of the commit in this project's history that added `.hooks/plan_order.py`. A rebase keeps author dates.

## Terms

- Plan set = each plan that the branch adds or changes, and the parent of each.
- Named test = a `path::test` name in an acceptance row of a plan at the branch tip. The test name is the part after the last `::`, without a `[case]` end.
- Added test = a commit adds a line that holds the test name, as a whole word, to the file at `path`, and removes no such line from it.
- Filled row = an acceptance row with no `[TODO:` in it.
- Rows commit = the first commit where the plan has a filled row. When the plan at the branch point has a filled row, the rows commit is the branch point.
- Screen change = a commit that changes a `ui_paths` file in a way that the visible-change test of the [`ship` UI evidence check](../../he-ship/references/checks.md#ui-evidence-in-the-pr) counts. A test file never counts. If you cannot tell, commit the mock lines first.
- Named file = a path in backticks in the plan's Acceptance + steps section. A `path::test` name names its path. A path that ends in `/` names each file below it.

## Order

- Plan first: `check` fails a plan that the branch adds or changes when one of its named tests is added in its rows commit or before it. When several of those plans name a test, only the plan with the earliest rows commit is judged for it. A parent that the branch does not change is not one of them. Rows at the branch point are the earliest.
  - Fails: one commit adds the plan, with a row that ends `→ tests/test_cart.py::test_total`, and adds `test_total`.
  - Fails: commit 1 adds the plan with only `[TODO:` rows; commit 2 fills the rows and adds `test_total`.
  - Passes: commit 1 adds the plan with filled rows; commit 2 adds `test_total`.
  - Passes: after the rows commit, a commit adds a new row and its test together.
- Mock first: when the branch has a screen change, `check` fails it unless one plan of the plan set holds two lines in commits before the commit of the first screen change. The lines are a `Proposed:` line and a `Mock approval:` line, in the forms that follow. One commit or two may add them, in any order. Lines that a plan of the plan set holds at the branch point count too. Keep one `Mock approval:` line; for a new answer, replace it.
  - `Proposed: ![Proposed](<image path>)`, with any alt text. Commit this line; keep the image file in a git-ignored folder of the worktree where `check` runs. The path is from the repository root or from the plan's folder.
  - Human-loop: `Mock approval: Human-loop — "<the person's answer, word for word>" (<place>)`.
  - Autonomous: `Mock approval: Autonomous — "<the user's words that grant autonomous work>" (<place>)`.
  - Fails: commit 1 changes the markup of `src/Cart.tsx`; commit 2 adds the two lines.
  - Passes: commit 1 adds the two lines; commit 2 changes `src/Cart.tsx`.
  - Passes: a commit changes only `src/Cart.test.tsx`.
- Regression first: a plan that the branch changes fixes a bug when its `Same cause:` line does not start with `N/A`. A plan written before this rule reached the checkout is not judged. It needs an acceptance row that starts `- [ ] Regression:` (a ticked box counts too) and names, each in backticks, the test as `<test path>::<test>` and each file that the fix changes.
  - `check` fails the plan when it has no `Regression:` row that names a test, when any such row names no fixed file, or when the branch adds the test in or after the first commit that changes a fixed file the row names. Repair and Moved test, below, are exceptions only to the last of these three failures.
  - Fails: commit 1 adds the plan, whose Regression row names `tests/test_cart.py::test_tax` and `src/cart.py`; commit 2 adds `test_tax` and changes `src/cart.py`.
  - Passes: commit 1 adds the same plan; commit 2 adds `test_tax`; commit 3 changes `src/cart.py`.
  - Repair: a later fault in a file that the branch already changed needs no rebuilt history. Commit the failing test and its new Regression row, then the fix. This holds only when the plan existed at the first change of the row's files and did not yet name the test in a Regression row. `check` then takes the next change of those files as the fix. The test must fail on the commit just before that fix. `check` must be able to run it there: with pytest, `bun test`, Dart or Swift. With another runner, such as Deno or Vitest, the branch needs rebuilt history.
    - Passes: after commit 3, commit 4 adds `test_fee` and its Regression row, which names `src/cart.py`; commit 5 changes `src/cart.py`.
    - Fails: commit 4 changes `src/cart.py`; commit 5 adds `test_fee` and its row; no later commit changes `src/cart.py`.
  - Moved test: this holds only when the branch point already has the test and its Regression row. When that test moves to another file, take it out of the old file. Change its path in the row, and keep the row's fixed files as they are. Keep the test's name and body the same. It is then no new test. `check` compares bodies in Python, JavaScript, TypeScript and Dart; in another language the test counts as new.
- `check` does not count a row or mock line that still holds `[TODO:`, or a `Mock approval:` line whose quote is still a `<...>` slot. It cannot tell other copied placeholder words from real words, so write the real words.
- Autonomous form: this judges each plan of the plan set whose `Proposed:` or `Mock approval:` lines the branch adds or edits; a mock that the branch reuses unchanged from the branch point is skipped.
  - When such a plan's last `Mock approval:` line at the tip is in the Autonomous form and the branch changes any `ui_paths` file, test files included, `check` on the local machine also needs the `Proposed:` image file in this worktree, with a `look` record of its current bytes that fails no rule on that image.
  - In that form, when the `ui_paths` files that the branch changes, from the branch point to the tip, hold a `.css`, `.scss`, `.less`, `.html`, `.vue`, `.svelte`, `.astro`, `.jsx`, `.tsx`, `.js` or `.ts` file, test files included, the image must be a capture file that `browser measure` or `browser capture` writes, of the app or of an HTML mock, and its measure record must list no finding.
  - After a fix to the image, run `browser measure` and `look` again. The failure message gives the steps. CI skips the Autonomous form.
- Exempt: `check` skips Mock first and the Autonomous form for the whole branch, also for screen changes of other plans, when a plan of the plan set, as its file is on disk, has the `N/A — unchanged:` line of the [ship checks](../../he-ship/references/checks.md#ui-evidence-in-the-pr) as the first line of its `ux_reference` body. The line counts once it is in the plan file, committed or not; without it, `check` judges Mock first as usual. `ship` proves that the screens look the same.

## Progress

- A row of a Ready parent is proven when 1 and 2 both hold:
  1. Each `path::test` name (a `[case]` end is ignored, in the parent and in the steps) and `REQ-` ID anywhere in the row is in an acceptance row of some Complete step of that parent. Different steps may hold different ones, and steps merged before count.
  2. The row's proof (the text after its last `→`) holds only `path::test` names (a `[case]` end is fine), `REQ-` IDs and these joining words: `+`, `,`, `;`, `&`, `and`, `plus`, `both`. Backticks, spaces and full stops are ignored. Instead of this, the proof may be exactly the same text as a Complete step row's proof; 1 must still hold.
- A step's PR ticks each proven row. `check` fails a proven row without a tick when the branch adds or changes the parent or one of its Complete steps. The message names each line to tick.
  - Fails: parent row `- [ ] Totals add up → tests/test_cart.py::test_total`, and a Complete step names `tests/test_cart.py::test_total`.
  - Passes with no tick: parent row `- [ ] Totals add up → tests/test_cart.py::test_total + a staging run`, because the row asks for a staging run too.

## New features

- Each new route, screen or message flow needs a plan of the plan set that names it in Outcome + scope, Sources + coverage, Acceptance + steps or `ux_reference`.
- Give the reason there too. A step plan repeats or narrows a parent row, or cites a `Decision:` line or a quoted user answer. A plan with no parent cites a `Decision:` line or a quoted user answer. `check` does not test the reason.
- `check` reads only these new files, and never a test file or a file that git's rename detection counts as moved:
  - Route files: `page.tsx`, `page.jsx`, `page.ts`, `page.js`, `page.mdx` or `+page.svelte` below an `app/` or `routes/` folder, except below its `api/` folder.
  - Page files: `.tsx`, `.jsx`, `.js`, `.mdx`, `.md`, `.astro` or `.vue` files at any depth below a `pages` folder when a Next, Astro or Nuxt config is in the folder that holds `pages`, or above it. A file whose name starts with `_`, and a file below `pages/api/`, is not one.
  - Router screens: under `ui_paths`, a `.dart`, `.tsx`, `.jsx`, `.vue`, `.svelte`, `.swift` or `.kt` file below a `screens`, `views` or `pages` folder, when a file under `ui_paths`, outside the nearest such folder, holds the text `<folder name>/<path inside it>` without the extension, as a router import does (`views/star-map` for `web/views/star-map.tsx`). A folder import such as `./views/star-map` does not count for `views/star-map/index.tsx`.
  - Named screens: anywhere in the project, except a route or page file, a `.dart`, `.tsx`, `.jsx`, `.vue`, `.svelte`, `.swift` or `.kt` file whose name, without its last extension, ends in `screen` or `page` in any case, such as `OrderScreen.tsx`, `order_page.dart` or `Homepage.tsx`.
  - Message files: `.tsx`, `.jsx`, `.html`, `.mjml`, `.hbs`, `.handlebars`, `.njk`, `.liquid`, `.ejs`, `.pug`, `.mdx`, `.md` or `.txt` files at any depth below an `emails`, `email-templates` or `mail-templates` folder.
- Name each new file by its path in one of those four sections; that always passes. `check` also accepts the route as written, or the route or file name as words: `/order-history`, `OrderHistoryPage.tsx` and `order_history_screen.dart` all accept `order history`, and `Homepage.tsx` accepts `home`.
- `check` fails a new file that no plan of the plan set names.
  - Fails: the branch adds `web/views/star-map.tsx`, `web/main.tsx` imports it, and no plan says `star map`.
  - Passes: an Acceptance row says `Star map shows each planet → …`.
  - Not read: `web/views/field-bits.tsx`, which only files in `web/views/` import.

## Hotfix

- Use a `Hotfix:` plan when the person asks you to make a hotfix, or to ship this fix alone and ahead of other work. Under `Status:`, write `Hotfix: "<their words>" — <place>`. On the next line, write `Follow-up: <plan path>`, or `Follow-up: None — <reason>`.
- Write `Follow-up: None` only when the same-cause search ([he-learn](../../he-learn/SKILL.md)) found no other place and no prevention is needed. Say so on the `Same cause:` line.
- Else the `Same cause:` line lists the places found and names the follow-up plan as the owner of their fixes and the prevention. Unlike the usual he-learn rule, the hotfix branch does not fix them. The hotfix branch adds the follow-up plan, and that plan may stay Draft.
- The hotfix fixes only the reported bug. For an escaped bug, commit the plan's rows first, then the failing case, then the fix ([he-learn](../../he-learn/SKILL.md)).
- The hotfix branch is the branch that adds the `Hotfix:` line. On it, `check` fails:
  - a hotfix plan whose `Hotfix:` line has no quote, or that has no `Follow-up:` line;
  - a changed file that is not a named file of the hotfix plan;
  - more than 6 changed files;
  - more than 200 changed lines, added plus removed.
- The last three use the net change from the branch point to the tip. These files are exempt from all three; they need no name in the steps and do not count: each plan file (the root `PLAN.md`, or a `PLAN.md` below `features/`), and each capture file (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.pdf`, `.mp4`, `.mov` or `.webm`) at any depth below the folder of a `PLAN.md` under `features/`.
- After the hotfix merges, a later branch that changes a named file of the hotfix fails while the follow-up plan in its tree is not Complete. Only the follow-up's own branch edits the follow-up plan, and `check` passes a branch that does. Do not edit it in other work to get past the check; that work waits. With `Follow-up: None`, later branches may change the hotfix's files.
  - Fails: the hotfix branch changes `src/cart.ts` and `src/tax.ts`, and the steps name only `src/cart.ts`.
  - Fails: a later branch changes `src/cart.ts` while the follow-up plan is Draft.
  - Passes: the follow-up's branch changes `src/cart.ts` and edits the follow-up plan.

## Review briefs

- Each review for defects in code runs through `challenge`, whatever model or tool runs it. `challenge` applies the Code Review skill. When a plan uses a fresh verifier subagent, the verifier itself starts the `challenge` command as its review, and runs the change's tests and E2E journeys.
- A review of another kind, such as a security review, uses its own skill, not `challenge`.
- A brief may ask the builder or verifier to start `challenge` again after each fix until a run is clean. For a code-defect review, a brief never asks for a loop, rounds or an audit outside `challenge`. `check` does not test briefs.
