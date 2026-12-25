# Server-only E2E failures

Use this when an E2E case fails on the build server and passes on the developer machine.

A recording is the saved evidence of the failed case: its trace, screenshots and test report. A job has one only when the suite writes it and the job uploads it when the job fails.

1. Get the recording first, and check both parts. On GitHub, the local-stack job that Hard Eng writes uploads the suite's `test-results` folder when it fails. It adds the Playwright trace flags only when the start script is one `playwright test` command, so another suite can write no trace into that folder. Make the suite write a recording, and make the job upload it on failure. Make these changes before any other change, then run the job once to get the recording. That run needs no issue.
2. A job that reads a real secret may not upload browser output (CI secret upload rule). First move the steps that read the secret to a job that uploads nothing, then add the upload. The GitLab job that Hard Eng writes reads the stored GitHub token, so it keeps no recording. A hand-written GitLab job that reads no secret can keep one.
3. Read the recording. Make one fix, with a test that fails first on the cause that the recording shows. Never guess a second cause without new evidence. Prove the fix as the E2E rules say: the corrected case and the affected cases pass. Those runs need no issue.
4. If the recording does not show the cause, open an issue with the run link and the recording link, then rerun the job once. This is the one diagnostic rerun for that issue. For the GitLab job that Hard Eng writes, the issue holds the run link, names the token conflict and states the missing evidence.
5. If that rerun fails, the merge is blocked. Add the new run link and recording link to the same issue, and do not rerun again. The next change is a fix with a failing test on a cause that a recording shows, or a change that makes the recording show more. Each such change is proved by its own run.
6. If that rerun passes, the work may merge, but the pass does not resolve the defect. The issue stays open with both links. It closes only with a fix whose failing test shows the cause.
7. While that issue is open, a new server-only failure of the same case, on any branch, gets no rerun. It blocks until a recording leads to a fix.
8. Add no retry setting.
