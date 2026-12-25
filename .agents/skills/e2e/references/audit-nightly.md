# Full-app E2E audit and opt-in nightly staging E2E

Apply alongside [E2E](../SKILL.md) and [hosted data](hosted-data.md). Use the journey checks for changed behavior. Run the full-app sweep on explicit request and the nightly workflow on opt-in.

## Journey checks

- **Duplicate mutations and quota**: trace one action to one backend mutation and one quota unit when metered, including on rapid double-taps or repeat submits. Check that the UI stays responsive.
- **Delete and hard reload**: delete through the UI, wait for completion and hard reload. Run sync for cached or offline-first views that sync. Prove the item stays deleted and visibility scope stays unchanged.
- **Edge inputs**: on forms, search bars and editors, check empty, whitespace-only and punctuation-only inputs. Enter 1,000+ characters of realistic text to check wrapping, overflow and length feedback. Check that script-like text renders as plain text. After a confirmed submission, use browser Back and check for duplicate submission or broken state.
- **Auth and transactional email**: during real-service proof, check SPF, DKIM and DMARC on the sending domain. Verify the message arrived in a test account.

## Fast opt-in full-app audit

Run on explicit user request only (never automatically during normal PR checks or CI, and never in place of focused PR journey proof).

- **Shared browser + parallel route sweep**: reuse one saved sign-in (`python3 .hooks/hard-eng.py browser signin <role> --session S`) across routes via `--state`. Sweep independent read-only routes in parallel sessions within the 4-session checkout limit, and close every plain session when done (never `close --all`).
- **Automatic zero-token listeners**: collect defects mechanically before spending tokens on images. Apply the [journey checks](#journey-checks) on relevant routes. Use the network trace to count requests.
  - **Network + CORS on error responses**: flag unexpected 4xx/429/5xx failures and verify CORS-enabled endpoints return exact `Access-Control-Allow-Origin` on 4xx/429/5xx responses (`python3 .hooks/hard-eng.py nightly-e2e cors-check --url https://<host>/<path> --origin https://<origin>` or `--responses FILE --origin https://<origin>` with `"serves_cors": true`).
  - **Console + layout faults**: run evidence-free DOM, console and overflow checks during the initial route sweep (for example `browser --session S eval ...` for uncaught errors, failed dynamic chunks and clipped/overlapping nodes); never run screenshot-capturing checks on clean routes.
- **Evidence on confirmed findings only**: capture red-bordered screenshots (`--ring SELECTOR`) locally only after confirming a defect, never on clean routes. Scrub tokens, credentials, cookies, emails, phone numbers and local home paths from all artifacts.

## Opt-in nightly staging E2E

Opt in only for repositories with a hosted `https://` staging target. Libraries, CLIs and local-only repositories omit `nightly_e2e` and keep no nightly workflow. To opt out, delete the file named by `nightly_e2e.workflow` (default `.github/workflows/nightly-e2e.yml`) in the same change that removes the block or sets `"enabled": false`.

### Configuration (`hard-eng.gates.json`)

```json
{
  "nightly_e2e": {
    "enabled": true,
    "url": "https://staging.example.test",
    "schedule": "0 3 * * *",
    "label": "nightly-e2e",
    "max_issues_per_run": 5,
    "command": ["bash", "scripts/nightly-e2e.sh"],
    "cors_error_endpoints": [
      {
        "path": "/api/items/missing",
        "origin": "https://app.example.test"
      },
      {
        "path": "/api/items/denied",
        "method": "GET",
        "origin": "https://app.example.test",
        "expected_statuses": [401, 403]
      }
    ],
    "workflow": ".github/workflows/nightly-e2e.yml",
    "environment": "staging"
  }
}
```

- `url` requires a credential-free hosted `https://` target without query strings, fragments or embedded path tokens (never `localhost`, loopback/private IPs or secrets); `environment` cannot name `prod`, `production` or `live`.
- Configure at least one producer (`command` or `cors_error_endpoints`) before rendering or validating a scheduled workflow; `schedule` requires a once-daily 5-field cron with fixed integer minute and hour (including named months and weekdays such as `0 3 * * MON-FRI`).
- `max_issues_per_run` enforces the daily `HE-SEND-LIMIT` cap (`1` to `20`, default `5`), paired with once-daily scheduling (so unattended runs fire at most once per UTC day) and label-independent counting of open and closed issues created today; under least-privilege `contents: read` and `issues: write`, hard-deleting an issue removes its forge record if a person manually reruns filing the same day.
- Scheduled `command` runs on a fresh `ubuntu-latest` checkout with literal arguments. GitHub expressions are refused. The command provisions its runtime, dependencies and browsers. Under `HE-SEND-LIMIT`, journeys and probes that can send messages, spend money or use provider quota need sandbox or capture mode or a separate staging provider account. Target only named test recipients and set a provider send cap.
- Under `HE-SEND-LIMIT`, configure up to 10 live `cors_error_endpoints` on non-metered error routes or capped staging and sandbox endpoints. Use a cross-origin `origin` and expect a 4xx/5xx response. Unauthenticated `GET`/`HEAD` requests stay on the staging host with a 10-second socket timeout. The workflow gives the whole step 5 minutes. Retry failed probes once and require the same finding. Check mutating or metered endpoints offline via `--responses` with captured `headers` and `"serves_cors": true`. Offline findings stay unconfirmed.
- Create the repository label once before scheduling (`gh label create nightly-e2e --description "Automated nightly staging E2E failure" --color d93f0b`); `file-issues` creates the label on GitHub only when missing without overwriting existing label settings.
- Each GitHub issue listing reads up to five pages. If it needs another page, filing stops. If the open-issue list needs another page, the repair-first gate also refuses new work.
- The generated workflow sets `HARD_ENG_NIGHTLY_FINDINGS=.hard-eng/nightly-suite-findings.json` for `command` and scrubs suite and cleanup logs before publishing; write confirmed findings as `{"findings": [{"route": "...", "kind": "...", "url": "...", "detail": "...", "confirmed": true}]}` (unattended GitHub issues attach scrubbed URL, HTTP status, inspected `cors_headers`, console errors and network summary, and omit unverified external screenshot URLs because CI jobs reading secrets cannot upload browser artifacts).

### CLI commands

| Command                                                                                        | Purpose                                                                                                                                                                                                                                                                                                                                                                                                  |
| ---------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `python3 .hooks/hard-eng.py nightly-e2e render-workflow --write`                               | Generate the scheduled GitHub Actions workflow with SHA-pinned `actions/checkout`, `permissions: {}`, `validate-workflow` drift check, step timeouts below job timeout, scrubbed suite and `e2e-cleanup` logs, `HARD_ENG_E2E_RUN_ID`, separate outputs, `file-issues` and non-zero exit on failures.                                                                                                     |
| `python3 .hooks/hard-eng.py nightly-e2e validate-workflow`                                     | Verify schedule/URL/environment/producer parity with `hard-eng.gates.json`, top-level `permissions: {}`, exact `nightly-e2e` job permissions (`contents: read`, `issues: write`), bounded step timeouts, SHA-pinned checkout, active failure-path `file-issues` and scrubbed `e2e-cleanup` (re-launches with PyYAML via `uv` when system Python lacks it, and rejects leftover workflows when disabled). |
| `python3 .hooks/hard-eng.py nightly-e2e cors-check --out .hard-eng/nightly-cors-findings.json` | Probe configured read-only cross-origin `cors_error_endpoints` at the staging host boundary with 1 confirm retry (or pass `--url URL --origin ORIGIN` / `--responses FILE --origin ORIGIN`) and fail 4xx/429/5xx responses lacking exact `Access-Control-Allow-Origin`.                                                                                                                                  |
| `python3 .hooks/hard-eng.py nightly-e2e file-issues --findings FILE [FILE ...]`                | Merge `{"findings": [...]}` reports requiring `route` and `kind`, skip forge calls when empty, deduplicate by deterministic `nightly-e2e:<12-hex>` fingerprint across open labeled issues, enforce the label-independent daily `max_issues_per_run` cap, scrub secrets/PII and file issues.                                                                                                              |

### Repair-first gate

- When `nightly_e2e` is enabled, `session` surfaces open `nightly-e2e` issue numbers (never untrusted forge titles) at session start, even when system Python lacks PyYAML.
- While open `nightly-e2e` issues exist, `Ready` and `Complete` plan checks refuse new feature work (small plan-free docs maintenance stays allowed) unless either:
  - the plan or non-reverted branch commits fix an open issue with an operative closing declaration (`Closes #<n>`), or
  - the plan records an explicit user deferral naming each open issue (`#<n>`) before the quoted user words: `Nightly E2E: N/A — user, this session: <reason> (#<n>), "<user sentence>"`.
- `Draft` planning stays allowed so the agent can ask the user whether to fix the nightly issue first or defer it.
- If GitHub cannot list open issues, restore access before `Ready` or `Complete` can verify a fix or deferral.
