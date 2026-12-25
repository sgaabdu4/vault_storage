# [TODO: Effort]

Status: Draft

## Outcome + scope

[TODO: One sentence: result + non-goals.]
Journeys: [TODO: Each affected user role's end-to-end journey (in-app or across channels: screens, email, SMS, chat, push). Report four separate counts for that role in the proposed version and in the current version (or a named reference): taps, typed fields, page or screen visits, and total channel messages (email, SMS, chat or push, counting both sent and received by that role; 0 for screen-only journeys). If the journey is brand-new with no prior version or reference, give those four proposed counts and state that the journey is new. No user-facing or cross-channel journey → N/A — reason]

[TODO: Screen change → one row for each job of each user role on the screen; Proof row holds exact words of the Acceptance + steps line that proves it. No screen change → delete this table.]

| Role              | Job on the screen                                  | Proof row                            |
| ----------------- | -------------------------------------------------- | ------------------------------------ |
| [TODO: user role] | [TODO: what that role must get done on the screen] | [TODO: words of the acceptance line] |

## Sources + coverage

Sources: [TODO: HE-SOURCE-COVERAGE. On this one line: each source the user gave, separated by `;`, each with "read in full", or the part not read + `excluded by the user` + the user's own sentence that excludes it, copied exactly, in double quotes, from the user's message in this session; a coordinator's exclusion → `excluded by the coordinator — Authority: "<standing words>" (<place>)`. Request is the only source → `N/A — reason`, and delete the `Reviewer:` line and the row line below.]
Reviewer: [TODO: More than one source, or one large source → what a second reader found. It read only the sources + this plan, not your notes or this conversation. Else `N/A — reason`.]
Deliverables: [TODO: Each thing you make for the client outside the repository (video, document), or `None`. Make none while a row is `Open` or a `Proposal` has no answer.]

- [TODO: One line for each person or role, team, screen, rule and requested outcome that the sources name, no sub-bullets: `<item>: In scope — <exact words from the Acceptance + steps line that names and proves it>`, `<item>: Later — user|client, <place of the decision: call time, page or user reply>` (a name goes in brackets: `client (head teacher), call minute 18`), `<item>: Proposal — <your own rule, limit or exclusion>; yes — user|client, <place of the answer>, "<their words>"` (no answer yet → no `; yes` part, and the same words go in Blockers as a question) or `<item>: Open — <question>` (the same words also in Blockers)]

## Repository context

Owners: [TODO: Relevant paths + decisive evidence links]
Same cause: [TODO: Fix → earlier fixes of this cause (plan/issue + helped, hurt, no effect or confounded) + every other place it can occur, searched + fixed (a `Hotfix:` plan names them for its follow-up instead); else N/A — reason]
Single source: [TODO: For each rule, value or type this change touches (constants, types, UI text, config, validation, queries): its one owner; the paths searched for other copies; each copy found, merged in this change. A copy you cannot merge in this change → Blockers; the plan cannot be Ready or Complete until that copy is merged. Else N/A — reason]

## Decisions + authorization

Blockers: [TODO: None or concrete unresolved decisions]
Handoff: [TODO: Clarification or Approval]
Authority: [TODO: Task mode + user's actual scope/approval; pending if absent]

## Acceptance + steps

- [ ] [TODO: Observable behavior. If it is built on a rule, add the place in the sources that states the rule, or the item of its `Proposal` row. → `path::test name` or requirement ID + expected result, or N/A — why no test can prove it; repeat only for distinct requirements. With a [local stack](../../he/references/env-config.md#local-stack) and a `Journeys:` line that names a journey, a row that names tests names an E2E test (a path with a folder named `e2e`, `integration_test` or `test_driver`). A row whose result has no screen, network call or stored state starts with `Logic:` instead.]

## Baseline + execution

Result: Pending
Evidence: [TODO: Starting command + actual result]
Execution: [TODO: Builder/reviewer + first slice (an app with environments and a Supabase or Appwrite config, and no `scripts/local-stack.sh`: the first slice adds its [local stack](../../he/references/env-config.md#local-stack)); dependencies if parallel; each code-defect review runs through `challenge`, and no brief adds a code review loop outside `challenge` (Review briefs in he-plan references/branch-checks.md); a step of a larger effort → a `Parent:` line under Status naming the parent plan; the person asks for a hotfix → `Hotfix:` + `Follow-up:` lines under Status, per the Hotfix rule of he-plan references/branch-checks.md]

## Risks + recovery

[TODO: Material risk + recovery, or N/A — specific reason.]

## ux_reference

Result: Pending
Evidence: [TODO: Preview shown + inspected; nonvisual work replaces this section body with N/A — reason]
Surface: [TODO: Existing, New or Mock — actual route/design-system owners]
Before: [TODO: Markdown image; only Mock or no-prior-UI New may explain N/A — reason]
Proposed: [TODO: Markdown image of rendered proposal]
Mock approval: [TODO: one of `Human-loop — "<the person's answer, word for word>" (<place>)` or `Autonomous — "<the user's words that grant autonomous work>" (<place>)`; commit this line and the Proposed line, not the image, before the first screen change, as the Mock first rule of he-plan references/branch-checks.md defines it]
Controls: [TODO: one entry per control that the plan adds or changes, or `None — <reason>`; see the Record rule in ux.md]
Capture: [TODO: Rendering/capture method + observed result]
Review: [TODO: Inspected flow/states/devices + direction]
Rules:

- [TODO: one line per Usability rule of references/ux.md, as `- <rule>: Pass|Fail|N/A — text`; fix every Fail before showing the design]

## Verification

Result: Pending
Evidence: [TODO: Actual commands/results + limits before Complete]
E2E: Required — [TODO: Journey + E2E test + expected proof; Complete needs Passed evidence (a local result, or a CI run: `Passed — CI <run URL> on <40-character commit>: <journey and result>`, added after the push, see plan checks) or N/A — reason; deployment-only proof uses Delivery plus configured Deploy verifier]
Real service: Required — [TODO: <name of the service>: the changed calls that will run one time against the real service, per HE-REAL-SERVICE-RUN; Complete needs Passed — <service>: what ran + what it returned; no outside service called → N/A — reason; run in the project's own test or staging project; none + no approved test account → keep Required, set the plan to Draft + ask the user; only the user can approve a skip: N/A — user, this session: <reason>, "<the user's own sentence that decides the skip, from this session>"]
AI calls: [TODO: Each AI or paid-media call — why code cannot decide, deterministic path first, structured output schema, spend/cache proof per .agents/skills/he/references/ai-calls.md; none → N/A — reason]
Retro: [TODO: Required on Complete plans; write it at task end per HE Learn's Retro section, before setting Status: Complete]

[TODO: If shipping: a line `Delivery target: PR`, `Merge` or `Deploy` with nothing else on it, then a line `Delivery: Pending — required remote proof.` The target is the destination the user asked for; a builder told not to merge still writes it.]
