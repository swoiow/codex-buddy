# Workflow and Scheduling Contract

Jobs is the durable dispatch authority. An authorized job carries a UUID,
session, transport, role, prompt, dependencies and optional due time.
Repeated submission with the same identity must match the existing job
contract. Legacy configured routing roles are operator, architect, analyst, backend,
frontend and auditor. They do not define the universe of agent expertise.

## Dispatch and acceptance

A claim precedes external execution. One session cannot claim another job
while dispatching, running, verifying or uncertain. A matching successful
runtime turn enters verifying by default; failed or interrupted turns
enter failed. Ambiguous execution is uncertain and is not blindly retried.
An operator supplies evidence to accept or fail a verifying/uncertain
job, or cancel a queued job. Dependent jobs require every predecessor
to be accepted, and receive its review evidence as data. App Server
handoffs also carry exact predecessor thread/turn references and the
existing runtime result projection, with text only when capture is enabled.
Pending result projection delays dependent dispatch until it settles.
Unavailable output is explicit and does not masquerade as a result.
Text is bounded to 16,000 characters shared across predecessors; any clipped
output is marked truncated. Use Workspace or existing MCP references for
larger artifacts. No separate result or memory store is introduced.

A standalone App Server operator job or an explicitly authorized plan stage may choose
`completion_policy=runtime_completed`. A successful matching runtime turn
then satisfies that job's completion gate without artifact or business
validation. Legacy static team and Hook jobs cannot use this policy. The
ledger retains the completion policy and exposes runtime-only evidence; an
accepted dispatch gate does not imply independent artifact verification.

GET/POST `/api/v1/jobs` lists or queues authorized jobs; POST
`/api/v1/jobs/{job_id}/review` records an operator review. These routes
require write mode and operator authentication.

## CLI continuation

For a normal TUI session, install `buddy-stop` as a separate synchronous
Stop hook command and set `BUDDY_STOP_WRITE=1` in Codex's environment.
A Hook job must name the exact predecessor turn. The same predecessor
cannot be consumed twice, and an active Stop hook cannot recursively
continue. A native Stop claim enters uncertain in the same durable claim
transaction, before a response is emitted, because delivery is not proven. An idle CLI cannot be awakened by this mechanism. Never use
Hook and App Server dispatch for the same session.

Optional interactive Stop mode uses `server.stop_wait_seconds` (0–120,
0 by default). Merge `hooks.interactive.example.json` instead of the ordinary
Stop reporter: only one Stop command should own that event. Set
`BUDDY_STOP_WRITE=1` and matching `BUDDY_STOP_WAIT_SECONDS` in the CLI
process (the server setting may also use that environment variable). The server
uses the lesser of the request's declared wait and its configured maximum;
legacy callers without a wait declaration retain the immediate behavior.
The 130-second native timeout exceeds the 120-second maximum wait plus
HTTP allowance. Existing authorized prequeued work wins. Opening a live
window otherwise requires a prior non-Stop hook observation for the session,
a matching timezone-aware Stop timestamp no more than 300 seconds old or
60 seconds in the future, and an unused session/turn. At most one live
window per session and 32 overall are admitted. The window binds the exact
committed observation ID and SHA-256 digest of its captured assistant text
(or the empty string); conflicting event identity cannot open a window.
The browser verifies the observed identity and digest before displaying text;
a mismatch blocks Continue but not Allow stop. Missing captured context is
not itself a mismatch. An admitted request may receive one authenticated
operator decision through
GET `/api/v1/stop/interactions` and POST `/api/v1/stop/decide` with
`{id, action: "stop"}` or `{id, action: "continue", prompt}`.
Interactive waits use Bee-ASGI's disconnect-aware streaming response.
The producer emits exactly one JSON decision, not an event stream; peer
disconnect cancels the live wait and revokes its authority. A claim already
committed before disconnection remains uncertain, never automatically retried.
The window is process-local, bounded, expires to native Stop, and is not
restored after restart. Committed interaction events are historical facts,
not live authority. The decision is recorded before native delivery is known;
claimed continuations remain uncertain under the existing ledger rules.
The native recursion guard still applies; this is not arbitrary idle CLI control.

## Scheduling

One-shot due times are timezone-aware ISO-8601 values. The scheduler
matches five-field cron expressions in the configured timezone, with UTC
as default, and deduplicates by schedule, session and UTC minute. Missed
runs are not caught up. Schedules require write mode and a dedicated
thread. Configure recurring prompts in the local TOML.
UTC uses the standard library `datetime.UTC` without a time zone database.
Other IANA zones use `zoneinfo.ZoneInfo` and require available IANA data
from the host or `PYTHONTZPATH`. Hosts without IANA data (notably Windows)
may supply the database separately, including the optional Python `tzdata`
package. An unavailable named zone fails configuration rather than silently
changing the schedule to UTC. Buddy does not require the `tzdata` package.

