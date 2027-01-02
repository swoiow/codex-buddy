# App Server and Operator Contract

Buddy uses a single RPC receive loop per owned thread. A dedicated thread
must not have an independent competing writer. Method availability in
Codex is not authorization in Buddy. The current allowlist is defined in
[`protocol.py`](../../src/codex_buddy/runtime/protocol.py); there is no generic
RPC forwarding endpoint. Dedicated resume requests set `excludeTurns=true`:
the runtime returns metadata and live state, while exact-turn evidence is
retrieved separately. Buddy does not hydrate the full conversation on reconnect.

| Method                     | Purpose                                         |
| -------------------------- | ----------------------------------------------- |
| initialize, initialized    | Connection handshake                            |
| thread/resume              | Resume a dedicated thread; changes loaded state |
| model/list                 | Bounded provider-scoped runtime discovery       |
| thread/items/list          | Exact-turn persisted evidence projection        |
| thread/start               | Authorized workspace thread provisioning        |
| turn/start                 | Dispatch a claimed job                          |
| turn/steer, turn/interrupt | Control an exact observed active turn           |

Global thread discovery, fork, native queues, arbitrary filesystem/process
methods and arbitrary MCP invocation are not exposed. A compatible installed
Codex build must be verified using the procedure in [tests](../../tests/README.md).

## Operator routes

All routes below require write mode and the operator bearer token.

GET `/api/v1/capabilities` returns contract version 1, configured feature
flags and workspace identities, labels and reusable-session read-only policy.
New composition agents inherit the native Codex policy as described in the
[Workflow Contract](WORKFLOW-CONTRACT.md). It does not
imply runtime connectivity or expose workspace roots. Model selection and
reusable threads require authorized workspace roots. Named provider selection
requires a deployment allowlist. Schedule editing and automatic summary remain disabled; workflow reports
and explicit summary job capability are advertised separately.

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

## Runtime model and provider selection

POST /api/v1/models/discover accepts only a provider ID or null (the Codex
runtime default). Named IDs must be declared in server.model_providers
or BUDDY_MODEL_PROVIDERS. Buddy does not configure provider URLs, credentials
or arbitrary RPC parameters. The endpoint initializes a discovery-only
connection, reads model/list pages (64 entries, at most 8 pages), excludes
hidden models and projects model IDs, labels, default flags and advertised
reasoning efforts (including the catalog default when selectable). A complete
catalog is cached per provider for 120 seconds; timeout or invalid pagination
does not publish partial results. Discovery is not entitlement verification.

New managed sessions and dynamic workflows optionally carry
`selection = {"model": "...", "provider": "...", "effort": "..."}`
(provider and optional effort may be null). Explicit effort must be among
the selected model's advertised options; no fixed enumeration is assumed.
The model must belong to the fresh provider-specific catalog. Omission
preserves configured runtime defaults. The selection is persisted with
the allocation intent and cannot be changed under the same ID. The explicit
model/provider must be confirmed by thread/start and thread/resume before
attachment or dispatch. Turn/start reasserts the selected model and optional
reasoning effort via `turn/start.effort`. An omitted effort leaves the runtime
in control. Provider removal prevents reuse; ambiguous creation remains uncertain. Catalog membership and echoed configuration do not prove which
model ultimately served a turn. Codex safety rerouting and provider behavior
remain external. Existing dedicated/CLI threads cannot be overridden.
Legacy dynamic workflows share one selection across their independent steps.
Version-2 execution plans can bind a separate selection per agent; every
stage assigned to that agent reuses the same thread and runtime selection.
See [Workflow Contract](WORKFLOW-CONTRACT.md).

## Reusable managed threads

GET /api/v1/sessions lists non-retired reusable sessions and up to 50
recent retired records. POST /api/v1/sessions takes a stable UUID
`id`, `name` and explicit `workspace_id`. It persists an allocation
request before calling thread/start, and is idempotent for the same
identity and configuration. The existing provisioning service handles
allocation for both workflows and reusable sessions. The returned state
is queued, creating, ready, paused, uncertain or retired. Readiness is
separate from connection and busy state; only a ready session with an
unchanged canonical workspace and App Server URL accepts new jobs.

POST /api/v1/sessions/{session_id}/lifecycle takes `action` equal to
pause, resume or retire. These are local management actions, not Codex
archive/delete/interrupt commands. Pause and retirement require no
nonterminal jobs, queued evidence or observed active runtime turn.
A queued unallocated session may be retired. Resume reuses the original
thread ID and read-only policy; no implicit turn is started. Retired
identities remain owned, and cannot be reused as hook targets.
Uncertain creation cannot be retried or retired without reconciliation
(not yet implemented). Ready, paused and uncertain reusable reservations
count toward the shared provisioning limit of 16, as do queued or
uncertain dynamic allocations. No raw root or runtime URL is projected.

## Managed conversation history

GET `/api/v1/sessions/{session_id}/history` requires operator authorization
and a managed session UUID. It reads the existing Buddy job ledger for the
session's bound native thread, excluding superseded jobs; it does not import
native Codex history or discover other threads. An unallocated session has
an empty history; an unknown session returns 404. `limit` defaults to 30
and accepts integers 1–50. The optional opaque `cursor` is bound to the
session and thread and retrieves the next older page. Unknown or repeated
query parameters and invalid or mismatched cursors are rejected.

The response contains `session_id`, `thread_id`, `capture_text`, `entries`
(oldest first within each page), and `next_cursor` (null when exhausted).
Each entry contains `job` and nullable `runtime` evidence for that job's
exact native turn. Disabling capture suppresses stored runtime text but
not the queued job prompt; a missing projection is not a successful reply.

Conversations submits messages through the existing Jobs Ledger on the
selected thread, not a separate dispatch path. Its default completion
policy is `runtime_completed` for continuous chat; choose `manual` for
independent review before subsequent work. Runtime completion alone does
not establish business acceptance. The timeline supports older pages,
refresh and inline review of verifying or uncertain jobs. Drafts are
thread-scoped, retained in browser memory across navigation and cleared on
operator lock; a successful submission clears only the submitted draft
revision. See the [Workflow Contract](WORKFLOW-CONTRACT.md) for execution
and reconciliation semantics.

## Native permission provenance

By default Buddy requests only stable protocol fields. With
`server.observe_native_permission_profile=true`, managed native thread
creation and resume connections opt into `experimentalApi` and project
`activePermissionProfile.id` and optional `extends` into the authenticated
`/api/v1/threads` snapshot. The observation belongs to that live connection
and disappears on detach; it is not persisted or treated as current ACL
proof after later approvals. The snapshot indicates whether provenance
was requested. Missing or malformed profile metadata is reported as unknown,
not inferred from the legacy sandbox. Discovery-only, read-only and unmanaged
connections do not opt in. The native sandbox and approval policy remain
authoritative; the read-only checks and RPC allowlist are unchanged.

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
