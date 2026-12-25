# Web resilience, browser floor and throttled profiling

Apply to web apps and PWAs alongside [E2E](../SKILL.md).

## Modern Web Guidance

The folder `.agents/skills/e2e/references/official/modern-web-guidance/` holds Chrome's web guides at a pinned commit: native APIs, progressive enhancement, browser support and fallbacks. Before you plan, build or change a web UI feature, read its guide there.

1. List the folder with `ls -R` and find the guide by its file name. Examples: reorder a list by dragging is `ui-behaviors/drag-and-drop.md`; move a panel by dragging is `ui-behaviors/drag.md`; a loading state is `ui-components/skeleton.md`; a dialog is `ui-components/dialog.md`.
2. No file name fits → from the project root, search one word of the feature: `grep -ril '<word>' .agents/skills/e2e/references/official/modern-web-guidance`.
3. Also read each area guide that the feature touches: `html/html.md`, `css/css.md`, `js/js.md`, `forms/forms.md`, `accessibility/accessibility.md`, `performance/performance.md`, `security/security.md`, `privacy/privacy.md`.

The guides use plain HTML, CSS and JS; when you adapt one to the project's framework, keep its modern feature. Use only these local files; never run the upstream `npx` tool.

## Version skew + forward-compatible parsing

- **Additive server payloads**: client parsers reading server responses or synced rows ignore unknown fields and handle unknown enum values cleanly (safe fallback value or explicit version-upgrade prompt) instead of throwing on open tabs after a backend deploy. Keep strict enum validation for user and API _request_ inputs.
- **Test skew**: add unit or contract tests proving client parsers survive an added field and an unknown enum value during sign-in and sync.

## Service worker lifecycle

- **Safe tab updates + `controllerchange` reload**: when a service worker activates a new build, never leave open tabs requesting deleted build caches. Pick one of two safe strategies. Strategy 1: omit `skipWaiting()`, and delete old caches only inside `activate`, so the waiting worker activates only after every tab controlled by the old build closes or navigates away from it. Strategy 2: when using `skipWaiting()` and `clients.claim()`, listen for `navigator.serviceWorker` `controllerchange` with a single-reload guard (reloads once per update, never in a loop) so open tabs immediately refresh onto the new build. In both strategies, detect stale dynamic-import chunk failures (404 or SPA HTML fallback) and trigger a guarded single reload (using the same loop guard as `controllerchange` when Strategy 2 is active) instead of showing a network error.
- **Check on foreground resume**: call `registration.update()` when the tab returns to foreground (`visibilitychange` to `visible`), not only at initial load.
- **Caching hygiene**: use `NetworkFirst` for HTML navigations and `CacheFirst` with quota/expiry limits for hashed immutable assets; avoid `Cache-Control: no-store` on non-sensitive pages so Back-Forward Cache (bfcache) stays usable.
- **Delete + reload tombstones**: when an app caches records in IndexedDB, SQLite, localStorage or a sync store, deleting an item persists a tombstone (or removes the cached row atomically) so a hard reload or sync never resurrects deleted items or widens visibility/privacy scope. Prove delete + hard-reload persistence in E2E; see [audit + nightly](audit-nightly.md).

## Error classification

- **No blanket offline catch**: in catch blocks around auth, sync or lazy chunk imports, never label HTTP 4xx/5xx responses, active-session conflicts (such as `401 session_already_exists`), parse failures or missing lazy chunks as "offline" / "no signal", and never swallow errors without error reporting.
- **Separate recovery paths**: show an offline state only for transport-level network errors where no HTTP response arrived (for example a `fetch` `TypeError` from an unreachable host or offline device, excluding `AbortError` and response parse errors); handle HTTP status errors, session conflicts, stale build chunks and unexpected errors with distinct recovery messages and error reporting.
- **CORS headers on error responses**: CORS-enabled endpoints answer allowed origins with `Access-Control-Allow-Origin` on 2xx, 4xx, 429 and 5xx responses. Return the exact allowed origin for credentialed requests. Missing headers turn HTTP errors into opaque `fetch` failures and can trigger false offline states. The error check requires the exact origin. Run `python3 .hooks/hard-eng.py nightly-e2e cors-check --url https://<host>/<path> --origin https://<origin>` or use `--responses FILE --origin https://<origin>`.

## Browser support floor + WebKit

- **Declared floor**: default to **Baseline Widely available** (interoperable across Chrome, Edge, Firefox and Safari for at least 30 months—safe without fallbacks). When a project targets older Safari/WebKit, older Chrome or a restricted runtime, declare that floor explicitly in `package.json` (`browserslist`) or `AGENTS.md` (naming the exact browser versions, or `Baseline YYYY` when a yearly Baseline target covers them).
- **Feature detection + fallback**: any API or CSS feature outside the declared floor requires feature detection (`@supports`, `CSS.supports()`, `'prop' in obj`, `typeof ... === 'function'`) and a graceful fallback. Under the default Baseline Widely available floor, check each feature's current Baseline status; Newly available and Limited availability features require guards (examples at the time of writing: Popover API, `content-visibility`, Invoker commands `commandfor`, View Transitions, `scheduler.yield()`, `@supports at-rule()` and Web Install API).
- **Safari / WebKit verification**: where a web project targets Safari or iOS, run critical journeys in WebKit (such as a Playwright `webkit` project) alongside Chromium to catch Safari-only CSS, JS and Web API failures.

## Throttled mobile profiling + budgets

- **Throttled journeys**: localhost unthrottled Chromium hides mobile bottlenecks. Profile **boot**, **sign-in** and **first interactive list** journeys under throttled network + mobile CPU (Playwright/CDP `Network.emulateNetworkConditions` and `Emulation.setCPUThrottlingRate`, such as 4× CPU slowdown):
  - **Default**: **Slow 4G** + mobile CPU throttling. Set explicit budgets per profiled journey for LCP (for example `<= 2500 ms` or the project target), INP (`<= 200 ms`), CLS (`<= 0.1`), total transfer bytes, combined maximum sequential waterfall depth across dynamic chunks and API calls, and combined dynamic-chunk plus API request count. Verify slow-network auth and sync resilience (no premature timeout, double submit or misclassified offline error). To stay under the INP budget, break main-thread tasks over 50 ms using `scheduler.yield()` with a `setTimeout` fallback.
  - **Constrained networks**: when users rely on poor mobile links, also profile representative slower tiers from **Slow 2G upwards** (selecting from Slow 2G, 2G, Slow 3G, Fast 3G and 4G, each paired with mobile CPU throttling) to expose chunk waterfalls and premature timeouts.

These rules (except the deterministic `nightly-e2e cors-check` contract probe) stay in review and E2E verification rather than static source checks because static scans would produce false positives: they cannot tell strict request-side enum validation apart from additive response parsers, cannot verify runtime local-cache tombstone persistence, cannot see framework-managed service-worker reloaders inside packages, and cannot judge localized error copy.