## Team workflows

POST `/api/v1/teams` accepts a workflow UUID and an acyclic list of up to
32 steps with IDs, roles, prompts and predecessor IDs. Static workflows
bind steps to preconfigured `role_threads`; use independent threads and
isolated worktrees for concurrent writers.

Dynamic mode requires write access, a local App Server and an authorized
workspace root declared in `[workspaces.<id>]` (path and optional label),
or the legacy single `dynamic_workspace` root. The server canonicalizes
existing absolute directories; duplicate roots are rejected. A configured
workspace can be used without a preexisting dedicated thread. GET/POST `/api/v1/teams/dynamic` lists or
queues dynamic workflows with the same DAG shape (up to 8 steps).
Send `workspace_id` when selecting a workspace; omission is allowed only
with one configured root. Clients cannot submit filesystem paths. The
ledger binds the canonical root immutably and the supervisor uses it on
creation, resume and dispatch. Removing or changing a root prevents new
allocation/resume for that root; ambiguous preparation remains uncertain.
A single-step workflow creates an independent read-only task thread using
the same ledger, not a second execution mechanism. These workflow threads remain isolated. For named, reusable conversations,
use the managed session lifecycle in [App Server Contract](APP-SERVER-CONTRACT.md).
Standalone jobs on those sessions use the same Jobs Ledger and per-thread
acceptance gate; they do not allocate another thread.
Each step receives a persistent independent thread, including steps with
the same role. The allocation service persists intent before calling
Codex; only after all assignments are ready are jobs enqueued atomically.
Ambiguous creation stops preparation in uncertain state; no automatic
recreation or deletion. Preparing/active allocation capacity is 16.
For the legacy dynamic endpoint, the service requests read-only Codex sandbox, no sandbox network access
and approval policy never, verifies the posture on creation/resume, and
applies restrictions on turn start. These are Codex execution constraints,
not a sandbox guarantee for external tools. Dynamic writable worktrees
and native Subagent spawning are not exposed. New allocations persist their
original App Server endpoint as part of the runtime binding. Unknown historical
bindings and changed endpoints block execution rather than silently rebinding.
A fresh thread retains its creator connection until its first business turn;
no warm-up turn is injected. A native no-rollout resume rejection blocks that
binding, preserves queued jobs and history, and is projected in the workspace.
Both modes share the
same job ledger and all-predecessor acceptance rule.

Examples: [static DAG](../../examples/team-dag.json),
[dynamic DAG](../../examples/dynamic-team.json),
[sequential workflow](../../examples/team-workflow.json).

## Result aggregation and summary

GET /api/v1/workflows/{workflow_id}/report reads the full bounded workflow
(up to 32 source jobs and one summary job) independently of the recent
queue. The report contains preparation state, source status counts, source
job/role/turn identities, predecessor IDs, unaccepted dependencies,
operator review evidence and exact-turn runtime projection. Runtime text
obeys the capture flag, and missing/partial/truncated output is not
acceptance. A plan may explicitly authorize `continue_independent` (cancel only
unreachable descendants) or `stop_pending` (cancel all undispatched stages).
Active or uncertain work is never silently cancelled; history is preserved.
Legacy plans without a policy retain their original manual failure handling.
The report is a projection, not a new state machine.

POST /api/v1/workflows/{workflow_id}/summary accepts only a server-authorized
session. All original source jobs must have satisfied their authorized
completion gates, or a policy-authorized workflow must be settled with at least one accepted
source and failed/cancelled sources. Partial synthesis depends only on accepted
sources and identifies all missing source IDs and states.
The summary is a distinct kind of ordinary Jobs Ledger job in the same
workflow, depends on all eligible accepted sources, uses a stable derived UUID and
requires manual review. One summary per workflow, including a failed or
cancelled summary; repeating the same target returns the existing job,
changing the target is rejected. Original DAG replay still checks only
the source step set. No background summary call or automatic acceptance.

The summary thread must be distinct from every source thread. Static
workflows may use configured eligible operator targets or ready reusable
threads. Dynamic workflows require a ready reusable thread in the same
authorized workspace; create it from Conversations if necessary. The summary
inherits that thread's existing execution policy and model binding.
Configured static threads are not a new read-only security boundary.
The summary prompt uses the same predecessor handoff mechanism: review
evidence, job and native turn references, and bounded captured runtime
output when permitted. Summary
output is a synthesis, not independent audit or proof of source acceptance.
Review both source evidence and the resulting synthesis before use.

## Browser workspace

