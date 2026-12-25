# Send-limit scan and review

Use this reference when a change reaches an unattended send or changes what starts one. [HE-SEND-LIMIT](requirements.md#he-send-limit) sets the send limit.

## What CI scans

The send-limit scan runs in the Semgrep `security` gate during CI checks only. A local `check` skips the send-limit scan.

The scan covers JavaScript and TypeScript `createEmail` calls on an Appwrite `Messaging` client constructed in the same file, either in a `const` binding or inline at the send. It recognizes bare, `npm:` and URL specifiers ending in `appwrite` or `node-appwrite`, with an optional `@version`. The scan matches these bindings.

- Named imports `Messaging` and `ID`, with either or both renamed using `as`.
- A namespace import or a `const` bound to `require(...)`. For example, `import * as sdk` and `const sdk = require(...)` both use `sdk.Messaging` and `sdk.ID`. The namespace can have any name.
- A destructured `const` from `require(...)` with `Messaging` and either `ID` or an alias such as `ID: MessageID`, in either order. The alias can have any name.

For the message ID, the scan matches `ID.unique()`, `.unique()` on an `ID` alias such as `MessageID`, or a namespace call such as `sdk.ID.unique()`. It matches the call or a `const` initialized with it, passed as the first argument or as the `messageId` property, including `{ messageId }` shorthand. The scan stays silent when the `Messaging` client comes from another module or the message ID is made another way, including with a random UUID. Review checks those sends.

A queue handler receives a message sent for later processing or a batch of messages it loops over. The scan looks for a `"queue"` listener or a Worker handler named `queue`. The scan stays silent on other queue consumer APIs. Review checks their sends.

The scan recognizes these entry points.

- `Deno.cron(name, schedule, handler)` and `Deno.cron(name, schedule, options, handler)`.
- `addEventListener("scheduled", handler)` and `addEventListener("queue", handler)`, including `self.addEventListener` with either event.
- For those cron and listener registrations, the callback can be an inline block arrow or function expression. A named callback can have any name. Pass that name to the registration and declare it in the same file, before or after the registration, as in `function run(...) { ... }` or `async function run(...) { ... }`.
- Worker `scheduled` and `queue` methods or block-arrow properties, with or without `async`. The object can follow `export default` directly or be assigned to a `const` of any name and exported by that name, as in `export default handlers`. Either object form can use `satisfies ExportedHandler<Env>`.
- Async `scheduled` and `queue` methods in `export default class extends WorkerEntrypoint`.
- A call such as `ctx.waitUntil(sendDigest(env))` inside `scheduled(controller, env, ctx)` or `queue(batch, env, ctx)` on a Worker default-export object. The call must use the third parameter, which holds the execution context and can have any name. The helper can have any name and arguments and must be a preceding async function declaration in the same file. The scan stays silent on this helper shape under `Deno.cron`, event listeners and `WorkerEntrypoint`. Review checks those helpers for a stored cap or one send per event.

The scan stays silent on sends in separate same-file helpers that the handler calls directly without `waitUntil`. Review checks those helpers for a stored cap or one send per event.

The scan flags a matching send unless it sees one of these `if` guards in the handler or scanned helper.

- An exit before the send, such as `if (await x(...)) return;`, `if (!(await x(...))) throw error;` or `if (await x(...)) continue;` to skip a message in a batch. A `return` with a value also matches. In a braced branch, the last statement inside the braces must be `return`, `throw` or `continue`. The early-exit form also accepts an awaited call in a larger condition, such as `if (await redis.incr(key) > 5) return;`.
- The send inside the `if (await x(...)) { ... }` branch or the `if (!(await x(...))) { ... }` branch. Here the awaited call or its negation must be the whole condition.

Any awaited call in a matching guard passes the scan, whatever it does. Review must verify that the guard reads or enforces a stored send count or checks a stored event ID. Review applies the rest of [HE-SEND-LIMIT](requirements.md#he-send-limit) even when CI passes.

## What review verifies

**Reason for the scope limit.** Whether code runs unattended and which call reaches a person depend on deployment and the provider. For example, the scan stays silent on an Appwrite function triggered by an `appwrite.json` schedule.

- Review direct sends the scan stays silent on, including `createPush`, `createSms`, other email SDKs, Python sends, scheduled Appwrite functions, webhook handlers, retries and alarms.
- Verify that caller-passed message IDs stay the same for each event across retries. A check against a stored event ID is a valid guard when it prevents a second send for that event.
- Follow calls through helpers or other modules to the provider send and verify a stored cap per period or one send per event.
- Check recorded send-limit debt. CI can pass with a recorded finding subject to [HE-DEBT-SHRINK-ONLY](requirements.md#he-debt-shrink-only). Remove the debt entry when the finding is fixed.
