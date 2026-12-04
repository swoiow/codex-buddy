# Configuration and Observation Contract

Configuration precedence is environment variables, explicitly selected TOML
(`BUDDY_CONFIG`), then defaults. [The configuration example](../../config.example.toml)
is the starting point. Run one ASGI worker per SQLite database. Bee-ASGI
owns startup and shutdown of the event resource and supervised services.

## Access and data

Hook and observer tokens must differ and have at least 32 characters.
Write mode requires a third distinct operator token. Write access, text
capture and manual approvals default to disabled. App Server requires a
loopback WebSocket URL and a dedicated thread ID. Remote browser access
requires trusted TLS, a private network and an exact configured Origin
allowlist; do not expose the upstream App Server.

POST `/api/v1/hooks` accepts hook metadata with the hook bearer token.
No tool arguments, tool outputs, environment values, transcript paths or
working directories are projected from hooks. Prompt/message capture
requires opt-in at both hook and server. The hook subprocess retains
undelivered events in a local outbox and retries on later invocations;
this is not guaranteed delivery. Protect the DB and outbox, and manage
retention locally. Captured text and queued prompts may contain secrets.

## Observer stream

`/ws/v1/events` requires an allowed Origin and an initial JSON frame with
`token` (observer token) and optional nonnegative integer `after`.
The server sends bounded batches of committed events as
`{"events": [...]}` in sequence order. An event has a stable ID and
committed sequence number. Reconnect using the last received sequence to
replay subsequent rows. The cursor is not an execution acknowledgment.
The browser keeps credentials in memory; it does not provide OIDC login.