The task composer selects configured execution targets and observed CLI
turns, generates job identities locally, and offers accepted predecessors
and optional one-shot due times. The team builder emits the same workflow
manifest as the API, with explicit predecessor steps and configured roles
or opt-in read-only dynamic allocation. Its dependency editor permits
earlier steps only, preventing cycles by construction. The task ledger
groups bounded jobs by workflow and shows preparation separately from
execution. Runtime output, review evidence and terminal job state are
distinct. Future jobs can be inspected in Schedules; recurring cron
configuration remains deployment-owned TOML. The shared model selector is available for fresh workspace threads and
dynamic teams; see the [App Server Contract](APP-SERVER-CONTRACT.md).
Existing targets retain their runtime binding. Arbitrary workspace creation
is not exposed.

## Explicit task-driven composition

POST /api/v1/plans accepts an authenticated operator-authorized version 2
execution plan: UUID id, workspace_id, objective, role definitions
(id, name, base_prompt), agent instances (id, role_id), stage assignments
(id, agent_id, stage, task, acceptance, depends_on), and optional shared
runtime selection. No role registration is required. Each role may have
multiple agents. A plan accepts up to 8 agents and 32 stage assignments. Each
agent has its own optional model/provider selection; an omitted selection
inherits the shared selection, an explicit empty object uses runtime defaults.
The input boundary parses model choices into typed values; the catalog,
provisioning, session and RPC layers use the validated selection object
directly. JSON projections are restricted to wire and persistence boundaries.
Assignments for the same agent run in authored order: the compiler adds the
previous same-agent assignment as a mandatory accepted predecessor. Cycles
including these implicit dependencies are rejected. Every role and agent
must be used; missing references, duplicate
IDs, cycles, empty criteria and excessive prompt size are rejected before
provisioning. Workspace authority remains server-owned. Newly authorized plans
inherit the installed Codex sandbox and approval policy: Buddy does not supply
sandbox or approval overrides at start, resume or dispatch. Native allocation
mode is persisted; pre-existing plans and reusable sessions remain read-only.
The existing Approval Broker handles supported runtime requests only when
operator approval mode is enabled. Otherwise valid requests are declined.
Approval requests are decoded once into an immutable request with a review digest;
the broker resolves a typed turn-scoped reply without reparsing the wire parameters.
Permission acceptance supports only validated network.enabled and filesystem
read/write path lists. Unknown permission fields (including richer filesystem
entries), malformed grants and session-wide approvals remain decline-only.
Malformed or foreign-thread request identities receive a protocol error.

The normalized plan and selection are persisted with the existing dynamic
workflow intent. GET /api/v1/plans/{workflow_id} reads that snapshot with
operator authentication. Reusing an ID requires identical normalized plan,
workspace and runtime selection. Each assignment compiles to a job on its
owning agent's independent thread. New UI plans
use `runtime_completed` for ordinary stages; select `manual` at necessary
operator decision gates. Omitted stage policy defaults to manual review at execution; reusable content
retains an omitted choice until task authorization.
The authorization preview shows the policy for every stage; failure strategy
must be selected explicitly in the editor.
Capacity is reserved by unique agents rather than assignments, and
restores the exact thread and per-agent runtime binding after restart. A
failed or unaccepted stage blocks subsequent stages of that agent. Different
agents can run concurrently when their predecessors are accepted. The generic
operator routing role does
not restrict descriptive expertise. The assembled prompt includes base,
objective, stage, task and acceptance criteria. Job assignment metadata
preserves agent, role and stage identity in reports and accepted handoff.

The Teams workspace supports manual composition and explicit authorization
preview. No execution occurs during drafting. The editor exposes agent instances separately from stage assignments in the
editor and records effective selection in the authorization preview. Replanning changes only future assignments within the existing team; reuse of a
plan-owned agent across separate workflows is not supported.

## Optional profile assets

The profile library is not a role allowlist and never participates in
execution authorization. It stores explicit user-authored role bases
(name, base_prompt) or reusable team structures (roles, agents, assignments).
Team structures include reusable stage instructions, acceptance criteria
and DAG dependencies, not a run objective, workspace, model binding,
thread identity, execution state, credentials or captured evidence.
Templates and planner proposals reuse the same TeamComposition domain model as
execution plans, without fabricating a task identity or workspace. SuperTeam
adds the actual task identity, workspace, objective and failure policy.
The immutable domain model has no ledger or transport ownership; compilation
projects it into an immutable WorkflowManifest and typed assignment metadata.
The ledger consumes the assignment's completion policy directly; it does not
accept a competing completion-policy field for a composed assignment.
Saving and reading assets never enqueue jobs or allocate threads.

