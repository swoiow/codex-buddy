# App Server and Operator Contract

Buddy uses a single RPC receive loop per owned thread. A dedicated thread
must not have an independent competing writer. Method availability in
Codex is not authorization in Buddy. The current allowlist is defined in
[`protocol.py`](../../src/codex_buddy/protocol.py); there is no generic
RPC forwarding endpoint.

| Method | Purpose |
| --- | --- |
| initialize, initialized | Connection handshake |
| thread/resume | Resume a dedicated thread; changes loaded state |
| thread/items/list | Exact-turn persisted evidence projection |
| thread/start | Restricted dynamic workflow provisioning |
| turn/start | Dispatch a claimed job |
| turn/steer, turn/interrupt | Control an exact observed active turn |

Global thread discovery, fork, native queues, arbitrary filesystem/process
methods and arbitrary MCP invocation are not exposed. A compatible installed
Codex build must be verified using the procedure in [tests](../../tests/README.md).

## Operator routes

All routes below require write mode and the operator bearer token.

GET `/api/v1/capabilities` returns contract version 1, configured feature
flags and workspace identities, labels and read-only policy. It does not
imply runtime connectivity or expose workspace roots. Unsupported model,
provider, reusable-thread, schedule-editing and summary features are false.

- GET `/api/v1/threads` lists connected owned threads and observed active turns.
  The authenticated response also includes `configured_threads`,
  `role_threads`, `default_thread`, `capture_text` and
  `approvals_enabled` for capability-aware target selection. It does not
  expose workspace paths, credentials or unowned threads.
- POST `/api/v1/turns/control` takes `thread_id`, `turn_id`, `action`
  (`steer` or `interrupt`) and `text` for steering. The observed
  active turn must match. An acknowledgment is not terminal completion;
  do not automatically repeat an ambiguous request.
- GET `/api/v1/approvals` lists pending exact request parameters and
  metadata-only audit history. POST `/api/v1/approvals/decide` takes
  `id`, `digest` and explicit `accept` or `decline`.
- POST `/api/v1/turns/evidence` takes `thread_id` and `turn_id` and
  returns the stored projection of an observed terminal turn.

## Approval boundary

Manual approvals additionally require `enable_approvals=true` and a
configured App Server. Supported server requests are
`item/commandExecution/requestApproval`, `item/fileChange/requestApproval`
and `item/permissions/requestApproval`. The broker waits for decisions
outside the receive loop. Requests are connection-bound, bounded and
expire to decline; no session-wide auto-approval. Unsupported requests
receive an error. Supported requests default to decline when manual
approval is unavailable. Stale requests must not be replayed. Raw
approval parameters are not persisted in the SQLite audit records.
A recorded decision does not prove the runtime received it.

## Runtime evidence

With text capture enabled, a worker reads bounded history pages for the
owned terminal turn outside the reader. It deduplicates item IDs, prefers
a final-answer item and otherwise selects the last nonempty agent message.
The projection records completeness, selection, a digest of the full
selected text and a truncated display value when necessary. With capture
disabled, no new text is collected and stored text is suppressed from the
lookup. A missing, partial or unavailable projection is not proof of
successful output. Runtime evidence is separate from
[workflow acceptance](WORKFLOW-CONTRACT.md).
