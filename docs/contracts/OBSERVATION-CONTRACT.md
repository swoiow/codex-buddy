# Configuration and Observation Contract

Configuration precedence is environment variables, explicitly selected TOML
(`BUDDY_CONFIG`), then defaults. [The configuration example](../../config.example.toml)
is the starting point. Run one ASGI worker per SQLite database. Bee-ASGI
owns startup and shutdown of the event resource and supervised services.

## Local network

The default endpoints are App Server `127.0.0.1:32101`, Buddy API
`127.0.0.1:32102`, and Vite frontend `127.0.0.1:32103`.
Run `buddy-server` for the API and `npm run dev` in web/ for the
frontend. Both bind loopback and fail if their chosen port is occupied;
neither searches for a free port. App Server is launched separately.

`BUDDY_API_PORT` and `BUDDY_WEB_PORT` are process environment settings,
not TOML fields. Set the same values in both launch environments; propagate
the API port to the Codex Hook environment as well. Hook/Stop default to
the API port unless `BUDDY_URL` explicitly overrides the destination.
The Vite proxy sends /health, /api and /ws to that API port. The browser
uses its own origin, not a hard-coded backend address. The independently
configured `app_server_url` must not collide with either Buddy port.

Default allowed Origins are exactly `http://127.0.0.1:<web port>` and
`http://localhost:<web port>`. Explicit `BUDDY_ORIGINS` or TOML
`origins` replaces this list. Remove an obsolete explicit 5173 origin
when migrating, or update it deliberately. Do not rewrite Origin in a
proxy or use wildcard Origins. A 403 handshake can mean an Origin or
runtime admission rejection; authentication follows the accepted handshake.
A refused TCP connection means the destination is not accepting connections.
Check the direct API /health endpoint and the frontend /health proxy
before diagnosing credentials. Browser reconnect attempts are bounded.

## Access and data

Hook and observer tokens must differ and have at least 32 characters.
Write mode requires a third distinct operator token. Write access, text
capture and manual approvals default to disabled. App Server requires a
loopback WebSocket URL and either a dedicated thread ID or configured
read-only workspace roots. Remote browser access
requires trusted TLS, a private network and an exact configured Origin
allowlist; do not expose the upstream App Server.

For an existing owner-managed domain, serve the built Vue web/dist directory
and reverse proxy only /health, /api/ and /ws/ to 127.0.0.1:32102 under the
same HTTPS origin. Set origins to that exact https:// hostname (and explicit
local origins if needed). Preserve Origin and WebSocket upgrade headers;
never proxy the upstream App Server. Keep the CLI hook destination on loopback.
See the [deployment example](../../deploy/Caddyfile.example). No tunnel or cloud
relay is required. Protect the public ingress with an additional access policy;
use strong distinct Buddy tokens and do not log Authorization headers.

POST `/api/v1/hooks` accepts hook metadata with the hook bearer token.
No tool arguments, tool outputs, environment values, transcript paths or
working directories are projected from hooks. Prompt/message capture
requires opt-in at both hook and server. The hook subprocess retains
undelivered events in a local outbox and retries on later invocations;
this is not guaranteed delivery. Failed deliveries remain in the outbox;
malformed pending records and deterministic persistence constraint failures
are retained with an `.invalid` suffix rather than blocking later replay.
Transient or unclassified persistence failures retain the original `.json`
for recovery; processing continues with other records in the current batch. Hook diagnostics contain no raw payload or
credentials and never emit a native control response. Optional
`server.drain_outbox=true` enables a supervised local drainer. Use only
when Buddy and the CLI share the same trusted account and `BUDDY_OUTBOX`
directory. Recovery revalidates observations and never replays a Stop
decision. Active Stop requests retain their observation outside the replay
queue; failed or abandoned requests release only the observation for replay. Protect the DB and
outbox, and manage retention locally. Captured text and queued prompts may
contain secrets.

## Observer stream

`/ws/v1/events` requires an allowed Origin and an initial JSON frame with
`token` (observer token) and optional nonnegative integer `after`.
The server sends bounded batches of committed events as
`{"events": [...]}` in sequence order. An event has a stable ID and
committed sequence number. Reconnect using the last received sequence to
replay subsequent rows. The cursor is not an execution acknowledgment.
The browser keeps credentials in memory; it does not provide OIDC login.

## Browser capability state

The task-centered Vue workspace reads /health before protected requests.
In read-only mode it offers observation and settings without operator
submission controls. An operator credential is explicitly checked against the authenticated
capability projection before
loading protected snapshots. Authentication failure clears protected data;
unavailable or stale snapshots cannot authorize new actions. Tokens and
event buffers remain in memory; changing the observer token clears its
cursor. Reconnect uses bounded retry and deduplicates committed sequences.
A mutation is never automatically retried. Ambiguous delivery blocks new
UI commands until the operator refreshes and explicitly acknowledges
reconciliation; clearing the UI warning does not resolve a server job.

The Conversations workspace uses server-projected session availability
and lifecycle flags. Paused, retired or configuration-blocked sessions
cannot accept new messages. Operator snapshots include session state
independently of live connection state. See the
[managed conversation contract](APP-SERVER-CONTRACT.md#managed-conversation-history).

## Device notifications

Install the optional `codex-buddy[notifications]` extra to use Web Push.
Web Push requires write mode, `server.push_key_file` (local P-256
PEM private key path) and `server.push_subject` (`mailto:` contact). These
settings also support `BUDDY_PUSH_KEY_FILE` and `BUDDY_PUSH_SUBJECT`.
Generate a persistent key outside the repository, for example:

```sh
openssl ecparam -name prime256v1 -genkey -noout -out vapid-private.pem
```

Restrict file permissions to the Buddy process account; retain the key
across restarts. Rotating it requires browser resubscription. Build and
serve the Vue frontend over the existing trusted HTTPS domain. On iOS
16.4 or newer, add Buddy to the Home Screen, open the installed app,
unlock the operator and enable notifications under Settings. The
service worker stores no access token and caches no API data. Clicking
a notification opens Buddy at the default Tasks workspace or focuses an
existing window and selects Tasks. Both require normal operator authorization.
Conversations remains the second navigation item.

Operator-authenticated endpoints: GET `/api/v1/notifications/key` returns
the derived public key; POST `/api/v1/notifications/subscribe` accepts the
browser endpoint and two keys; POST `/api/v1/notifications/unsubscribe`
removes the endpoint. The local DB retains at most eight subscriptions.
Only exact Apple Web Push, FCM and Mozilla Push hosts are permitted; TLS
verification is enabled and redirects are disabled. Device registration
is not delivery confirmation. Lock-screen messages contain generic state
only, never captured text, session contents or credentials. Notifications
are best effort: fresh events only, no catch-up after restart, no blind
retry, and provider-expired subscriptions are removed. Interactive Stop opening/closing and permission requests are projected.
A native Stop observation is suppressed only when that particular request
opened a window, claimed a continuation, or duplicated an existing window.
Ordinary terminal Stop still produces a notice when no window is opened.
Foreground WS observation is independent. Interactive window changes trigger
an authenticated snapshot refresh; periodic refresh remains the fallback.
An unresolved Hook claim links to the existing task review, requiring
operator evidence before it can authorize a subsequent continuation.