All routes are operator-authenticated. GET /api/v1/profiles lists current
metadata; GET /api/v1/profiles/{profile_id} returns the latest revision;
GET /api/v1/profiles/{profile_id}/revisions/{revision} reads an exact historical
revision. POST /api/v1/profiles takes id, kind, name, content and expected_revision
(0 for creation). An edit appends a revision using compare-and-swap; stale
conflicting edits return 409. Exact retries and unchanged current content
are idempotent. Kind cannot change. Bounds: 128 assets, 64 revisions per
asset, 96,000 encoded content bytes. No automatic save, delete or archive.

The composition editor imports a detached editable copy with fresh role,
agent and assignment identities and remapped dependencies. Importing a team
requires confirmation before replacing a populated draft; it retains the
current objective and workspace but clears runtime selections. Users may
add or remove roles, agents and stages, explicitly save a new asset or
append a revision to the imported asset. Authorization still requires the
normal plan preview, workspace and runtime checks. The execution plan
contains the copied content, not live profile references. Editing an asset
cannot alter a queued or executing plan. Historical revisions are readable
through the API; the editor loads the latest revision.

## Task-driven initial planning

AI planning is optional and advertised only with authorized workspaces and
runtime text capture. POST /api/v1/planning accepts a UUID request id,
session (an idle ready reusable read-only thread in the same workspace),
workspace_id, objective, max_agents (1–8), max_stages (1–32), and up to two
explicit profile id/revision references. The selected planner inherits its
existing runtime binding. The prompt includes only the supplied objective,
budget and selected exact profile content; context is limited to 16,000
characters. Existing thread conversation can influence the model; use a
dedicated planner session to isolate unrelated context. The read-only
sandbox and approval policy remain unchanged; a prompt alone cannot prevent
external tool access or guarantee inference budget.

The request and one kind=planner job are persisted atomically, with exact
idempotent replay. The standalone job uses runtime-only completion, not
business acceptance, and cannot be a predecessor of a business job.
GET /api/v1/planning lists the latest 50 requests; GET /api/v1/planning/{id}
reads the exact request and derived result. All routes require operator
authority and capture consent. No new workflow or team thread is allocated
by generating a proposal.

Only a completed exact-turn, complete, nontruncated final-answer projection
can become a proposal. The output must be a JSON object containing rationale,
roles, agents and assignments only, with no model selection, workspace,
permissions or execution identity. The normal plan compiler validates
references, DAG, stage order, prompt sizes and the requested member/stage
bounds. Invalid, incomplete, missing or uncertain output produces no proposal
and does not retry automatically. The evidence digest identifies the source
output, not business acceptance. Planner output is not trusted instructions.

The editor previews the proposal and imports a detached draft, remapping
all identities and dependencies, clearing runtime selections. Import is
limited to the current objective/workspace; an existing draft requires
replacement confirmation. Users can edit the draft, then explicitly review
and authorize it through POST /api/v1/plans. Proposal generation budgets
apply to model output; subsequent human edits follow the normal plan limits.
No automatic profile save, execution, replanning, or model inference retry.

## Evidence-driven revision (first increment)

Version-2 submitted plans can hold new dispatches without interrupting
in-flight turns. The durable hold is checked by Jobs.claim and survives
restart. Revision is allowed only when at least one stage is independently
accepted with turn and evidence, every remaining stage is never-dispatched
and queued, and no summary exists. Failed, cancelled, verifying, running,
dispatching or uncertain work is not rewritten. Resume is explicit.

GET /api/v1/plans/{workflow_id}/revision returns the effective plan,
revision, hold state, boundary digest, accepted review evidence and history
metadata. POST .../revision/control takes action (hold or resume) and
expected_revision. POST .../revision takes a UUID id, expected_revision,
boundary, reason and the complete revised assignment list. It atomically
validates current authority, held boundary, immutable accepted assignments,
same-agent ordering, DAG and capacity. No new runtime allocation is
performed in this increment. Existing roles, agent identities and runtime
bindings remain fixed; each agent must retain at least one assignment.
Queued stages can be edited, reassigned to an existing agent, added or
removed. Removed stages become cancelled superseded tombstones and cannot
reuse their identity; they are excluded from the effective report/queue.
Revision authorization does not release the hold. All routes are operator-only.

The original plan and initial submission identity remain immutable.
GET /api/v1/plans/{workflow_id}/revisions/{revision} reads an exact snapshot
with its authorization request and accepted evidence. Limits: 16 total
revisions, 32 effective assignments, 128 historical stage identities.
Revision requests are idempotent by exact UUID and request body. The
effective report and summary use only the current graph; summary creation is
blocked while held. Existing profile or runtime changes cannot rewrite
accepted history. New agent allocation and model-generated revision
proposals are not implemented in this first increment.
